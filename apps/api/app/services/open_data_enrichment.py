from __future__ import annotations

import hashlib
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.entities import PublicCompanyDataCache


USER_AGENT = (
    "RINGO-SCRAPER/1.0 (https://app.ringooutbound.com; "
    "contact: ahsam@ringooutbound.com)"
)
SEC_USER_AGENT = "RINGO SCRAPER admin ahsam@ringooutbound.com"

_PROVIDER_INTERVALS = {
    "wikidata": 0.30,       # Wikimedia public API: stay below 4 requests/second.
    "gleif": 1.05,          # GLEIF public search service: conservative 60/minute.
    "sec": 0.15,            # SEC EDGAR: maximum 10 requests/second.
    "usaspending": 0.50,    # Conservative spacing for the public federal API.
}
_provider_locks = {name: threading.Lock() for name in _PROVIDER_INTERVALS}
_provider_last_request = {name: 0.0 for name in _PROVIDER_INTERVALS}
_sec_tickers_lock = threading.Lock()
_sec_tickers_cache: tuple[float, list[dict]] | None = None


LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "l l c", "ltd", "limited", "corp",
    "corporation", "co", "company", "pllc", "lp", "llp", "pc", "p c",
}


def _normal_name(value: str | None) -> str:
    tokens = re.findall(r"[a-z0-9]+", (value or "").casefold())
    while tokens and " ".join(tokens[-2:]) in LEGAL_SUFFIXES:
        tokens = tokens[:-2]
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _domain(value: str | None) -> str | None:
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    if not candidate.startswith(("http://", "https://")):
        candidate = "https://" + candidate
    try:
        host = (urlsplit(candidate).hostname or "").lower().strip(".")
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return None
    return host


def _country_is_us(value: str | None) -> bool:
    normalized = (value or "").strip().casefold()
    return normalized in {"us", "usa", "united states", "united states of america"}


def _country_code(value: str | None) -> str | None:
    normalized = (value or "").strip().casefold()
    mapping = {
        "us": "US", "usa": "US", "united states": "US",
        "united states of america": "US", "uk": "GB",
        "united kingdom": "GB", "great britain": "GB",
        "canada": "CA", "australia": "AU", "india": "IN",
        "pakistan": "PK", "germany": "DE", "france": "FR",
        "ireland": "IE", "netherlands": "NL", "new zealand": "NZ",
    }
    return mapping.get(normalized, value.upper() if len(value or "") == 2 else None)


def _employee_range(count: int | None) -> str | None:
    if count is None or count < 0:
        return None
    bands = (
        (10, "1–10"), (50, "11–50"), (100, "51–100"),
        (200, "101–200"), (500, "201–500"), (1000, "501–1,000"),
        (5000, "1,001–5,000"), (10000, "5,001–10,000"),
    )
    for upper, label in bands:
        if count <= upper:
            return label
    return "10,001+"


def _throttle(provider: str) -> None:
    lock = _provider_locks[provider]
    with lock:
        interval = _PROVIDER_INTERVALS[provider]
        elapsed = time.monotonic() - _provider_last_request[provider]
        if elapsed < interval:
            time.sleep(interval - elapsed)
        _provider_last_request[provider] = time.monotonic()


def _get_json(
    provider: str,
    url: str,
    *,
    params: dict | None = None,
    sec: bool = False,
) -> dict:
    _throttle(provider)
    headers = {
        "User-Agent": SEC_USER_AGENT if sec else USER_AGENT,
        "Accept": "application/json",
    }
    with httpx.Client(timeout=12.0, follow_redirects=False, headers=headers) as client:
        response = client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"{provider} returned an unexpected response.")
    return payload


def _post_json(provider: str, url: str, payload: dict) -> dict:
    _throttle(provider)
    with httpx.Client(
        timeout=12.0,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    ) as client:
        response = client.post(url, json=payload)
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise ValueError(f"{provider} returned an unexpected response.")
    return result


def _wikidata_claim_values(entity: dict, property_id: str) -> list[dict]:
    claims = (entity.get("claims") or {}).get(property_id) or []
    values = []
    for statement in claims:
        if statement.get("rank") == "deprecated":
            continue
        mainsnak = statement.get("mainsnak") or {}
        data = mainsnak.get("datavalue") or {}
        value = data.get("value")
        if value is None:
            continue
        qualifiers = statement.get("qualifiers") or {}
        point_in_time = None
        dates = qualifiers.get("P585") or []
        if dates:
            point_in_time = (
                (dates[0].get("datavalue") or {}).get("value") or {}
            ).get("time")
        values.append({
            "value": value,
            "date": point_in_time,
            "rank": statement.get("rank"),
        })
    return values


def _wikidata_latest(entity: dict, property_id: str) -> dict | None:
    values = _wikidata_claim_values(entity, property_id)
    if not values:
        return None

    def sort_key(item):
        raw = str(item.get("date") or "")
        match = re.search(r"(\d{4})-(\d{2})-(\d{2})", raw)
        date_key = match.group(0) if match else ""
        preferred = 1 if item.get("rank") == "preferred" else 0
        return date_key, preferred

    return max(values, key=sort_key)


def _wikidata_year(raw: str | None) -> int | None:
    match = re.search(r"(\d{4})", str(raw or ""))
    if not match:
        return None
    year = int(match.group(1))
    current_year = datetime.now(timezone.utc).year
    return year if 1700 <= year <= current_year else None


def _wikidata_quantity(value: dict | None) -> tuple[float | None, str | None]:
    if not isinstance(value, dict):
        return None, None
    try:
        amount = float(Decimal(str(value.get("amount", "")).lstrip("+")))
    except (InvalidOperation, ValueError, TypeError):
        return None, None
    unit = str(value.get("unit") or "")
    unit_id = unit.rsplit("/", 1)[-1] if unit and unit != "1" else ""
    currency_codes = {
        "Q4917": "USD", "Q25224": "GBP", "Q4916": "EUR",
        "Q199": "CAD", "Q4918": "JPY", "Q232": "AUD",
        "Q25224": "GBP", "Q1813": "CHF", "Q174": "EUR",
    }
    return amount, currency_codes.get(unit_id, unit_id or None)


def _wikidata_company(candidate: dict) -> dict:
    name = str(candidate.get("company_name") or "").strip()
    if not name:
        return {}

    search = _get_json(
        "wikidata",
        "https://www.wikidata.org/w/api.php",
        params={
            "action": "wbsearchentities",
            "search": name,
            "language": "en",
            "format": "json",
            "type": "item",
            "limit": 8,
        },
    )
    results = search.get("search") or []
    desired_name = _normal_name(name)
    desired_domain = _domain(candidate.get("website"))
    ranked = []

    for item in results:
        qid = str(item.get("id") or "")
        label = _normal_name(item.get("label"))
        if not qid or label != desired_name:
            continue
        entity_payload = _get_json(
            "wikidata",
            f"https://www.wikidata.org/wiki/Special:EntityData/{qid}.json",
        )
        entity = (entity_payload.get("entities") or {}).get(qid) or {}
        website_domains = set()
        for claim in _wikidata_claim_values(entity, "P856"):
            raw_url = claim.get("value")
            if isinstance(raw_url, str):
                domain = _domain(raw_url)
                if domain:
                    website_domains.add(domain)
        domain_match = bool(desired_domain and desired_domain in website_domains)
        instance_ids = {
            str((claim.get("value") or {}).get("id") or "")
            for claim in _wikidata_claim_values(entity, "P31")
            if isinstance(claim.get("value"), dict)
        }
        is_company = bool(instance_ids.intersection({
            "Q783794", "Q43229", "Q6881511", "Q167037",
            "Q891723", "Q4830453",
        }))
        if not domain_match and not is_company:
            continue
        if not domain_match and desired_domain:
            continue
        ranked.append((2 if domain_match else 1, qid, entity))

    if not ranked:
        return {}
    ranked.sort(key=lambda value: value[0], reverse=True)
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        return {}
    _, qid, entity = ranked[0]

    output = {
        "public_data": {
            "wikidata": {
                "qid": qid,
                "label": (entity.get("labels") or {}).get("en", {}).get("value"),
                "url": f"https://www.wikidata.org/wiki/{qid}",
            }
        },
        "source_names": ["Wikidata"],
        "source_urls": [f"https://www.wikidata.org/wiki/{qid}"],
    }

    employee = _wikidata_latest(entity, "P1128")
    if employee:
        value = employee.get("value")
        try:
            count = int(float(Decimal(str(value.get("amount", "")).lstrip("+"))))
        except (InvalidOperation, ValueError, TypeError, AttributeError):
            count = None
        employee_year = _wikidata_year(employee.get("date"))
        current_year = datetime.now(timezone.utc).year
        if count is not None and count >= 0 and (
            employee_year is None or current_year - employee_year <= 5
        ):
            output["employee_count"] = count
            output["employee_range"] = _employee_range(count)
            output["public_data"]["wikidata"]["employees_as_of"] = employee_year

    revenue = _wikidata_latest(entity, "P2139")
    if revenue:
        amount, currency = _wikidata_quantity(revenue.get("value"))
        revenue_year = _wikidata_year(revenue.get("date"))
        current_year = datetime.now(timezone.utc).year
        if amount is not None and (
            revenue_year is None or current_year - revenue_year <= 4
        ):
            rounded = f"{amount:,.0f}" if amount >= 0 else str(amount)
            output["annual_revenue"] = (
                f"{currency} {rounded}" if currency else rounded
            )
            output["public_data"]["wikidata"]["revenue_as_of"] = revenue_year

    inception = _wikidata_latest(entity, "P571")
    if inception:
        output["founded_year"] = _wikidata_year(
            (inception.get("value") or {}).get("time")
        )
    output["firmographic_confidence"] = 0.90 if desired_domain else 0.82
    return output


def _load_sec_tickers() -> list[dict]:
    global _sec_tickers_cache
    now = time.monotonic()
    with _sec_tickers_lock:
        if _sec_tickers_cache and now - _sec_tickers_cache[0] < 12 * 60 * 60:
            return _sec_tickers_cache[1]
        payload = _get_json(
            "sec",
            "https://www.sec.gov/files/company_tickers.json",
            sec=True,
        )
        values = payload.values() if isinstance(payload, dict) else []
        tickers = [
            item for item in values
            if isinstance(item, dict)
            and item.get("title")
            and item.get("cik_str")
        ]
        _sec_tickers_cache = (now, tickers)
        return tickers


def _sec_fact_value(facts: dict, taxonomy: str, concepts: tuple[str, ...], annual_only=True):
    taxonomy_facts = (facts.get("facts") or {}).get(taxonomy) or {}
    allowed_forms = {"10-K", "20-F", "40-F"}
    for concept in concepts:
        entry = taxonomy_facts.get(concept)
        if not isinstance(entry, dict):
            continue
        units = entry.get("units") or {}
        candidates = []
        for unit_name, records in units.items():
            if annual_only and unit_name not in {"USD", "pure"}:
                continue
            for record in records or []:
                if record.get("form") not in allowed_forms:
                    continue
                filed = str(record.get("filed") or "")
                if len(filed) < 4:
                    continue
                end_year = _wikidata_year(record.get("end"))
                if end_year is None or datetime.now(timezone.utc).year - end_year > 5:
                    continue
                start = record.get("start")
                end = record.get("end")
                if start and end:
                    try:
                        duration = (
                            datetime.fromisoformat(end)
                            - datetime.fromisoformat(start)
                        ).days
                    except ValueError:
                        continue
                    if not 300 <= duration <= 400:
                        continue
                candidates.append((filed, record, unit_name))
        if candidates:
            candidates.sort(key=lambda item: (item[0], str(item[1].get("end") or "")), reverse=True)
            filed, record, unit_name = candidates[0]
            return record.get("val"), filed, record.get("end"), unit_name
    return None


def _sec_company(candidate: dict) -> dict:
    if not _country_is_us(candidate.get("country")):
        return {}
    name = _normal_name(candidate.get("company_name"))
    if not name:
        return {}
    matches = [
        row for row in _load_sec_tickers()
        if _normal_name(str(row.get("title") or "")) == name
    ]
    if len(matches) != 1:
        return {}

    item = matches[0]
    cik = int(item["cik_str"])
    facts = _get_json(
        "sec",
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json",
        sec=True,
    )
    actual_name = _normal_name(str(facts.get("entityName") or item.get("title") or ""))
    if actual_name != name:
        return {}

    output = {
        "public_data": {
            "sec_edgar": {
                "cik": f"{cik:010d}",
                "ticker": item.get("ticker"),
                "registrant_name": facts.get("entityName") or item.get("title"),
                "url": f"https://www.sec.gov/edgar/browse/?CIK={cik}",
            }
        },
        "source_names": ["SEC EDGAR"],
        "source_urls": [f"https://www.sec.gov/edgar/browse/?CIK={cik}"],
        "firmographic_confidence": 0.98,
    }
    employee = _sec_fact_value(
        facts, "dei", ("EntityNumberOfEmployees",), annual_only=False
    )
    if employee:
        value, filed, period_end, _ = employee
        try:
            count = int(Decimal(str(value)))
        except (InvalidOperation, ValueError, TypeError):
            count = None
        if count is not None and count >= 0:
            output["employee_count"] = count
            output["employee_range"] = _employee_range(count)
            output["public_data"]["sec_edgar"]["employees_filed"] = count
            output["public_data"]["sec_edgar"]["employees_period_end"] = period_end
            output["public_data"]["sec_edgar"]["employees_filed_date"] = filed

    revenue = _sec_fact_value(
        facts,
        "us-gaap",
        (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "SalesRevenueGoodsNet",
            "SalesRevenueServicesNet",
        ),
    )
    if revenue:
        value, filed, period_end, unit_name = revenue
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            amount = None
        if amount is not None:
            output["annual_revenue"] = f"{unit_name} {amount:,.0f}"
            output["public_data"]["sec_edgar"]["annual_revenue"] = output["annual_revenue"]
            output["public_data"]["sec_edgar"]["revenue_period_end"] = period_end
            output["public_data"]["sec_edgar"]["revenue_filed_date"] = filed
    return output


def _gleif_company(candidate: dict) -> dict:
    name = str(candidate.get("company_name") or "").strip()
    if not name:
        return {}
    params = {
        "filter[entity.legalName]": name,
        "page[size]": 10,
    }
    country_code = _country_code(candidate.get("country"))
    if country_code:
        params["filter[entity.legalAddress.country]"] = country_code
    payload = _get_json(
        "gleif",
        "https://api.gleif.org/api/v1/lei-records",
        params=params,
    )
    desired = _normal_name(name)
    exact = []
    for record in payload.get("data") or []:
        attrs = record.get("attributes") or {}
        entity = attrs.get("entity") or {}
        legal_name = ((entity.get("legalName") or {}).get("name")) or ""
        if _normal_name(legal_name) == desired:
            exact.append((record, attrs, entity))
    if len(exact) != 1:
        return {}

    record, attrs, entity = exact[0]
    lei = record.get("id")
    legal_address = entity.get("legalAddress") or {}
    address_lines = legal_address.get("addressLines") or []
    address_parts = address_lines + [
        legal_address.get("city"),
        legal_address.get("region"),
        legal_address.get("postalCode"),
        legal_address.get("country"),
    ]
    registered_address = ", ".join(
        str(part).strip() for part in address_parts if part
    )
    registration = attrs.get("registration") or {}
    output = {
        "public_data": {
            "gleif": {
                "lei": lei,
                "legal_name": ((entity.get("legalName") or {}).get("name")),
                "entity_status": entity.get("status"),
                "registration_status": registration.get("status"),
                "registered_address": registered_address or None,
                "jurisdiction": entity.get("jurisdiction"),
                "last_update": registration.get("lastUpdateDate"),
                "url": f"https://search.gleif.org/#/record/{lei}" if lei else None,
            }
        },
        "source_names": ["GLEIF LEI"],
        "source_urls": (
            [f"https://search.gleif.org/#/record/{lei}"] if lei else []
        ),
        "firmographic_confidence": 0.95,
    }
    if registered_address and not candidate.get("headquarters"):
        output["headquarters"] = f"Registered address: {registered_address}"
    return output


def _usaspending_company(candidate: dict) -> dict:
    if not _country_is_us(candidate.get("country")):
        return {}
    name = str(candidate.get("company_name") or "").strip()
    desired = _normal_name(name)
    if not desired:
        return {}
    payload = _post_json(
        "usaspending",
        "https://api.usaspending.gov/api/v2/recipient/",
        {
            "keyword": name,
            "limit": 30,
            "page": 1,
            "sort": "amount",
            "order": "desc",
            "award_type": "contracts",
        },
    )
    exact = [
        row for row in (payload.get("results") or [])
        if _normal_name(str(row.get("name") or "")) == desired
    ]
    if len(exact) != 1:
        return {}
    row = exact[0]
    recipient_id = row.get("id")
    amount = row.get("amount")
    try:
        amount_text = f"USD {Decimal(str(amount)):,.0f}" if amount is not None else None
    except (InvalidOperation, ValueError, TypeError):
        amount_text = None
    source_url = (
        f"https://www.usaspending.gov/recipient/{recipient_id}/latest"
        if recipient_id else "https://www.usaspending.gov/"
    )
    return {
        "public_data": {
            "usaspending": {
                "recipient_name": row.get("name"),
                "uei": row.get("uei"),
                "duns": row.get("duns"),
                "recipient_level": row.get("recipient_level"),
                "trailing_12_month_award_amount": amount_text,
                "url": source_url,
            }
        },
        "source_names": ["USAspending.gov"],
        "source_urls": [source_url],
    }


def _identity_key(candidate: dict) -> str:
    identity = "|".join((
        _domain(candidate.get("website")) or "",
        _normal_name(candidate.get("company_name")),
        str(candidate.get("city") or "").strip().casefold(),
        str(candidate.get("region") or "").strip().casefold(),
        str(candidate.get("country") or "").strip().casefold(),
    ))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _merge_public_data(existing: dict | None, incoming: dict | None) -> dict:
    result = dict(existing or {})
    for provider, value in (incoming or {}).items():
        if value:
            current = dict(result.get(provider) or {})
            current.update({
                key: item for key, item in value.items()
                if item is not None and item != ""
            })
            result[provider] = current
    return result


def _apply_result(candidate: dict, result: dict) -> bool:
    changed = False
    for field in (
        "employee_count", "employee_range", "annual_revenue",
        "founded_year", "company_type", "headquarters",
    ):
        if candidate.get(field) is None and result.get(field) is not None:
            candidate[field] = result[field]
            changed = True

    candidate["public_data"] = _merge_public_data(
        candidate.get("public_data"),
        result.get("public_data"),
    )
    candidate["source_names"] = list(dict.fromkeys(
        (candidate.get("source_names") or [])
        + (result.get("source_names") or [])
    ))
    candidate["source_urls"] = list(dict.fromkeys(
        (candidate.get("source_urls") or [])
        + (result.get("source_urls") or [])
    ))

    contributing_sources = []
    if result.get("employee_count") is not None or result.get("employee_range") is not None:
        if "SEC EDGAR" in (result.get("source_names") or []):
            contributing_sources.append("SEC EDGAR")
        elif "Wikidata" in (result.get("source_names") or []):
            contributing_sources.append("Wikidata")
    if result.get("annual_revenue") is not None:
        if "SEC EDGAR" in (result.get("source_names") or []):
            contributing_sources.append("SEC EDGAR")
        elif "Wikidata" in (result.get("source_names") or []):
            contributing_sources.append("Wikidata")
    if result.get("founded_year") is not None and "Wikidata" in (result.get("source_names") or []):
        contributing_sources.append("Wikidata")
    if result.get("headquarters") is not None and "GLEIF LEI" in (result.get("source_names") or []):
        contributing_sources.append("GLEIF LEI")
    if contributing_sources:
        current_sources = [
            item.strip()
            for item in str(candidate.get("firmographic_source") or "").split(";")
            if item.strip()
        ]
        candidate["firmographic_source"] = "; ".join(list(dict.fromkeys(
            current_sources + contributing_sources
        )))
        confidence = result.get("firmographic_confidence")
        if confidence is not None:
            existing_confidence = candidate.get("firmographic_confidence")
            candidate["firmographic_confidence"] = max(
                float(existing_confidence or 0), float(confidence)
            )
    return changed


def enrich_public_company_data(
    candidates: list[dict],
    *,
    db: Session | None = None,
) -> dict:
    """Enrich prospects from free public data sources, with persistent caching.

    No paid provider, credit balance, subscription, or API key is used.
    Provider usage policies and rate limits are respected through throttling
    and a 30-day cache. Unsupported or ambiguous matches are never guessed.
    """

    report = {
        "companies_checked": 0,
        "companies_with_public_data": 0,
        "companies_with_firmographics": 0,
        "employee_counts_found": 0,
        "revenues_found": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "cache_saved": 0,
        "provider_errors": 0,
        "sources_matched": {},
    }
    if not getattr(settings, "open_data_enrichment_enabled", True):
        return report

    try:
        maximum = max(0, int(getattr(settings, "open_data_enrichment_max_leads", 50)))
    except (TypeError, ValueError):
        maximum = 50
    selected = candidates[:maximum]
    report["companies_checked"] = len(selected)
    try:
        ttl_days = max(1, int(getattr(settings, "open_data_enrichment_cache_ttl_days", 30)))
    except (TypeError, ValueError):
        ttl_days = 30

    now = datetime.now(timezone.utc)
    pending = []
    cache_enabled = db is not None

    for candidate in selected:
        key = _identity_key(candidate)
        cached = (
            db.get(PublicCompanyDataCache, key)
            if cache_enabled and key else None
        )
        expiry = cached.expires_at if cached else None
        if expiry and expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if cached and expiry and expiry > now:
            report["cache_hits"] += 1
            payload = cached.payload or {}
            _apply_result(candidate, payload)
            _count_sources(report, payload)
            if payload.get("public_data"):
                report["companies_with_public_data"] += 1
            if any(payload.get(field) is not None for field in (
                "employee_count", "employee_range", "annual_revenue",
                "founded_year", "company_type", "headquarters",
            )):
                report["companies_with_firmographics"] += 1
            if payload.get("employee_count") is not None:
                report["employee_counts_found"] += 1
            if payload.get("annual_revenue") is not None:
                report["revenues_found"] += 1
        else:
            report["cache_misses"] += 1
            pending.append((candidate, key, cached))

    def process(item):
        candidate, key, cached = item
        result = {
            "public_data": {},
            "source_names": [],
            "source_urls": [],
        }
        errors = 0
        providers = (
            ("Wikidata", _wikidata_company),
            ("SEC EDGAR", _sec_company),
            ("GLEIF LEI", _gleif_company),
            ("USAspending.gov", _usaspending_company),
        )
        for provider_name, provider_fn in providers:
            try:
                provider_result = provider_fn(candidate)
                if provider_result:
                    result["public_data"] = _merge_public_data(
                        result["public_data"],
                        provider_result.get("public_data"),
                    )
                    result["source_names"] = list(dict.fromkeys(
                        result["source_names"] + (provider_result.get("source_names") or [])
                    ))
                    result["source_urls"] = list(dict.fromkeys(
                        result["source_urls"] + (provider_result.get("source_urls") or [])
                    ))
                    for field in (
                        "employee_count", "employee_range", "annual_revenue",
                        "founded_year", "company_type", "headquarters",
                    ):
                        if provider_result.get(field) is not None and result.get(field) is None:
                            result[field] = provider_result[field]
                    confidence = provider_result.get("firmographic_confidence")
                    if confidence is not None:
                        result["firmographic_confidence"] = max(
                            float(result.get("firmographic_confidence") or 0),
                            float(confidence),
                        )
            except Exception:
                errors += 1
        return candidate, key, cached, result, errors

    if pending:
        # Provider-level throttles remain in force across workers.
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=min(3, len(pending))) as executor:
            futures = [executor.submit(process, item) for item in pending]
            for future in as_completed(futures):
                try:
                    candidate, key, cached, result, errors = future.result()
                except Exception:
                    report["provider_errors"] += 1
                    continue
                report["provider_errors"] += errors
                _apply_result(candidate, result)
                if result.get("public_data"):
                    report["companies_with_public_data"] += 1
                if result.get("employee_count") is not None or result.get("employee_range") is not None:
                    report["companies_with_firmographics"] += 1
                if result.get("employee_count") is not None:
                    report["employee_counts_found"] += 1
                if result.get("annual_revenue") is not None:
                    report["revenues_found"] += 1
                _count_sources(report, result)

                # Cache successful empty lookups too, but do not cache a
                # partially failed set of providers as a completed result.
                if db is not None and key and errors == 0:
                    fetched_at = datetime.now(timezone.utc)
                    expires_at = fetched_at + timedelta(days=ttl_days)
                    if cached is None:
                        db.add(PublicCompanyDataCache(
                            identity_key=key,
                            payload=result,
                            fetched_at=fetched_at,
                            expires_at=expires_at,
                        ))
                    else:
                        cached.payload = result
                        cached.fetched_at = fetched_at
                        cached.expires_at = expires_at
                    report["cache_saved"] += 1

    if db is not None and report["cache_saved"]:
        db.flush()
    return report


def _count_sources(report: dict, payload: dict) -> None:
    for source in (payload.get("source_names") or []):
        counts = report["sources_matched"]
        counts[source] = counts.get(source, 0) + 1
