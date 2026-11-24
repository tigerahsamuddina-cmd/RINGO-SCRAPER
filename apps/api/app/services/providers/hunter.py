from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.services.enrichment import is_valid_business_email
from app.services.decision_makers import normalize_person_name

API_URL = "https://api.hunter.io/v2/domain-search"
EMAIL_FINDER_API_URL = "https://api.hunter.io/v2/email-finder"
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

    def email_finder(
        self,
        domain: str,
        full_name: str,
        linkedin_url: str | None = None,
    ) -> dict:
        """Find a work email for one named decision-maker at one company domain."""
        api_key = (settings.hunter_api_key or "").strip()
        if not api_key:
            raise HunterProviderError(None, "Hunter API key is not configured.")
        normalized_domain = normalize_domain(domain)
        normalized_name = " ".join(str(full_name or "").split())
        if not normalized_domain:
            raise HunterProviderError(None, "A valid company domain is required.")
        if len(normalized_name) < 3 or len(normalized_name.split()) < 2:
            raise HunterProviderError(None, "A full first and last name is required.")

        params = {
            "domain": normalized_domain,
            "full_name": normalized_name,
            "max_duration": 10,
        }
        if linkedin_url:
            candidate = str(linkedin_url).strip()
            try:
                parsed = urlsplit(candidate)
            except ValueError:
                parsed = None
            if (
                parsed
                and parsed.scheme in {"http", "https"}
                and (parsed.hostname or "").casefold() in {
                    "linkedin.com", "www.linkedin.com", "m.linkedin.com"
                }
                and parsed.path.startswith("/in/")
            ):
                params["linkedin_handle"] = candidate

        try:
            with httpx.Client(
                timeout=settings.hunter_timeout_seconds,
                headers={"X-API-KEY": api_key, "Accept": "application/json"},
            ) as client:
                response = client.get(EMAIL_FINDER_API_URL, params=params)
                if response.status_code >= 400:
                    status = response.status_code
                    messages = {
                        401: "Hunter rejected the API credentials.",
                        403: "Hunter rate limit reached. Try again later.",
                        429: "Hunter usage limit reached for this account.",
                        451: "This person has opted out of processing. RINGO did not save an email.",
                    }
                    raise HunterProviderError(
                        status,
                        messages.get(status, f"Hunter Email Finder failed (HTTP {status})."),
                    )
                payload = response.json()
        except HunterProviderError:
            raise
        except httpx.TimeoutException:
            raise HunterProviderError(None, "Hunter Email Finder request timed out.")
        except httpx.RequestError:
            raise HunterProviderError(None, "Could not connect to Hunter Email Finder.")
        except ValueError:
            raise HunterProviderError(None, "Hunter Email Finder returned an invalid response.")

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise HunterProviderError(None, "Hunter Email Finder returned an unexpected response.")

        email = str(data.get("email") or "").strip().lower()
        if not email:
            return {
                "domain": normalized_domain,
                "requested_name": normalized_name,
                "email": None,
                "verification_status": "not_found",
                "provenance": None,
                "confidence": 0,
                "source_urls": [],
            }

        if not is_valid_business_email(email):
            return {
                "domain": normalized_domain,
                "requested_name": normalized_name,
                "email": None,
                "verification_status": "rejected",
                "provenance": str(data.get("provenance") or "unknown"),
                "confidence": 0,
                "source_urls": [],
                "rejection_reason": "Hunter result was not a valid business email.",
            }

        email_domain = email.rsplit("@", 1)[-1]
        if email_domain != normalized_domain and not email_domain.endswith("." + normalized_domain):
            return {
                "domain": normalized_domain,
                "requested_name": normalized_name,
                "email": None,
                "verification_status": "rejected",
                "provenance": str(data.get("provenance") or "unknown"),
                "confidence": 0,
                "source_urls": [],
                "rejection_reason": "Hunter returned an email outside the company domain.",
            }

        returned_name = str(data.get("full_name") or "").strip()
        if not returned_name:
            returned_name = " ".join(
                str(data.get(field) or "").strip()
                for field in ("first_name", "last_name")
                if data.get(field)
            )
        if returned_name and normalize_person_name(returned_name) != normalize_person_name(normalized_name):
            return {
                "domain": normalized_domain,
                "requested_name": normalized_name,
                "email": None,
                "verification_status": "rejected",
                "provenance": str(data.get("provenance") or "unknown"),
                "confidence": 0,
                "source_urls": [],
                "rejection_reason": "Hunter's returned person name did not match the requested decision-maker.",
            }

        verification = data.get("verification") or {}
        try:
            confidence = int(data.get("score") or 0)
        except (TypeError, ValueError):
            confidence = 0
        return {
            "domain": normalized_domain,
            "requested_name": normalized_name,
            "returned_name": returned_name or normalized_name,
            "email": email,
            "verification_status": str(
                verification.get("status") or "unknown"
            ).casefold() if isinstance(verification, dict) else "unknown",
            "provenance": str(data.get("provenance") or "unknown").casefold(),
            "confidence": max(0, min(confidence, 100)),
            "position": str(data.get("position") or "").strip() or None,
            "source_urls": _source_urls(data.get("sources")),
        }
