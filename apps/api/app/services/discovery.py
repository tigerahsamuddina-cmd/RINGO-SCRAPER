from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Campaign, DiscoveryJob, Lead
from app.core.config import settings
from app.services.normalization import (
    dedupe_phones,
    make_dedupe_key,
    normalize_company,
    normalize_domain,
    phone_region_from_country,
)
from app.services.scoring import (
    score_lead,
    assess_industry_match,
    select_top_candidates,
)
from app.services.enrichment import enrich_candidates, filter_business_emails
from app.services.open_data_enrichment import enrich_public_company_data
from app.services.decision_makers import merge_decision_makers
from app.services.getprospect import GetProspectProvider
from app.services.ai import ai_available, ai_fields, analyze_campaign_leads
from app.services.providers import (
    GeoapifyProvider,
    FoursquareProvider,
    OpenStreetMapProvider,
    OvertureProvider,
)
from app.services.providers.osm import OpenStreetMapTransientError
from app.services.providers.foursquare import (
    FoursquareAuthenticationError,
    FoursquareTransientError,
)


def _merge_unique(old: list | None, new: list | None) -> list:
    result = list(old or [])
    seen = {str(value).strip().lower() for value in result if value}

    for value in new or []:
        if value and str(value).strip().lower() not in seen:
            result.append(value)
            seen.add(str(value).strip().lower())

    return result


def _candidate_dict(item, default_region=None) -> dict:
    country = item.country or phone_region_from_country(default_region)

    return {
        "company_name": item.company_name,
        "website": item.website,
        "industry": item.industry,
        "address": item.address,
        "city": item.city,
        "region": item.region,
        "country": country,
        "phones": dedupe_phones(
            item.phones,
            default_region=country,
        ),
        "emails": filter_business_emails(item.emails),
        "decision_makers": [],
        "public_data": {},
        "description": item.description,
        "source_names": [item.source_name],
        "source_urls": [item.source_url] if item.source_url else [],
        "industry_match": bool(item.industry_match),
        "location_match": bool(item.location_match),
    }




def _unique_target_values(values) -> list[str]:
    if not values:
        return []

    if isinstance(values, str):
        values = [values]

    result = []
    seen = set()

    for raw in values:
        value = str(raw).strip()
        key = value.casefold()

        if value and key not in seen:
            result.append(value)
            seen.add(key)

    return result


def _keyword_target_values(values) -> list[str]:
    """Expand comma- or semicolon-separated keyword alternatives."""
    expanded = []

    for value in _unique_target_values(values):
        expanded.extend(
            part.strip()
            for part in value.replace(";", ",").split(",")
            if part.strip()
        )

    return _unique_target_values(expanded)


def _build_campaign_search_locations(campaign) -> list[str]:
    targeting = campaign.targeting or {}

    country = str(targeting.get("country") or "").strip()
    states = _unique_target_values(targeting.get("states"))
    cities = _unique_target_values(targeting.get("cities"))
    zip_codes = _unique_target_values(targeting.get("zip_codes"))

    locations = []

    if cities:
        if len(states) > 1 and any("," not in city for city in cities):
            raise ValueError(
                "When selecting multiple states, enter each city with its "
                "state, for example 'Austin, Texas'."
            )

        for city in cities:
            value = city

            if len(states) == 1 and "," not in value:
                value = f"{value}, {states[0]}"

            if country and country.casefold() not in value.casefold():
                value = f"{value}, {country}"

            locations.append(value)

    elif states:
        for state in states:
            value = state

            if country and country.casefold() not in value.casefold():
                value = f"{value}, {country}"

            locations.append(value)

    for postal_code in zip_codes:
        value = postal_code

        if len(states) == 1:
            value = f"{value}, {states[0]}"

        if country and country.casefold() not in value.casefold():
            value = f"{value}, {country}"

        locations.append(value)

    if not locations:
        locations = [country or campaign.location]

    locations = _unique_target_values(locations)

    if len(locations) > 100:
        raise ValueError("A campaign supports a maximum of 100 search locations.")

    return locations


def _provider_industry_search_keys(provider, industries) -> set:
    supports = getattr(provider, "supports_industry", None)
    search_key = getattr(provider, "industry_search_key", None)
    return {
        search_key(industry) if callable(search_key)
        else industry.casefold().strip()
        for industry in industries
        if not callable(supports) or supports(industry)
    }


def _provider_search_identity(provider, industry: str, location: str) -> tuple:
    """Deduplicate category aliases per location, never across distinct locations."""
    search_key = getattr(provider, "industry_search_key", None)
    industry_key = (
        search_key(industry)
        if callable(search_key)
        else industry.casefold().strip()
    )
    return industry_key, location.casefold().strip()


def _campaign_search_industries(campaign) -> list[str]:
    targeting = campaign.targeting or {}

    primary_industry = _unique_target_values(
        [campaign.industry] if campaign.industry else []
    )
    selected = _unique_target_values(targeting.get("industries"))

    # "General" and "Other" are UI fallback labels, not searchable
    # business categories. Specific target industries define the actual search.
    if (
        primary_industry
        and primary_industry[0].casefold() not in {"general", "other"}
    ):
        selected = _unique_target_values(primary_industry + selected)

    selected.extend(
        value for value in _unique_target_values(
            targeting.get("sub_industries")
        )
        if value.casefold() not in {item.casefold() for item in selected}
    )

    if not selected:
        selected = primary_industry or [campaign.industry]

    if len(selected) > 25:
        raise ValueError("A campaign supports a maximum of 25 industry searches.")

    return selected


def _matches_campaign_keywords(candidate: dict, targeting: dict) -> bool:
    """Included phrases are search hints; explicit exclusions remain strict."""
    evidence = " ".join(
        str(candidate.get(field) or "")
        for field in ("company_name", "website", "industry", "description")
    ).casefold()
    excluded = _keyword_target_values(targeting.get("excluded_keywords"))
    return not any(word.casefold() in evidence for word in excluded)




def _persist_job_progress(db, job, logs, collected, providers_used):
    """Persist live discovery progress so the dashboard can report it."""
    job.provider_logs = [dict(entry) for entry in logs]
    job.discovered_count = len(collected)
    job.providers_used = list(providers_used)
    db.commit()


def _record_value(record, field):
    if isinstance(record, dict):
        return record.get(field)
    return getattr(record, field, None)


def _normalize_location_part(value):
    return "".join(
        character
        for character in str(value or "").casefold()
        if character.isalnum()
    )


def _location_identity(record):
    city = _record_value(record, "city")
    region = _record_value(record, "region")
    country = _record_value(record, "country")

    fallback = _record_value(record, "_search_location")

    if fallback:
        parts = [part.strip() for part in str(fallback).split(",")]

        if len(parts) >= 2:
            city = city or parts[0]
            region = region or parts[1]

            if len(parts) >= 3:
                country = country or parts[2]

    normalized_city = _normalize_location_part(city)

    if not normalized_city:
        return None

    return (
        normalized_city,
        _normalize_location_part(region),
        _normalize_location_part(country),
    )


def _candidate_match_rank(left, right):
    """Return 2 for an exact-domain match, 1 for a safe fallback match, 0 otherwise."""

    left_domain = (
        normalize_domain(_record_value(left, "website"))
        or _record_value(left, "domain")
    )
    right_domain = (
        normalize_domain(_record_value(right, "website"))
        or _record_value(right, "domain")
    )

    if left_domain and right_domain:
        return 2 if left_domain == right_domain else 0

    left_name = normalize_company(
        str(_record_value(left, "company_name") or "")
    )
    right_name = normalize_company(
        str(_record_value(right, "company_name") or "")
    )

    if not left_name or left_name != right_name:
        return 0

    left_location = _location_identity(left)
    right_location = _location_identity(right)

    if not left_location or not right_location:
        return 0

    if left_location[0] != right_location[0]:
        return 0

    for left_part, right_part in zip(
        left_location[1:],
        right_location[1:],
    ):
        if left_part and right_part and left_part != right_part:
            return 0

    return 1


def _find_matching_candidate_key(collected, candidate):
    """Only merge an unambiguous best match."""

    matches = []

    for key, current in collected.items():
        rank = _candidate_match_rank(current, candidate)

        if rank:
            matches.append((rank, key))

    if not matches:
        return None

    best_rank = max(rank for rank, _ in matches)
    best_matches = [
        key for rank, key in matches
        if rank == best_rank
    ]

    return best_matches[0] if len(best_matches) == 1 else None


def _merge_candidate_records(current, candidate):
    current["phones"] = dedupe_phones(
        current.get("phones", []) + candidate.get("phones", []),
        default_region=current.get("country") or candidate.get("country"),
    )

    current["emails"] = filter_business_emails(
        _merge_unique(
            current.get("emails"),
            candidate.get("emails"),
        )
    )

    current["source_names"] = _merge_unique(
        current.get("source_names"),
        candidate.get("source_names"),
    )

    current["source_urls"] = _merge_unique(
        current.get("source_urls"),
        candidate.get("source_urls"),
    )

    current_public_data = dict(current.get("public_data") or {})
    for provider, details in (candidate.get("public_data") or {}).items():
        merged_details = dict(current_public_data.get(provider) or {})
        merged_details.update({
            key: value for key, value in (details or {}).items()
            if value is not None and value != ""
        })
        current_public_data[provider] = merged_details
    current["public_data"] = current_public_data

    current["decision_makers"] = merge_decision_makers(
        current.get("decision_makers", []),
        candidate.get("decision_makers", []),
    )

    current["industry_match"] = (
        current.get("industry_match", False)
        or candidate.get("industry_match", False)
    )

    current["location_match"] = (
        current.get("location_match", False)
        or candidate.get("location_match", False)
    )

    for field in (
        "website",
        "industry",
        "address",
        "city",
        "region",
        "country",
        "description",
    ):
        if not current.get(field) and candidate.get(field):
            current[field] = candidate[field]

    if not current.get("_search_location"):
        current["_search_location"] = candidate.get("_search_location")

    return current


def _find_existing_lead(db, campaign_id, key, candidate):
    """Find an existing campaign lead without guessing between ambiguous companies."""

    exact = db.scalar(
        select(Lead).where(
            Lead.campaign_id == campaign_id,
            Lead.dedupe_key == key,
        )
    )

    if exact is not None:
        return exact

    existing_leads = db.scalars(
        select(Lead).where(Lead.campaign_id == campaign_id)
    ).all()

    matches = []

    for lead in existing_leads:
        rank = _candidate_match_rank(lead, candidate)

        if rank:
            matches.append((rank, lead))

    if not matches:
        return None

    best_rank = max(rank for rank, _ in matches)
    best_matches = [
        lead for rank, lead in matches
        if rank == best_rank
    ]

    return best_matches[0] if len(best_matches) == 1 else None


def _persist_new_discovery_leads(
    db, campaign, collected, saved_keys
):
    """Save newly discovered companies before external enrichment."""
    added = False

    for key, candidate in collected.items():
        candidate["industry_match"] = assess_industry_match(
            candidate,
            campaign.industry,
            (campaign.targeting or {}).get("industries") or None,
        )

        if key in saved_keys:
            continue

        existing = _find_existing_lead(
            db,
            campaign.id,
            key,
            candidate,
        )

        if existing:
            continue

        score, status, notes = score_lead(
            candidate,
            campaign.industry,
            campaign.location,
            target_industries=(campaign.targeting or {}).get("industries") or None,
            company_sizes=(campaign.targeting or {}).get("company_sizes") or None,
        )

        db.add(
            Lead(
                campaign_id=campaign.id,
                dedupe_key=key,
                company_name=candidate["company_name"],
                website=candidate["website"],
                domain=normalize_domain(candidate["website"]),
                industry=candidate["industry"],
                address=candidate["address"],
                city=candidate["city"],
                region=candidate["region"],
                country=candidate["country"],
                phones=candidate["phones"],
                emails=candidate["emails"],
                linkedin_url=None,
                decision_makers=candidate["decision_makers"],
                employee_count=candidate.get("employee_count"),
                employee_range=candidate.get("employee_range"),
                annual_revenue=candidate.get("annual_revenue"),
                founded_year=candidate.get("founded_year"),
                company_type=candidate.get("company_type"),
                headquarters=candidate.get("headquarters"),
                firmographic_source=candidate.get("firmographic_source"),
                firmographic_confidence=candidate.get("firmographic_confidence"),
                public_data=candidate.get("public_data") or {},
                industry_match=candidate["industry_match"],
                location_match=candidate["location_match"],
                description=candidate["description"],
                source_names=candidate["source_names"],
                source_urls=candidate["source_urls"],
                score=score,
                status=status,
                validation_notes=notes,
            )
        )

        saved_keys.add(key)
        added = True

    if added:
        db.commit()

    return saved_keys


def _finalize_discovery_cancellation(db: Session, job_id: int) -> bool:
    """Refresh cancellation state and finalize without discarding saved leads."""
    job = db.scalar(
        select(DiscoveryJob)
        .where(DiscoveryJob.id == job_id)
        .execution_options(populate_existing=True)
    )
    if job is None:
        return True
    if job.status not in {"cancelling", "cancelled"}:
        return False
    job.status = "cancelled"
    job.finished_at = datetime.now(timezone.utc)
    db.commit()
    return True


def run_discovery_job(
    job_id: int,
    session_factory,
    search_locations: list[str] | None = None,
    selected_providers: list[str] | None = None,
) -> None:
    db: Session = session_factory()

    try:
        job = db.scalar(
            select(DiscoveryJob)
            .where(DiscoveryJob.id == job_id)
            .with_for_update()
        )

        if not job:
            return

        if job.status in {"cancelling", "cancelled"}:
            job.status = "cancelled"
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
            return

        campaign = db.get(Campaign, job.campaign_id)

        if not campaign:
            job.status = "failed"
            job.error_message = "Campaign no longer exists"
            job.finished_at = datetime.now(timezone.utc)
            db.commit()
            return

        job.status = "running"
        job.started_at = datetime.now(timezone.utc)
        db.commit()

        targeting = campaign.targeting or {}

        locations = (
            _unique_target_values(search_locations)
            if search_locations
            else _build_campaign_search_locations(campaign)
        )

        if not locations:
            locations = [campaign.location]

        if len(locations) > 100:
            raise ValueError("A discovery run supports a maximum of 100 locations.")

        industries = _campaign_search_industries(campaign)

        # Limit provider requests to keep large campaigns predictable.
        search_combinations = len(locations) * len(industries)

        if search_combinations > 100:
            raise ValueError(
                "This campaign creates more than 100 location/industry "
                "combinations. Reduce the number of locations or industries."
            )

        provider_catalog = {
            "Geoapify": (GeoapifyProvider, bool(settings.geoapify_api_key)),
            "Foursquare Places": (FoursquareProvider, bool(settings.foursquare_api_key)),
            "OpenStreetMap / Overpass": (OpenStreetMapProvider, True),
            "Overture Maps": (OvertureProvider, True),
        }
        requested_providers = _unique_target_values(selected_providers or [])
        if not requested_providers:
            raise ValueError("Select at least one discovery provider before running.")
        unavailable = [
            name for name in requested_providers
            if name not in provider_catalog or not provider_catalog[name][1]
        ]
        if unavailable:
            raise ValueError(
                "These selected providers are unavailable or not configured: "
                + ", ".join(unavailable)
            )
        providers = [provider_catalog[name][0]() for name in requested_providers]

        collected: dict[str, dict] = {}
        logs: list[dict] = []
        providers_used: list[str] = []

        # Give each category/location search a useful minimum allocation.
        # Public Overpass remains capped because it is shared infrastructure.
        osm_search_budget = 6
        provider_limits = {}
        for provider_instance in providers:
            supported_keys = _provider_industry_search_keys(
                provider_instance,
                industries,
            )
            eligible_combinations = len(supported_keys) * len(locations)
            if provider_instance.name.casefold().startswith("openstreetmap"):
                eligible_combinations = min(
                    eligible_combinations,
                    osm_search_budget,
                )
            provider_limits[provider_instance.name] = (
                max(
                    min(10, job.requested_limit),
                    (job.requested_limit + eligible_combinations - 1)
                    // eligible_combinations,
                )
                if eligible_combinations
                else 1
            )

        filter_counts = {
            "missing_website": 0,
            "keyword_mismatch": 0,
            "excluded_keyword": 0,
        }

        require_website = bool(targeting.get("require_website"))

        included_keywords = _keyword_target_values(
            targeting.get("keywords")
        )
        excluded_keywords = _keyword_target_values(
            targeting.get("excluded_keywords")
        )

        saved_during_discovery: set[str] = set()
        # Public Overpass is shared community infrastructure. A broad campaign
        # can expand into many combinations, so cap each run at six paced
        # requests even when the provider is selected alone.
        for provider in providers:
            is_osm_provider = provider.name.casefold().startswith("openstreetmap")
            industry_search_key = getattr(
                provider, "industry_search_key", None
            )
            searched_industry_keys = set()
            provider_search_count = 0
            stop_provider = False

            for industry in industries:
                if stop_provider:
                    break

                for location in locations:
                    if _finalize_discovery_cancellation(db, job_id):
                        return
                    if (
                        is_osm_provider
                        and provider_search_count >= osm_search_budget
                    ):
                        skipped_combinations = max(
                            0,
                            search_combinations - provider_search_count,
                        )
                        logs.append({
                            "provider": provider.name,
                            "status": "skipped",
                            "found": 0,
                            "message": (
                                f"Stopped after {osm_search_budget} searches against "
                                "the shared public Overpass service. "
                                f"{skipped_combinations} additional campaign search "
                                "combinations were not sent. Narrow this campaign to "
                                "a few cities/industries or select another configured "
                                "discovery provider for broader coverage."
                            ),
                        })
                        _persist_job_progress(
                            db, job, logs, collected, providers_used
                        )
                        stop_provider = True
                        break
                    supports_industry = getattr(
                        provider, "supports_industry", None
                    )

                    if (
                        callable(supports_industry)
                        and not supports_industry(industry)
                    ):
                        logs.append({
                            "provider": provider.name,
                            "industry": industry,
                            "location": location,
                            "status": "skipped",
                            "found": 0,
                            "message": (
                                f"No {provider.name} category mapping exists "
                                f"for '{industry}'."
                            ),
                        })
                        _persist_job_progress(
                            db, job, logs, collected, providers_used
                        )
                        continue

                    if callable(industry_search_key):
                        search_identity = _provider_search_identity(
                            provider,
                            industry,
                            location,
                        )
                        if search_identity in searched_industry_keys:
                            logs.append({
                                "provider": provider.name,
                                "industry": industry,
                                "location": location,
                                "status": "skipped",
                                "found": 0,
                                "message": (
                                    "Skipped duplicate provider category mapping "
                                    "for this location; an equivalent industry "
                                    "was already searched."
                                ),
                            })
                            _persist_job_progress(
                                db, job, logs, collected, providers_used
                            )
                            continue
                        searched_industry_keys.add(search_identity)

                    progress_entry = {
                        "provider": provider.name,
                        "industry": industry,
                        "location": location,
                        "status": "running",
                        "found": 0,
                    }
                    logs.append(progress_entry)
                    _persist_job_progress(
                        db, job, logs, collected, providers_used
                    )

                    provider_search_count += 1

                    try:
                        items = provider.search(
                            industry,
                            location,
                            provider_limits[provider.name],
                        )

                        if provider.name not in providers_used:
                            providers_used.append(provider.name)

                        progress_entry["found"] = len(items)
                        accepted_for_search = 0

                        for item in items:
                            candidate = _candidate_dict(
                                item,
                                default_region=location,
                            )
                            candidate["_search_location"] = location
                            # Preserve the category that produced this result.
                            # Place providers often return a broad/empty industry
                            # label even when the search itself was category-specific.
                            candidate["_search_industry"] = industry
                            if not candidate.get("industry"):
                                candidate["industry"] = industry

                            if require_website and not normalize_domain(
                                candidate.get("website")
                            ):
                                filter_counts["missing_website"] += 1
                                continue

                            evidence = " ".join(
                                str(candidate.get(field) or "")
                                for field in (
                                    "company_name",
                                    "website",
                                    "industry",
                                    "description",
                                    "_search_industry",
                                )
                            ).casefold()

                            if included_keywords and not any(
                                word.casefold() in evidence
                                for word in included_keywords
                            ):
                                # Category-confirmed results remain valid even if
                                # the provider omits a literal phrase from its snippet.
                                filter_counts["keyword_mismatch"] += 1

                            if any(
                                word.casefold() in evidence
                                for word in excluded_keywords
                            ):
                                filter_counts["excluded_keyword"] += 1
                                continue

                            accepted_for_search += 1
                            key = make_dedupe_key(
                                candidate["company_name"],
                                candidate["website"],
                                candidate["city"] or location,
                            )

                            matching_key = _find_matching_candidate_key(
                                collected,
                                candidate,
                            )

                            if matching_key is None:
                                if key in collected:
                                    raise RuntimeError(
                                        "Ambiguous discovery deduplication key collision."
                                    )

                                collected[key] = candidate

                            else:
                                current = collected[matching_key]

                                _merge_candidate_records(
                                    current,
                                    candidate,
                                )

                                # Promote a name/location key to a domain key
                                # when a later provider supplies the website.
                                merged_key = make_dedupe_key(
                                    current["company_name"],
                                    current["website"],
                                    current["city"] or current.get("_search_location"),
                                )

                                if merged_key != matching_key:
                                    if merged_key in collected:
                                        raise RuntimeError(
                                            "Unexpected canonical deduplication key collision."
                                        )

                                    collected[merged_key] = current
                                    del collected[matching_key]

                        progress_entry.update({
                            "status": "success" if items else "no_data",
                            "accepted": accepted_for_search,
                        })
                        provider_warning = getattr(provider, "last_warning", None)
                        if provider_warning:
                            progress_entry["message"] = str(provider_warning)[:500]
                        elif not items:
                            progress_entry["message"] = f"No listings returned for {industry} in {location}."
                        _persist_job_progress(
                            db, job, logs, collected, providers_used
                        )
                        if _finalize_discovery_cancellation(db, job_id):
                            return

                    except Exception as exc:
                        progress_entry.update({
                            "status": "error",
                            "message": str(exc)[:500],
                        })
                        _persist_job_progress(
                            db, job, logs, collected, providers_used
                        )

                        if is_osm_provider and isinstance(
                            exc, OpenStreetMapTransientError
                        ):
                            remaining = max(0, search_combinations - provider_search_count)
                            logs.append({
                                "provider": provider.name,
                                "status": "skipped",
                                "found": 0,
                                "message": (
                                    "Stopped the remaining OpenStreetMap searches after an "
                                    "upstream timeout or rate limit. "
                                    f"{remaining} additional combinations were not sent."
                                ),
                            })
                            _persist_job_progress(db, job, logs, collected, providers_used)
                            stop_provider = True
                            break

                        if isinstance(exc, (FoursquareAuthenticationError, FoursquareTransientError)):
                            remaining = max(0, search_combinations - provider_search_count)
                            reason = (
                                "an invalid or expired API credential"
                                if isinstance(exc, FoursquareAuthenticationError)
                                else "repeated upstream connection failures"
                            )
                            logs.append({
                                "provider": provider.name,
                                "status": "skipped",
                                "found": 0,
                                "message": (
                                    f"Stopped the remaining Foursquare searches after {reason}. "
                                    f"{remaining} additional combinations were not sent. "
                                    + (
                                        "Replace FOURSQUARE_API_KEY in Railway with a valid "
                                        "Foursquare Places Service API Key."
                                        if isinstance(exc, FoursquareAuthenticationError)
                                        else "Foursquare will be tried again on the next discovery run."
                                    )
                                ),
                            })
                            _persist_job_progress(db, job, logs, collected, providers_used)
                            stop_provider = True
                            break

                if stop_provider:
                    break

            if _finalize_discovery_cancellation(db, job_id):
                return

            # Commit this provider's discoveries before starting the next
            # provider. The final selection is reconciled after all providers.
            incremental_candidates = select_top_candidates(
                collected,
                campaign.industry,
                campaign.location,
                job.requested_limit,
            )

            if incremental_candidates:
                saved_during_discovery = _persist_new_discovery_leads(
                    db,
                    campaign,
                    incremental_candidates,
                    saved_during_discovery,
                )

        if _finalize_discovery_cancellation(db, job_id):
            return

        if any(filter_counts.values()):
            logs.append({
                "provider": "Campaign Target Filters",
                "status": "success",
                **filter_counts,
                "message": (
                    "Included-keyword phrase misses were retained for provider-category "
                    "matches; excluded keywords and require-website remain strict."
                ),
            })

        # Rank the complete provider result pool before using enrichment.
        # This allows stronger results from later providers to compete.
        selected_candidates = select_top_candidates(
            collected,
            campaign.industry,
            campaign.location,
            job.requested_limit,
        )

        # Reconcile incrementally saved leads against the final campaign
        # selection. Later providers may produce stronger candidates.
        incrementally_saved = (
            db.query(Lead)
            .filter(
                Lead.campaign_id == campaign.id,
                Lead.dedupe_key.in_(saved_during_discovery),
            )
            .all()
        )

        incrementally_saved_ids = {
            lead.id for lead in incrementally_saved
        }

        retained_saved_ids = set()
        retained_saved_keys = set()

        for key, candidate in selected_candidates.items():
            existing = _find_existing_lead(
                db,
                campaign.id,
                key,
                candidate,
            )

            if existing and existing.id in incrementally_saved_ids:
                retained_saved_ids.add(existing.id)
                retained_saved_keys.add(key)

        # Remove only temporary rows inserted by this discovery run that
        # did not make the final campaign selection.
        for lead in incrementally_saved:
            if lead.id not in retained_saved_ids:
                db.delete(lead)

        saved_during_discovery = retained_saved_keys
        db.commit()

        # Find decision-makers using GetProspect free People Search.
        if settings.getprospect_api_key and any(
            candidate.get("website") for candidate in collected.values()
        ):
            try:
                requested_titles = _unique_target_values(
                    targeting.get("decision_maker_titles")
                )

                requested_departments = _unique_target_values(
                    targeting.get("decision_maker_departments")
                )

                max_contacts = targeting.get(
                    "max_decision_makers_per_company",
                    3,
                )

                getprospect_report = GetProspectProvider().enrich_candidates(
                    list(selected_candidates.values()),
                    job_titles=requested_titles or None,
                    departments=requested_departments,
                    max_people_per_company=max_contacts,
                    db=db,
                )

                getprospect_status = (
                    "success"
                    if getprospect_report["errors"] == 0
                    else "partial"
                )

                logs.append({
                    "provider": "GetProspect",
                    "status": getprospect_status,
                    **getprospect_report,
                })


            except Exception as exc:
                logs.append({
                    "provider": "GetProspect",
                    "status": "error",
                    "message": str(exc)[:500],
                })

        # Enrich public company websites before saving leads.
        enrichment_report = enrich_candidates(list(selected_candidates.values()), db=db)

        if enrichment_report["attempted"]:
            logs.append({
                "provider": "Company Website Enrichment",
                "status": "success" if enrichment_report["enriched"] else "no_data",
                **enrichment_report,
            })

        # Query free public data sources after website enrichment. Results
        # are cached and only merged on unambiguous company matches.
        open_data_report = enrich_public_company_data(
            list(selected_candidates.values()),
            db=db,
        )
        if open_data_report["companies_checked"]:
            logs.append({
                "provider": "Free Public Company Data",
                "status": (
                    "success"
                    if open_data_report["companies_with_public_data"]
                    else "no_data"
                ),
                **open_data_report,
            })

        # Clean emails and reassess relevance using enriched public information.
        for candidate in collected.values():
            candidate["emails"] = filter_business_emails(
                candidate.get("emails")
            )
            candidate["industry_match"] = assess_industry_match(
                candidate,
                campaign.industry,
                targeting.get("industries") or None,
            )

        # Save discovered leads.
        inserted = len(saved_during_discovery)
        updated = 0

        for key, candidate in selected_candidates.items():

            score, status, notes = score_lead(
                candidate,
                campaign.industry,
                campaign.location,
                decision_maker_titles=(
                    _unique_target_values(
                        targeting.get("decision_maker_titles")
                    ) or None
                ),
                decision_maker_departments=(
                    _unique_target_values(
                        targeting.get("decision_maker_departments")
                    ) or None
                ),
                target_industries=targeting.get("industries") or None,
                company_sizes=(campaign.targeting or {}).get("company_sizes") or None,
            )

            existing = _find_existing_lead(
                db,
                campaign.id,
                key,
                candidate,
            )

            if existing:
                existing.phones = dedupe_phones(
                    (existing.phones or []) + candidate["phones"],
                    default_region=candidate.get("country") or existing.country,
                )

                existing.emails = filter_business_emails(
                    (existing.emails or []) + candidate["emails"]
                )
                existing.decision_makers = merge_decision_makers(
                    existing.decision_makers or [],
                    candidate["decision_makers"],
                )

                for field in (
                    "employee_count", "employee_range", "annual_revenue",
                    "founded_year", "company_type", "headquarters",
                    "firmographic_source", "firmographic_confidence",
                ):
                    if candidate.get(field) is not None:
                        setattr(existing, field, candidate[field])

                existing.public_data = dict(existing.public_data or {})
                for provider, details in (candidate.get("public_data") or {}).items():
                    merged_details = dict(existing.public_data.get(provider) or {})
                    merged_details.update({
                        field: value for field, value in (details or {}).items()
                        if value is not None and value != ""
                    })
                    existing.public_data[provider] = merged_details

                existing.source_names = _merge_unique(
                    existing.source_names,
                    candidate["source_names"],
                )

                existing.source_urls = _merge_unique(
                    existing.source_urls,
                    candidate["source_urls"],
                )

                for field in (
                    "website",
                    "industry",
                    "address",
                    "city",
                    "region",
                    "country",
                    "description",
                ):
                    if not getattr(existing, field) and candidate.get(field):
                        setattr(existing, field, candidate[field])

                existing.domain = normalize_domain(existing.website)
                existing.industry_match = candidate["industry_match"]

                existing.location_match = (
                    existing.location_match or candidate["location_match"]
                )

                refreshed = {
                    **candidate,
                    "phones": existing.phones,
                    "emails": existing.emails,
                    "employee_count": existing.employee_count,
                    "employee_range": existing.employee_range,
                    "industry_match": existing.industry_match,
                    "location_match": existing.location_match,
                    **ai_fields(existing),
                }
                # Keep a confident AI verdict from an earlier analysis.
                existing.industry_match = assess_industry_match(
                    refreshed,
                    campaign.industry,
                    targeting.get("industries") or None,
                )
                refreshed["industry_match"] = existing.industry_match

                (
                    existing.score,
                    existing.status,
                    existing.validation_notes,
                ) = score_lead(
                    refreshed,
                    campaign.industry,
                    campaign.location,
                    decision_maker_titles=(
                        _unique_target_values(
                            targeting.get("decision_maker_titles")
                        ) or None
                    ),
                    decision_maker_departments=(
                        _unique_target_values(
                            targeting.get("decision_maker_departments")
                        ) or None
                    ),
                    target_industries=targeting.get("industries") or None,
                    company_sizes=(campaign.targeting or {}).get("company_sizes") or None,
                )

                existing.updated_at = datetime.now(timezone.utc)
                if key not in saved_during_discovery:
                    updated += 1

            else:
                db.add(
                    Lead(
                        campaign_id=campaign.id,
                        dedupe_key=key,
                        company_name=candidate["company_name"],
                        website=candidate["website"],
                        domain=normalize_domain(candidate["website"]),
                        industry=candidate["industry"],
                        address=candidate["address"],
                        city=candidate["city"],
                        region=candidate["region"],
                        country=candidate["country"],
                        phones=candidate["phones"],
                        emails=candidate["emails"],
                        linkedin_url=None,
                        decision_makers=candidate["decision_makers"],
                        employee_count=candidate.get("employee_count"),
                        employee_range=candidate.get("employee_range"),
                        annual_revenue=candidate.get("annual_revenue"),
                        founded_year=candidate.get("founded_year"),
                        company_type=candidate.get("company_type"),
                        headquarters=candidate.get("headquarters"),
                        firmographic_source=candidate.get("firmographic_source"),
                        firmographic_confidence=candidate.get("firmographic_confidence"),
                        public_data=candidate.get("public_data") or {},
                        industry_match=candidate["industry_match"],
                        location_match=candidate["location_match"],
                        description=candidate["description"],
                        source_names=candidate["source_names"],
                        source_urls=candidate["source_urls"],
                        score=score,
                        status=status,
                        validation_notes=notes,
                    )
                )

                inserted += 1

        db.commit()

        # Optional free-tier AI analysis. Never fails the discovery job.
        if (
            settings.ai_auto_analyze
            and ai_available()
            and not _finalize_discovery_cancellation(db, job_id)
        ):
            try:
                ai_report = analyze_campaign_leads(db, campaign)
                logs.append({
                    "provider": "AI Lead Analysis",
                    "status": (
                        "success" if ai_report["analyzed"]
                        else "no_data" if not ai_report["errors"]
                        else "error"
                    ),
                    "attempted": ai_report["considered"],
                    "enriched": ai_report["analyzed"],
                    "skipped": ai_report["skipped_unchanged"],
                    "errors": ai_report["failed"],
                    "message": "; ".join(
                        ai_report["models_used"] + ai_report["errors"][:2]
                    )[:500],
                })
            except Exception as exc:  # pragma: no cover - defensive
                db.rollback()
                logs.append({
                    "provider": "AI Lead Analysis",
                    "status": "error",
                    "message": str(exc)[:500],
                })

        # Update discovery job statistics.
        if _finalize_discovery_cancellation(db, job_id):
            return
        job = db.get(DiscoveryJob, job_id)

        # A successful provider response is a completed run,
        # even when it returns zero matching businesses.
        # Failed fallback providers remain visible in provider_logs.
        any_provider_succeeded = any(
            log.get("status") in {"success", "no_data"}
            for log in logs
        )
        job.status = "completed" if any_provider_succeeded else "failed"

        job.discovered_count = len(collected)
        job.inserted_count = inserted
        job.updated_count = updated
        job.providers_used = providers_used
        job.provider_logs = logs

        if job.status == "failed":
            job.error_message = (
                "All discovery providers failed. "
                "Review provider logs and configuration."
            )

        job.finished_at = datetime.now(timezone.utc)

        db.commit()

    except Exception as exc:
        db.rollback()

        job = db.get(DiscoveryJob, job_id)

        if job:
            job.status = "failed"
            job.error_message = str(exc)[:1000]
            job.finished_at = datetime.now(timezone.utc)
            db.commit()

    finally:
        db.close()
