from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.services.enrichment import is_valid_business_email

API_URL = "https://api.hunter.io/v2/domain-search"
MAX_RESULTS_PER_DOMAIN = 10


class HunterProviderError(RuntimeError):
    def __init__(self, status_code: int | None, message: str):
        super().__init__(message)
        self.status_code = status_code


def normalize_domain(value: str) -> str | None:
    candidate = str(value or "").strip().lower()
    if not candidate:
        return None
    if "://" in candidate:
        candidate = urlsplit(candidate).hostname or ""
    else:
        candidate = candidate.split("/", 1)[0].split(":", 1)[0]
    candidate = candidate.removeprefix("www.").strip(".")
    if len(candidate) > 253 or "." not in candidate:
        return None
    labels = candidate.split(".")
    if any(not label or len(label) > 63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in labels):
        return None
    return candidate


def _source_urls(values) -> list[str]:
    result, seen = [], set()
    for item in values or []:
        value = item if isinstance(item, str) else (
            item.get("uri") or item.get("url") or "" if isinstance(item, dict) else ""
        )
        value = str(value).strip()
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result[:20]


class HunterProvider:
    """Hunter Domain Search adapter with conservative one-page limits."""

    name = "Hunter.io"
    endpoint = API_URL

    def domain_search(self, domain: str, limit: int = MAX_RESULTS_PER_DOMAIN) -> dict:
        api_key = (settings.hunter_api_key or "").strip()
        if not api_key:
            raise HunterProviderError(None, "Hunter API key is not configured.")
        normalized = normalize_domain(domain)
        if not normalized:
            raise HunterProviderError(None, "A valid company domain is required.")
        bounded = max(1, min(int(limit), MAX_RESULTS_PER_DOMAIN))
        try:
            with httpx.Client(
                timeout=settings.hunter_timeout_seconds,
                headers={"X-API-KEY": api_key, "Accept": "application/json"},
            ) as client:
                response = client.get(
                    self.endpoint,
                    params={"domain": normalized, "limit": bounded, "offset": 0},
                )
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: "Hunter rejected the API credentials.",
                        403: "Hunter rate limit reached. Try again later.",
                        429: "Hunter usage limit reached for this account.",
                    }
                    raise HunterProviderError(status, messages.get(status, f"Hunter request failed (HTTP {status})."))
                payload = response.json()
        except HunterProviderError:
            raise
        except httpx.TimeoutException:
            raise HunterProviderError(None, "Hunter request timed out.")
        except httpx.RequestError:
            raise HunterProviderError(None, "Could not connect to Hunter.")
        except ValueError:
            raise HunterProviderError(None, "Hunter returned an invalid response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise HunterProviderError(None, "Hunter returned an unexpected response.")
        emails, seen = [], set()
        for item in data.get("emails", []) or []:
            if not isinstance(item, dict):
                continue
            email = str(item.get("value") or "").strip().lower()
            if not is_valid_business_email(email):
                continue
            email_domain = email.rsplit("@", 1)[-1]
            if email_domain != normalized and not email_domain.endswith("." + normalized):
                continue
            if email in seen:
                continue
            seen.add(email)
            verification = item.get("verification") or {}
            try:
                confidence = int(item.get("confidence") or 0)
            except (TypeError, ValueError):
                confidence = 0
            emails.append({
                "email": email,
                "type": str(item.get("type") or "unknown"),
                "confidence": max(0, min(confidence, 100)),
                "position": str(item.get("position") or "").strip() or None,
                "seniority": str(item.get("seniority") or "").strip() or None,
                "department": str(item.get("department") or "").strip() or None,
                "verification_status": str(verification.get("status") or "unknown").lower() if isinstance(verification, dict) else "unknown",
                "source_urls": _source_urls(item.get("sources")),
            })
            if len(emails) >= bounded:
                break
        try:
            total = int(data.get("total") or len(emails))
        except (TypeError, ValueError):
            total = len(emails)
        return {"domain": normalized, "emails": emails, "results_reported": max(0, total)}
