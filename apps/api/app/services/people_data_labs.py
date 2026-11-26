from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.entities import GetProspectSearchCache
from app.services.decision_makers import merge_decision_makers
from app.services.getprospect import (
    _company_key,
    _company_keys_match,
    _domain,
    resolve_job_titles,
)


API_URL = "https://api.peopledatalabs.com/v5/person/search"
MAX_COMPANIES_PER_ACTION = 8
MAX_PROFILES_PER_COMPANY = 3
RATE_INTERVAL_SECONDS = 6.1

_rate_lock = threading.Lock()
_last_request_at = 0.0


def _wait_for_rate_slot() -> None:
    """Respect PDL's default 10 requests/minute limit."""
    global _last_request_at
    with _rate_lock:
        now = time.monotonic()
        delay = RATE_INTERVAL_SECONDS - (now - _last_request_at)
        if _last_request_at and delay > 0:
            time.sleep(delay)
        _last_request_at = time.monotonic()


def _error_reason(error: Exception) -> str:
    """Return a safe, actionable error code without exposing provider response bodies."""
    if isinstance(error, httpx.HTTPStatusError):
        status_code = error.response.status_code
        known = {
            400: "http_400_invalid_search_request",
            401: "http_401_invalid_api_key",
            402: "http_402_account_limit_reached",
            403: "http_403_access_denied",
            405: "http_405_method_not_allowed",
            429: "http_429_rate_limited",
        }
        if status_code in known:
            return known[status_code]
        if status_code >= 500:
            return "http_5xx_provider_unavailable"
        return f"http_{status_code}_provider_error"
    if isinstance(error, httpx.TimeoutException):
        return "request_timeout"
    if isinstance(error, httpx.RequestError):
        return "network_error"
    if isinstance(error, ValueError):
        return "invalid_json_response"
    return "invalid_provider_response"


def _error_detail(error: Exception) -> str | None:
    """Extract a bounded provider error message while redacting the configured key."""
    if not isinstance(error, httpx.HTTPStatusError):
        return None

    response = error.response
    try:
        body = response.json()
    except ValueError:
        body = None

    candidates: list[str] = []
    if isinstance(body, dict):
        # PDL commonly returns {error: "Client Error", message: "..."}.
        # Prefer the human-readable message over the generic error class.
        message = body.get("message")
        if isinstance(message, str) and message.strip():
            candidates.append(message)

        detail = body.get("detail")
        if isinstance(detail, str) and detail.strip():
            candidates.append(detail)

        provider_error = body.get("error")
        if isinstance(provider_error, dict):
            nested = provider_error.get("message") or provider_error.get("detail") or provider_error.get("type")
            if isinstance(nested, str) and nested.strip():
                candidates.append(nested)
        elif isinstance(provider_error, str) and provider_error.strip():
            if provider_error.strip().casefold() not in {"client error", "server error"}:
                candidates.append(provider_error)

    if not candidates:
        raw_text = response.text
        if raw_text:
            candidates.append(raw_text)

    if not candidates:
        return None

    detail = candidates[0]
    api_key = settings.peopledatalabs_api_key
    safe = " ".join(detail.replace(api_key, "[redacted]").split()) if api_key else " ".join(detail.split())
    return safe[:240]


class PeopleDataLabsProvider:
    """PDL Person Search for company-matched decision-maker discovery.

    RINGO requests only names, titles, employer identity, LinkedIn and location.
    Email, phone, mobile and street-address fields are never requested.
    """

    name = "People Data Labs"

    def _search(
        self,
        client: httpx.Client,
        domain: str,
        job_titles: list[str],
        size: int,
    ) -> list[dict]:
        api_key = settings.peopledatalabs_api_key
        if not api_key:
            return []

        title_query = {
            "bool": {
                "should": [{"match": {"job_title": title}} for title in job_titles],
                "minimum_should_match": 1,
            }
        }
        # PDL expects the complete Elasticsearch DSL object as the value of
        # its "query" parameter, including the root "query" key.
        payload = {
            "query": {
                "query": {
                    "bool": {
                        "must": [
                            {"term": {"job_company_website": domain}},
                            title_query,
                        ]
                    }
                }
            },
            "size": size,
            "dataset": "resume",
            "titlecase": True,
            "data_include": (
                "full_name,job_title,job_company_name,job_company_website,"
                "linkedin_url,location_name"
            ),
        }

        _wait_for_rate_slot()
        # PDL supports a JSON-body POST for Person Search. Sending this payload
        # as a GET body is not supported consistently by HTTP clients/proxies.
        response = client.post(
            API_URL,
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            json=payload,
        )
        # PDL documents valid searches without matches as HTTP 200 with an empty
        # data array; any non-200 HTTP response remains an explicit provider error.
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise RuntimeError("People Data Labs returned an invalid response.")
        if result.get("status") not in (None, 200):
            raise RuntimeError("People Data Labs returned an unsuccessful search response.")
        people = result.get("data") or []
        if not isinstance(people, list):
            raise RuntimeError("People Data Labs returned an invalid people list.")
        return people

    def enrich_candidates(
        self,
        candidates: list[dict],
        *,
        job_titles: list[str] | None = None,
        departments: list[str] | None = None,
        max_people_per_company: int = MAX_PROFILES_PER_COMPANY,
        db: Session | None = None,
        force_refresh: bool = False,
    ) -> dict:
        report = {
            "provider": "pdl",
            "force_refresh": bool(force_refresh),
            "attempted": 0,
            "companies_matched": 0,
            "people_found": 0,
            "errors": 0,
            "error_reasons": {},
            "error_details": {},
            "skipped": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "api_requests": 0,
            "api_people_returned": 0,
            "people_accepted_from_api": 0,
            "people_rejected_company_mismatch": 0,
            "people_rejected_company_domain_missing": 0,
            "people_rejected_company_domain_mismatch": 0,
            "people_rejected_company_name_mismatch": 0,
            "people_rejected_missing_name": 0,
            "people_rejected_missing_title": 0,
            "people_rejected_invalid_record": 0,
            "estimated_credits": 0,
            "max_people_per_company": 0,
            "company_action_limit": MAX_COMPANIES_PER_ACTION,
        }

        if not settings.peopledatalabs_api_key:
            report["skipped"] = len(candidates)
            return report

        titles = resolve_job_titles(job_titles, departments)
        try:
            max_people = int(max_people_per_company)
        except (TypeError, ValueError):
            max_people = MAX_PROFILES_PER_COMPANY
        max_people = max(1, min(max_people, MAX_PROFILES_PER_COMPANY))
        report["max_people_per_company"] = max_people

        try:
            ttl_days = max(0, int(settings.peopledatalabs_cache_ttl_days))
        except (TypeError, ValueError):
            ttl_days = 30
        cache_enabled = db is not None and ttl_days > 0

        criteria_payload = json.dumps(
            {
                "provider": "peopledatalabs",
                "job_titles": sorted(title.casefold() for title in titles),
                "max_people": max_people,
                "search_version": "pdl-person-search-v5-resume-profile-fields-only",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        criteria_key = hashlib.sha256(criteria_payload.encode("utf-8")).hexdigest()

        account_map: dict[tuple[str, str], list[dict]] = {}
        for candidate in candidates:
            domain = _domain(candidate.get("website"))
            company_key = _company_key(candidate.get("company_name"))
            if domain and company_key:
                account_map.setdefault((domain, company_key), []).append(candidate)
            else:
                report["skipped"] += 1

        if len(account_map) > MAX_COMPANIES_PER_ACTION:
            overflow = list(account_map.items())[MAX_COMPANIES_PER_ACTION:]
            account_map = dict(list(account_map.items())[:MAX_COMPANIES_PER_ACTION])
            report["skipped"] += sum(len(group) for _, group in overflow)

        report["attempted"] = len(account_map)
        if not account_map:
            return report

        matched_accounts: set[tuple[str, str]] = set()

        def attach_people(account_key: tuple[str, str], people: list[dict]) -> None:
            for candidate in account_map[account_key]:
                existing = candidate.setdefault("decision_makers", [])
                merged = merge_decision_makers(existing, people)
                report["people_found"] += max(0, len(merged) - len(existing))
                candidate["decision_makers"] = merged

        timeout = httpx.Timeout(min(float(settings.peopledatalabs_timeout_seconds), 25.0))
        with httpx.Client(timeout=timeout) as client:
            for account_key in account_map:
                domain, company_key = account_key
                cached_record = None
                if cache_enabled:
                    cached_record = db.scalar(
                        select(GetProspectSearchCache).where(
                            GetProspectSearchCache.domain == domain,
                            GetProspectSearchCache.company_key == company_key,
                            GetProspectSearchCache.criteria_key == criteria_key,
                        )
                    )

                if cached_record is not None and not force_refresh:
                    expires_at = cached_record.expires_at
                    if expires_at.tzinfo is None:
                        expires_at = expires_at.replace(tzinfo=timezone.utc)
                    if expires_at > datetime.now(timezone.utc):
                        cached_people = cached_record.people
                        if not isinstance(cached_people, list):
                            cached_people = []
                        cached_people = [
                            person for person in cached_people if isinstance(person, dict)
                        ]
                        report["cache_hits"] += 1
                        if cached_people:
                            matched_accounts.add(account_key)
                        attach_people(account_key, cached_people)
                        continue

                report["cache_misses"] += 1
                report["api_requests"] += 1
                try:
                    people = self._search(client, domain, titles, max_people)
                except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                    report["errors"] += 1
                    reason = _error_reason(exc)
                    error_reasons = report["error_reasons"]
                    error_reasons[reason] = error_reasons.get(reason, 0) + 1
                    detail = _error_detail(exc)
                    if detail:
                        error_details = report["error_details"]
                        error_details[detail] = error_details.get(detail, 0) + 1
                    continue

                # PDL charges one search credit per profile returned. Count all
                # returned profiles, even if RINGO later rejects an employer mismatch.
                report["api_people_returned"] += len(people)
                report["estimated_credits"] += len(people)
                accepted: list[dict] = []

                for person in people:
                    if not isinstance(person, dict):
                        report["people_rejected_invalid_record"] += 1
                        continue
                    person_domain = _domain(person.get("job_company_website"))
                    person_company = _company_key(person.get("job_company_name"))
                    if not person_domain:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_domain_missing"] += 1
                        continue
                    if person_domain != domain:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_domain_mismatch"] += 1
                        continue
                    if not _company_keys_match(company_key, person_company):
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_name_mismatch"] += 1
                        continue

                    name = person.get("full_name")
                    title = person.get("job_title")
                    if not isinstance(name, str) or not name.strip():
                        report["people_rejected_missing_name"] += 1
                        continue
                    if not isinstance(title, str) or not title.strip():
                        report["people_rejected_missing_title"] += 1
                        continue

                    location = person.get("location_name")
                    accepted = merge_decision_makers(
                        accepted,
                        [{
                            "name": name.strip(),
                            "title": title.strip(),
                            "linkedin_url": person.get("linkedin_url"),
                            "location": location.strip() if isinstance(location, str) else "",
                            "confidence": 0.75,
                            "source_name": self.name,
                            "source_url": "https://www.peopledatalabs.com/",
                        }],
                    )
                    report["people_accepted_from_api"] += 1

                searched_at = datetime.now(timezone.utc)
                expires_at = searched_at + timedelta(days=ttl_days)
                if cache_enabled:
                    if cached_record is None:
                        cached_record = GetProspectSearchCache(
                            domain=domain,
                            company_key=company_key,
                            criteria_key=criteria_key,
                            people=accepted,
                            searched_at=searched_at,
                            expires_at=expires_at,
                        )
                        db.add(cached_record)
                    else:
                        cached_record.people = accepted
                        cached_record.searched_at = searched_at
                        cached_record.expires_at = expires_at

                if accepted:
                    matched_accounts.add(account_key)
                attach_people(account_key, accepted)
                if cache_enabled:
                    db.flush()

        report["companies_matched"] = len(matched_accounts)
        return report
