from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.services import enrichment as website_enrichment
from app.services.normalization import normalize_company, normalize_domain
from app.services.providers.osm import OpenStreetMapProvider
from app.services.providers.overture import OvertureProvider


def _location_key(value: str | None) -> str:
    raw = str(value or "").strip().casefold()
    if "-" in raw:
        raw = raw.rsplit("-", 1)[-1]
    compact = normalize_company(raw)
    state_aliases = {
        "texas": "tx",
        "california": "ca",
        "florida": "fl",
        "newyork": "ny",
        "illinois": "il",
        "ohio": "oh",
        "georgia": "ga",
        "arizona": "az",
        "washington": "wa",
        "pennsylvania": "pa",
    }
    return state_aliases.get(compact, compact)


def _lead_location(lead, fallback_location: str | None = None) -> str | None:
    city = str(getattr(lead, "city", None) or "").strip()
    region = str(getattr(lead, "region", None) or "").strip()
    country = str(getattr(lead, "country", None) or "").strip()
    if not city:
        return None
    return ", ".join(part for part in (city, region, country) if part)


def _candidate_matches_lead(lead, candidate: dict) -> bool:
    lead_name = normalize_company(getattr(lead, "company_name", "") or "")
    candidate_name = normalize_company(candidate.get("company_name") or "")
    if not lead_name or not candidate_name:
        return False

    similarity = SequenceMatcher(None, lead_name, candidate_name).ratio()
    if lead_name != candidate_name and similarity < 0.94:
        return False

    lead_city = _location_key(getattr(lead, "city", None))
    candidate_city = _location_key(candidate.get("city"))
    if lead_city and candidate_city and lead_city != candidate_city:
        return False

    lead_region = _location_key(getattr(lead, "region", None))
    candidate_region = _location_key(candidate.get("region"))
    if lead_region and candidate_region and lead_region != candidate_region:
        return False

    return True


def _append_unique(values: list, value: str | None) -> list:
    result = list(values or [])
    if value and value.casefold() not in {
        str(item).casefold() for item in result if item
    }:
        result.append(value)
    return result


def _fetch_candidate_page(url: str) -> tuple[str, str] | None:
    normalized = website_enrichment._normalize_website(url)
    if not normalized or not website_enrichment._is_public_url(normalized):
        return None

    headers = {
        "User-Agent": settings.website_enrichment_user_agent,
        "Accept": "text/html,application/xhtml+xml",
    }
    timeout = httpx.Timeout(settings.website_enrichment_timeout_seconds)
    diagnostics = {}
    with httpx.Client(
        timeout=timeout,
        headers=headers,
        follow_redirects=False,
    ) as client:
        result = website_enrichment._fetch_html_with_final_url(
            client,
            normalized,
            diagnostics=diagnostics,
        )
    return result


def discover_official_domains(
    leads: list,
    verify_identity,
    fallback_location: str | None = None,
) -> dict:
    """Discover candidate domains from public business-place datasets.

    A candidate is never written to the prospect as its official website until
    the live site independently passes the same company-identity verifier used
    by the website checker. Search-engine scraping and access-control bypasses
    are deliberately not used.
    """
    report = {
        "checked": len(leads),
        "counts": {
            "discovered": 0,
            "candidate_needs_review": 0,
            "no_match": 0,
            "provider_unavailable": 0,
            "skipped_verified": 0,
            "skipped_no_location": 0,
        },
        "provider_errors": [],
        "providers_used": [],
        "details": [],
        "note": (
            "Official domains are only saved after a public business listing "
            "and the live website both support the same company identity."
        ),
    }
    now = datetime.now(timezone.utc)
    groups = defaultdict(list)

    for lead in leads:
        evidence = dict(getattr(lead, "website_evidence", None) or {})
        existing = evidence.get("official_domain_verification") or {}
        if isinstance(existing, dict) and existing.get("status") == "verified":
            report["counts"]["skipped_verified"] += 1
            continue

        location = _lead_location(lead, fallback_location)
        if not location:
            evidence["official_domain_discovery"] = {
                "status": "skipped_no_location",
                "checked_at": now.isoformat(),
                "note": "A city-level location is required for a safe exact-name business lookup.",
            }
            lead.website_evidence = evidence
            report["counts"]["skipped_no_location"] += 1
            continue
        groups[location.casefold()].append((location, lead))

    if not groups:
        return report

    overture = OvertureProvider()
    osm = OpenStreetMapProvider()

    for group in groups.values():
        location = group[0][0]
        group_leads = [item[1] for item in group]
        names = list(dict.fromkeys(
            str(lead.company_name).strip()
            for lead in group_leads
            if getattr(lead, "company_name", None)
        ))
        candidates = []

        try:
            overture_results = overture.lookup_company_domains(
                names,
                location,
                limit=min(200, max(20, len(names) * 4)),
            )
            candidates.extend(overture_results or [])
            if overture_results:
                report["providers_used"] = _append_unique(
                    report["providers_used"], overture.name
                )
        except Exception as exc:
            report["provider_errors"].append({
                "provider": overture.name,
                "location": location,
                "error_type": type(exc).__name__,
            })

        # OSM is the independent fallback for business listings not indexed
        # in Overture. One bounded query covers every name in this locality.
        names_without_overture = [
            lead.company_name
            for lead in group_leads
            if not any(
                _candidate_matches_lead(lead, candidate)
                for candidate in candidates
            )
        ]
        if names_without_overture:
            try:
                osm_results = osm.lookup_company_domains(
                    names_without_overture,
                    location,
                    limit=min(200, max(20, len(names_without_overture) * 4)),
                )
                candidates.extend(osm_results or [])
                if osm_results:
                    report["providers_used"] = _append_unique(
                        report["providers_used"], osm.name
                    )
            except Exception as exc:
                report["provider_errors"].append({
                    "provider": osm.name,
                    "location": location,
                    "error_type": type(exc).__name__,
                })

        for lead in group_leads:
            matching = [
                candidate for candidate in candidates
                if candidate.get("website") and _candidate_matches_lead(lead, candidate)
            ]
            # Prefer Overture confidence, then retain source diversity.
            matching.sort(
                key=lambda item: float(item.get("confidence") or 0),
                reverse=True,
            )

            if not matching:
                has_provider_error = any(
                    error.get("location", "").casefold() == location.casefold()
                    for error in report["provider_errors"]
                )
                status = "provider_unavailable" if has_provider_error else "no_match"
                evidence = dict(getattr(lead, "website_evidence", None) or {})
                evidence["official_domain_discovery"] = {
                    "status": status,
                    "checked_at": now.isoformat(),
                    "searched_location": location,
                    "note": (
                        "The public business lookup was temporarily unavailable."
                        if has_provider_error else
                        "No exact-name company website was found in the checked public business listings."
                    ),
                }
                lead.website_evidence = evidence
                report["counts"][status] += 1
                report["details"].append({
                    "company_name": lead.company_name,
                    "status": status,
                })
                continue

            found_review_candidate = False
            verified_candidate = False
            tried = set()

            for candidate in matching[:3]:
                candidate_url = website_enrichment._normalize_website(
                    str(candidate.get("website") or "")
                )
                if not candidate_url:
                    continue
                candidate_domain = normalize_domain(candidate_url)
                if not candidate_domain or candidate_domain in tried:
                    continue
                tried.add(candidate_domain)

                diagnostics = {}
                try:
                    if not website_enrichment._is_public_url(candidate_url):
                        diagnostics = {"category": "unsafe_or_invalid_url"}
                        page = None
                    else:
                        headers = {
                            "User-Agent": settings.website_enrichment_user_agent,
                            "Accept": "text/html,application/xhtml+xml",
                        }
                        timeout = httpx.Timeout(settings.website_enrichment_timeout_seconds)
                        with httpx.Client(
                            timeout=timeout,
                            headers=headers,
                            follow_redirects=False,
                        ) as client:
                            page = website_enrichment._fetch_html_with_final_url(
                                client,
                                candidate_url,
                                diagnostics=diagnostics,
                            )
                except Exception as exc:
                    page = None
                    diagnostics = {"category": "candidate_fetch_error", "error_type": type(exc).__name__}

                if not page:
                    continue

                html, final_url = page
                identity = verify_identity(lead, html, final_url)
                if identity.get("status") != "verified":
                    if not found_review_candidate:
                        evidence = dict(getattr(lead, "website_evidence", None) or {})
                        evidence["official_domain_discovery"] = {
                            "status": "candidate_needs_review",
                            "checked_at": now.isoformat(),
                            "candidate_url": final_url,
                            "candidate_name": candidate.get("company_name"),
                            "candidate_source": candidate.get("source_name"),
                            "candidate_record_url": candidate.get("source_url"),
                            "verification": identity,
                            "note": "A public business listing suggested this URL, but the live page did not provide enough identity evidence to replace the current website.",
                        }
                        lead.website_evidence = evidence
                        found_review_candidate = True
                    continue

                old_website = getattr(lead, "website", None)
                evidence = dict(getattr(lead, "website_evidence", None) or {})
                discovery_evidence = {
                    "status": "verified",
                    "checked_at": now.isoformat(),
                    "candidate_url": final_url,
                    "candidate_name": candidate.get("company_name"),
                    "candidate_source": candidate.get("source_name"),
                    "candidate_record_url": candidate.get("source_url"),
                    "previous_listed_url": old_website if old_website and old_website != final_url else None,
                    "verification": identity,
                    "note": "RINGO found this domain in a public business listing and independently verified the live company identity.",
                }
                evidence["official_domain_discovery"] = discovery_evidence
                evidence["official_domain_verification"] = identity
                lead.website_evidence = evidence
                lead.website = final_url
                lead.domain = normalize_domain(final_url)
                lead.website_status = "has_website"
                lead.website_status_reason = (
                    "RINGO discovered this alternative domain in a public business listing "
                    "and independently verified the live company identity."
                )
                lead.website_checked_at = now
                lead.source_names = _append_unique(
                    getattr(lead, "source_names", None),
                    str(candidate.get("source_name") or "Public business listing"),
                )
                lead.source_urls = _append_unique(
                    getattr(lead, "source_urls", None),
                    candidate.get("source_url"),
                )
                report["counts"]["discovered"] += 1
                report["details"].append({
                    "company_name": lead.company_name,
                    "status": "verified",
                    "website": final_url,
                    "source": candidate.get("source_name"),
                    "confidence": identity.get("confidence"),
                })
                verified_candidate = True
                break

            if not verified_candidate:
                if found_review_candidate:
                    report["counts"]["candidate_needs_review"] += 1
                    report["details"].append({
                        "company_name": lead.company_name,
                        "status": "candidate_needs_review",
                    })
                else:
                    evidence = dict(getattr(lead, "website_evidence", None) or {})
                    evidence["official_domain_discovery"] = {
                        "status": "candidate_unavailable",
                        "checked_at": now.isoformat(),
                        "searched_location": location,
                        "candidate_count": len(matching),
                        "note": "A matching public listing contained a domain, but RINGO could not safely fetch or independently verify its live company identity.",
                    }
                    lead.website_evidence = evidence
                    report["counts"]["no_match"] += 1
                    report["details"].append({
                        "company_name": lead.company_name,
                        "status": "candidate_unavailable",
                    })

    return report
