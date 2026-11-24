from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.entities import GetProspectSearchCache
from app.services.decision_makers import (
    merge_decision_makers,
    person_identity_key,
)


API_URL = "https://api.getprospect.com/v2/people/search"

TARGET_JOB_TITLES = [
    "CEO",
    "Founder",
    "Co-Founder",
    "President",
    "Owner",
    "Business Owner",
    "Managing Owner",
    "General Manager",
    "Managing Director",
    "COO",
    "Director of Operations",
    "Operations Manager",
    "Service Manager",
    "Chief Operating Officer",
    "VP Sales",
    "Vice President Sales",
    "Sales Director",
    "Director of Sales",
    "Head of Sales",
    "VP Business Development",
    "Business Development Director",
    "Head of Business Development",
    "Chief Revenue Officer",
    "CRO",
    "Chief Technology Officer",
    "CTO",
    "Chief Information Officer",
    "CIO",
    "IT Director",
    "Director of IT",
    "Head of IT",
    "VP Engineering",
    "Director of Engineering",
]

MAX_DOMAINS_PER_REQUEST = 50
MAX_PEOPLE_PER_COMPANY = 3

DEPARTMENT_JOB_TITLES = {
    "executive": [
        "CEO", "Founder", "Co-Founder", "Owner", "Business Owner",
        "President", "General Manager", "Managing Director", "COO",
    ],
    "sales": [
        "VP Sales", "Vice President Sales", "Sales Director",
        "Director of Sales", "Head of Sales",
        "Chief Revenue Officer", "CRO",
    ],
    "business development": [
        "VP Business Development",
        "Business Development Director",
        "Head of Business Development",
    ],
    "technology": [
        "Chief Technology Officer", "CTO",
        "Chief Information Officer", "CIO",
        "IT Director", "Director of IT", "Head of IT",
    ],
    "engineering": [
        "VP Engineering", "Director of Engineering",
        "Head of Engineering",
    ],
    "marketing": [
        "Chief Marketing Officer", "VP Marketing",
        "Marketing Director", "Head of Marketing",
    ],
    "operations": [
        "COO", "Chief Operating Officer",
        "VP Operations", "Operations Director",
        "Director of Operations", "General Manager",
        "Operations Manager", "Service Manager",
        "Field Operations Manager",
    ],
    "finance": [
        "CFO", "Chief Financial Officer",
        "VP Finance", "Finance Director",
    ],
    "product": [
        "Chief Product Officer", "VP Product",
        "Product Director", "Head of Product",
    ],
}


def resolve_job_titles(
    job_titles: list[str] | None = None,
    departments: list[str] | None = None,
) -> list[str]:
    selected = []

    for title in job_titles or []:
        value = str(title).strip()
        if value:
            selected.append(value)

    for department in departments or []:
        key = str(department).strip().casefold()
        selected.extend(DEPARTMENT_JOB_TITLES.get(key, []))

    result = []
    seen = set()

    for title in selected or TARGET_JOB_TITLES:
        key = title.casefold()
        if key not in seen:
            result.append(title)
            seen.add(key)

    return result



LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited",
    "corp", "corporation", "company", "co",
    "plc", "gmbh", "pty", "sarl",
}


def _domain(value: str | None) -> str | None:
    if not value:
        return None

    value = str(value).strip()
    parsed = urlsplit(value if "://" in value else f"//{value}")
    hostname = (parsed.hostname or "").lower().strip(".")

    if hostname.startswith("www."):
        hostname = hostname[4:]

    return hostname or None


def _company_key(value: str | None) -> str:
    if not value:
        return ""

    value = unicodedata.normalize("NFKD", str(value))
    value = value.encode("ascii", "ignore").decode("ascii")
    value = value.lower().replace("&", " and ")
    tokens = re.findall(r"[a-z0-9]+", value)

    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()

    return " ".join(tokens)


def _company_keys_match(expected_key: str, actual_key: str) -> bool:
    """Match exact names or safe multi-word company aliases."""
    if not expected_key or not actual_key:
        return False

    if expected_key == actual_key:
        return True

    expected_tokens = set(expected_key.split())
    actual_tokens = set(actual_key.split())
    shared_tokens = expected_tokens & actual_tokens

    return (
        len(shared_tokens) >= 2
        and len(shared_tokens) == min(
            len(expected_tokens),
            len(actual_tokens),
        )
    )


def _person_key(person: dict) -> str:
    return person_identity_key(person)


class GetProspectProvider:
    """GetProspect free People Search with exact employer matching."""

    name = "GetProspect"

    def _search(
        self,
        client: httpx.Client,
        domains: list[str],
        company_names: list[str],
        job_titles: list[str],
        max_people_per_company: int,
    ) -> list[dict]:

        api_key = getattr(settings, "getprospect_api_key", "")

        if not api_key:
            return []

        payload = {
            "filters": {
                "company": {
                    "domain": {
                        "include": domains,
                        "match_mode": "ORGANIZATION",
                    },
                },
                "person_job_title": {
                    "include": job_titles,
                    "match_mode": "SMART",
                    "smart_level": "SIMILAR",
                },
                "max_person_per_company": max_people_per_company,
            },
            "sort_by": "person_seniority",
            "sort_direction": "desc",
            "page": 1,
            "per_page": 100,
        }

        response = client.post(
            API_URL,
            headers={
                "x-api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
        )

        response.raise_for_status()
        result = response.json()

        if not isinstance(result, dict) or result.get("success") is False:
            raise RuntimeError("GetProspect returned an unsuccessful response")

        people = result.get("data", [])

        if not isinstance(people, list):
            raise RuntimeError("GetProspect returned an invalid people list")

        return people

    def enrich_candidates(
        self,
        candidates: list[dict],
        *,
        job_titles: list[str] | None = None,
        departments: list[str] | None = None,
        max_people_per_company: int = MAX_PEOPLE_PER_COMPANY,
        db: Session | None = None,
        force_refresh: bool = False,
    ) -> dict:

        report = {
            "force_refresh": bool(force_refresh),
            "attempted": 0,
            "companies_matched": 0,
            "people_found": 0,
            "errors": 0,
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
            "people_rejected_ambiguous_company_match": 0,
            "people_rejected_missing_name": 0,
            "people_rejected_missing_title": 0,
            "people_rejected_invalid_record": 0,
        }

        if not getattr(settings, "getprospect_api_key", ""):
            report["skipped"] = len(candidates)
            return report

        effective_titles = resolve_job_titles(job_titles, departments)

        try:
            max_people = int(max_people_per_company)
        except (TypeError, ValueError):
            max_people = MAX_PEOPLE_PER_COMPANY

        max_people = max(1, min(max_people, 10))

        try:
            cache_ttl_days = int(
                getattr(settings, "getprospect_cache_ttl_days", 30)
            )
        except (TypeError, ValueError):
            cache_ttl_days = 30

        cache_enabled = db is not None and cache_ttl_days > 0

        criteria_payload = json.dumps(
            {
                "job_titles": sorted(
                    title.casefold() for title in effective_titles
                ),
                "search_version": "organization-domain-v6-home-services-titles",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        criteria_key = hashlib.sha256(
            criteria_payload.encode("utf-8")
        ).hexdigest()

        # Key accounts by both domain and normalized employer identity.
        # This prevents unrelated employers sharing a domain from sharing
        # decision-maker cache records.
        account_map: dict[tuple[str, str], list[dict]] = {}

        for candidate in candidates:
            domain = _domain(candidate.get("website"))
            company_key = _company_key(candidate.get("company_name"))

            if domain and company_key:
                account_map.setdefault(
                    (domain, company_key), []
                ).append(candidate)
            else:
                report["skipped"] += 1

        report["attempted"] = len(account_map)

        if not account_map:
            return report

        matched_accounts = set()

        def attach_people(
            account_key: tuple[str, str],
            people: list[dict],
        ) -> None:
            for candidate in account_map[account_key]:
                existing = candidate.setdefault("decision_makers", [])

                merged = merge_decision_makers(
                    existing,
                    people,
                )

                report["people_found"] += max(
                    0,
                    len(merged) - len(existing),
                )

                candidate["decision_makers"] = merged

        # Read persistent cache entries before making any API requests.
        pending_keys = []

        for account_key, candidate_group in account_map.items():
            cached_record = None

            if cache_enabled:
                domain, company_key = account_key

                cached_record = db.scalar(
                    select(GetProspectSearchCache).where(
                        GetProspectSearchCache.domain == domain,
                        GetProspectSearchCache.company_key == company_key,
                        GetProspectSearchCache.criteria_key == criteria_key,
                    )
                )

            if cached_record is not None and not force_refresh:
                expires_at = cached_record.expires_at

                # SQLite may return timezone-naive datetimes.
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=timezone.utc)

                if expires_at > datetime.now(timezone.utc):
                    cached_people = cached_record.people

                    if not isinstance(cached_people, list):
                        cached_people = []

                    cached_people = [
                        person for person in cached_people
                        if isinstance(person, dict)
                    ]

                    report["cache_hits"] += 1

                    if cached_people:
                        matched_accounts.add(account_key)

                    attach_people(account_key, cached_people)
                    continue

            report["cache_misses"] += 1
            pending_keys.append(account_key)

        if not pending_keys:
            report["companies_matched"] = len(matched_accounts)
            return report

        pending_domains = list(
            dict.fromkeys(domain for domain, _ in pending_keys)
        )

        timeout = httpx.Timeout(
            min(settings.provider_timeout_seconds, 15.0)
        )

        with httpx.Client(timeout=timeout) as client:

            for start in range(
                0,
                len(pending_domains),
                MAX_DOMAINS_PER_REQUEST,
            ):
                batch = pending_domains[
                    start:start + MAX_DOMAINS_PER_REQUEST
                ]
                batch_domain_set = set(batch)

                batch_keys = [
                    key for key in pending_keys
                    if key[0] in batch_domain_set
                ]

                company_names = sorted({
                    str(candidate["company_name"]).strip()
                    for key in batch_keys
                    for candidate in account_map[key]
                    if candidate.get("company_name")
                })

                report["api_requests"] += 1

                try:
                    people = self._search(
                        client,
                        batch,
                        company_names,
                        effective_titles,
                        max_people,
                    )

                except (httpx.HTTPError, ValueError, RuntimeError):
                    report["errors"] += 1
                    continue

                report["api_people_returned"] += len(people)

                people_by_account: dict[
                    tuple[str, str], list[dict]
                ] = {
                    key: [] for key in batch_keys
                }

                for person in people:

                    if not isinstance(person, dict):
                        report["people_rejected_invalid_record"] += 1
                        continue

                    position = person.get("primary_position") or {}
                    if not isinstance(position, dict):
                        position = {}

                    company = position.get("company") or {}
                    if not isinstance(company, dict):
                        company = {}

                    person_domain = _domain(
                        company.get("website") or company.get("domain")
                    )
                    person_company_key = _company_key(company.get("name"))

                    # Classify company-identity failures separately. This keeps
                    # the strict domain + employer-name guard while showing
                    # exactly which part of the returned company did not match.
                    if not person_domain:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_domain_missing"] += 1
                        continue

                    domain_accounts = [
                        key for key in batch_keys if key[0] == person_domain
                    ]

                    if not domain_accounts:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_domain_mismatch"] += 1
                        continue

                    matching_accounts = [
                        key
                        for key in domain_accounts
                        if _company_keys_match(
                            key[1],
                            person_company_key,
                        )
                    ]

                    if not matching_accounts:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_company_name_mismatch"] += 1
                        continue

                    if len(matching_accounts) > 1:
                        report["people_rejected_company_mismatch"] += 1
                        report["people_rejected_ambiguous_company_match"] += 1
                        continue

                    account_key = matching_accounts[0]

                    name = person.get("full_name")
                    if not isinstance(name, str) or not name.strip():
                        report["people_rejected_missing_name"] += 1
                        continue

                    title = (
                        position.get("job_title")
                        or position.get("normalized_job_title")
                        or ""
                    )

                    if not isinstance(title, str):
                        title = ""

                    if not title.strip():
                        report["people_rejected_missing_title"] += 1
                        continue

                    report["people_accepted_from_api"] += 1

                    location_data = person.get("location") or {}

                    if not isinstance(location_data, dict):
                        location_data = {}

                    location = ", ".join(
                        str(value).strip()
                        for value in (
                            location_data.get("city"),
                            location_data.get("state"),
                            location_data.get("country"),
                        )
                        if value
                    )

                    decision_maker = {
                        "name": name.strip(),
                        "title": title.strip(),
                        "linkedin_url": person.get("linkedin_url"),
                        "location": location,
                        "confidence": 0.75,
                        "source_name": self.name,
                        "source_url": "https://getprospect.com/",
                    }

                    people_by_account[account_key] = merge_decision_makers(
                        people_by_account[account_key],
                        [decision_maker],
                    )

                searched_at = datetime.now(timezone.utc)
                expires_at = searched_at + timedelta(
                    days=cache_ttl_days
                )

                # Cache every successfully searched account, including
                # accounts for which GetProspect returned zero people.
                for account_key in batch_keys:
                    domain, company_key = account_key
                    account_people = people_by_account[account_key]

                    if cache_enabled:
                        cached_record = db.scalar(
                            select(GetProspectSearchCache).where(
                                GetProspectSearchCache.domain == domain,
                                GetProspectSearchCache.company_key == company_key,
                                GetProspectSearchCache.criteria_key == criteria_key,
                            )
                        )

                        if cached_record is None:
                            cached_record = GetProspectSearchCache(
                                domain=domain,
                                company_key=company_key,
                                criteria_key=criteria_key,
                                people=account_people,
                                searched_at=searched_at,
                                expires_at=expires_at,
                            )
                            db.add(cached_record)
                        else:
                            cached_record.people = account_people
                            cached_record.searched_at = searched_at
                            cached_record.expires_at = expires_at

                    if account_people:
                        matched_accounts.add(account_key)

                    attach_people(account_key, account_people)

                if cache_enabled:
                    db.flush()

        report["companies_matched"] = len(matched_accounts)

        return report
