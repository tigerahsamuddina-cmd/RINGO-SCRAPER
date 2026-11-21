from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Campaign, DiscoveryJob, Lead
from app.core.config import settings
from app.services.normalization import (
    dedupe_phones,
    make_dedupe_key,
    normalize_domain,
)
from app.services.scoring import score_lead, assess_industry_match
from app.services.enrichment import enrich_candidates, filter_business_emails
from app.services.providers import (
    GeoapifyProvider,
    FoursquareProvider,
    OpenStreetMapProvider,
)


def _merge_unique(old: list | None, new: list | None) -> list:
    result = list(old or [])
    seen = {str(value).strip().lower() for value in result if value}

    for value in new or []:
        if value and str(value).strip().lower() not in seen:
            result.append(value)
            seen.add(str(value).strip().lower())

    return result


def _candidate_dict(item) -> dict:
    return {
        "company_name": item.company_name,
        "website": item.website,
        "industry": item.industry,
        "address": item.address,
        "city": item.city,
        "region": item.region,
        "country": item.country,
        "phones": dedupe_phones(item.phones),
        "emails": filter_business_emails(item.emails),
        "decision_makers": [],
        "description": item.description,
        "source_names": [item.source_name],
        "source_urls": [item.source_url] if item.source_url else [],
        "industry_match": bool(item.industry_match),
        "location_match": bool(item.location_match),
    }


def run_discovery_job(
    job_id: int,
    session_factory,
    search_locations: list[str] | None = None,
) -> None:
    db: Session = session_factory()

    try:
        job = db.get(DiscoveryJob, job_id)

        if not job:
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

        # Normalize and deduplicate requested search locations.
        locations = []
        seen_locations = set()

        for raw_location in search_locations or [campaign.location]:
            location = raw_location.strip()
            if location and location.casefold() not in seen_locations:
                locations.append(location)
                seen_locations.add(location.casefold())

        if not locations:
            locations = [campaign.location]

        if len(locations) > 10:
            raise ValueError("A discovery run supports a maximum of 10 locations")

        # Initialize all configured discovery providers.
        providers = []

        if settings.geoapify_api_key:
            providers.append(GeoapifyProvider())

        if settings.foursquare_api_key:
            providers.append(FoursquareProvider())

        providers.append(OpenStreetMapProvider())

        collected: dict[str, dict] = {}
        logs: list[dict] = []
        providers_used: list[str] = []

        # Divide the requested lead budget across locations.
        per_location_limit = max(
            1,
            (job.requested_limit + len(locations) - 1) // len(locations),
        )

        # Every configured provider searches every requested location.
        for provider in providers:
            for location in locations:
                try:
                    items = provider.search(
                        campaign.industry,
                        location,
                        per_location_limit,
                    )

                    if provider.name not in providers_used:
                        providers_used.append(provider.name)

                    logs.append({
                        "provider": provider.name,
                        "location": location,
                        "status": "success",
                        "found": len(items),
                    })

                    for item in items:
                        candidate = _candidate_dict(item)

                        key = make_dedupe_key(
                            candidate["company_name"],
                            candidate["website"],
                            candidate["city"] or location,
                        )

                        if key not in collected:
                            if len(collected) >= job.requested_limit:
                                continue
                            collected[key] = candidate

                        else:
                            current = collected[key]

                            current["phones"] = dedupe_phones(
                                current["phones"] + candidate["phones"]
                            )
                            current["emails"] = _merge_unique(
                                current["emails"], candidate["emails"]
                            )
                            current["source_names"] = _merge_unique(
                                current["source_names"], candidate["source_names"]
                            )
                            current["source_urls"] = _merge_unique(
                                current["source_urls"], candidate["source_urls"]
                            )
                            current["industry_match"] = (
                                current["industry_match"] or candidate["industry_match"]
                            )
                            current["location_match"] = (
                                current["location_match"] or candidate["location_match"]
                            )

                            for field in (
                                "website", "address", "city",
                                "region", "country", "description",
                            ):
                                if not current.get(field) and candidate.get(field):
                                    current[field] = candidate[field]

                except Exception as exc:
                    logs.append({
                        "provider": provider.name,
                        "location": location,
                        "status": "error",
                        "message": str(exc)[:500],
                    })

        # Enrich public company websites before saving leads.
        enrichment_report = enrich_candidates(list(collected.values()))

        if enrichment_report["attempted"]:
            logs.append({
                "provider": "Company Website Enrichment",
                "status": "success" if enrichment_report["enriched"] else "no_data",
                **enrichment_report,
            })

        # Clean emails and reassess relevance using enriched public information.
        for candidate in collected.values():
            candidate["emails"] = filter_business_emails(
                candidate.get("emails")
            )
            candidate["industry_match"] = assess_industry_match(
                candidate,
                campaign.industry,
            )

        # Save discovered leads.
        inserted = 0
        updated = 0

        for key, candidate in list(collected.items())[:job.requested_limit]:

            score, status, notes = score_lead(
                candidate,
                campaign.industry,
                campaign.location,
            )

            existing = db.scalar(
                select(Lead).where(
                    Lead.campaign_id == campaign.id,
                    Lead.dedupe_key == key,
                )
            )

            if existing:
                existing.phones = dedupe_phones(
                    (existing.phones or []) + candidate["phones"]
                )

                existing.emails = filter_business_emails(
                    (existing.emails or []) + candidate["emails"]
                )
                existing.decision_makers = (
                    existing.decision_makers or []
                ) + [
                    person for person in candidate["decision_makers"]
                    if person not in (existing.decision_makers or [])
                ]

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

                existing.industry_match = candidate["industry_match"]

                existing.location_match = (
                    existing.location_match or candidate["location_match"]
                )

                refreshed = {
                    **candidate,
                    "phones": existing.phones,
                    "emails": existing.emails,
                    "industry_match": existing.industry_match,
                    "location_match": existing.location_match,
                }

                (
                    existing.score,
                    existing.status,
                    existing.validation_notes,
                ) = score_lead(
                    refreshed,
                    campaign.industry,
                    campaign.location,
                )

                existing.updated_at = datetime.now(timezone.utc)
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

        # Update discovery job statistics.
        job = db.get(DiscoveryJob, job_id)

        # A successful provider response is a completed run,
        # even when it returns zero matching businesses.
        # Failed fallback providers remain visible in provider_logs.
        any_provider_succeeded = any(
            log.get("status") == "success" for log in logs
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