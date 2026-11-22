from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db, SessionLocal
from app.models import Campaign, CampaignApifyActor, DiscoveryJob, Lead, WebsiteEnrichmentCache
from app.schemas.entities import (\n    ApifyActorSelectionCreate, ApifyActorSelectionRead, CampaignCreate, CampaignRead,\n    DiscoveryRequest, JobRead, LeadRead,\n)
from app.services.auth import get_current_user
from app.services.decision_makers import merge_decision_makers
from app.services.discovery import run_discovery_job
from app.services.getprospect import GetProspectProvider
from app.services.providers.hunter import HunterProvider, HunterProviderError, normalize_domain as hunter_normalize_domain
from app.services.scoring import score_lead


router = APIRouter(
    prefix="/campaigns",
    tags=["campaigns"],
    dependencies=[Depends(get_current_user)],
)


@router.get("", response_model=list[CampaignRead])
def list_campaigns(db: Session = Depends(get_db)):
    return list(db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all())


@router.post("", response_model=CampaignRead, status_code=201)
def create_campaign(payload: CampaignCreate, db: Session = Depends(get_db)):
    campaign = Campaign(**payload.model_dump())
    db.add(campaign)
    db.commit()
    db.refresh(campaign)
    return campaign


@router.get("/{campaign_id}", response_model=CampaignRead)
def get_campaign(campaign_id: int, db: Session = Depends(get_db)):
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    return campaign


@router.post("/{campaign_id}/runs", response_model=JobRead, status_code=202)
def start_discovery(campaign_id: int, payload: DiscoveryRequest, background: BackgroundTasks, db: Session = Depends(get_db)):
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    job = DiscoveryJob(campaign_id=campaign_id, requested_limit=payload.limit)
    db.add(job)
    db.commit()
    db.refresh(job)
    locations = payload.locations or None
    background.add_task(run_discovery_job, job.id, SessionLocal, locations)
    return job


@router.get("/{campaign_id}/apify-actors", response_model=list[ApifyActorSelectionRead])
def list_campaign_apify_actors(
    campaign_id: int,
    db: Session = Depends(get_db),
):
    """List the Actors shortlisted for this campaign. No Actor can be run from this endpoint."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    return list(db.scalars(
        select(CampaignApifyActor)
        .where(CampaignApifyActor.campaign_id == campaign_id)
        .order_by(CampaignApifyActor.created_at.desc())
    ).all())


@router.post(
    "/{campaign_id}/apify-actors",
    response_model=ApifyActorSelectionRead,
    status_code=201,
)
def shortlist_campaign_apify_actor(
    campaign_id: int,
    payload: ApifyActorSelectionCreate,
    db: Session = Depends(get_db),
):
    """Persist a reviewed Actor metadata snapshot in one campaign's shortlist."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    existing = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == payload.actor_id,
    ))
    values = payload.model_dump()
    if existing is not None:
        for key, value in values.items():
            setattr(existing, key, value)
        db.commit()
        db.refresh(existing)
        return existing

    current_count = db.scalar(
        select(func.count(CampaignApifyActor.id)).where(
            CampaignApifyActor.campaign_id == campaign_id
        )
    ) or 0
    if current_count >= 100:
        raise HTTPException(409, "A campaign can shortlist at most 100 Actors.")

    current_user = getattr(db, "info", {}).get("current_user")
    # The authenticated user is injected below by the route dependency, not stored in global state.
    record = CampaignApifyActor(
        campaign_id=campaign_id,
        selected_by_email=None,
        **values,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


@router.delete("/{campaign_id}/apify-actors/{actor_id}", status_code=204)
def remove_campaign_apify_actor(
    campaign_id: int,
    actor_id: str,
    db: Session = Depends(get_db),
):
    """Remove an Actor from a campaign shortlist. Does not affect other campaigns."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    record = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == actor_id,
    ))
    if record is None:
        raise HTTPException(404, "Actor is not shortlisted for this campaign.")
    db.delete(record)
    db.commit()
    return Response(status_code=204)


@router.post("/{campaign_id}/hunter-domain-search")
def enrich_campaign_hunter_emails(
    campaign_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Search existing campaign domains for public business email evidence.

    Each uncached domain triggers at most one Hunter request for up to ten
    addresses. Positive and empty responses are cached for the configured TTL.
    """
    if not settings.hunter_api_key:
        raise HTTPException(status_code=503, detail="Hunter API key is not configured on the RINGO backend.")
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    leads = list(db.scalars(
        select(Lead).where(Lead.campaign_id == campaign_id)
        .order_by(Lead.score.desc(), Lead.company_name.asc()).limit(limit)
    ).all())
    report = {
        "campaign_id": campaign_id, "companies_considered": len(leads),
        "domains_searched": 0, "cache_hits": 0, "domains_with_emails": 0,
        "emails_found": 0, "emails_added": 0, "estimated_credits": 0,
        "errors": 0, "skipped": 0, "provider": "Hunter.io",
    }
    ttl = max(0, int(settings.hunter_cache_ttl_days))
    provider = HunterProvider()
    now = datetime.now(timezone.utc)

    for lead in leads:
        domain = hunter_normalize_domain(lead.website or "")
        if not domain:
            report["skipped"] += 1
            continue
        cache_key = "hunter-domain-search:v1"
        cache = db.scalar(select(WebsiteEnrichmentCache).where(
            WebsiteEnrichmentCache.domain == domain,
            WebsiteEnrichmentCache.company_key == cache_key,
        )) if ttl > 0 else None
        cache_valid = False
        if cache is not None:
            expiry = cache.expires_at
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            cache_valid = expiry > now

        try:
            if cache_valid:
                report["cache_hits"] += 1
                discovered = list(cache.emails or [])
            else:
                result = provider.domain_search(domain, limit=10)
                discovered = result["emails"]
                report["domains_searched"] += 1
                if ttl > 0:
                    expires = now + timedelta(days=ttl)
                    if cache is None:
                        cache = WebsiteEnrichmentCache(
                            domain=domain, company_key=cache_key,
                            emails=discovered, phones=[], decision_makers=[],
                            description=None, fetched_at=now, expires_at=expires,
                        )
                        db.add(cache)
                    else:
                        cache.emails = discovered
                        cache.fetched_at = now
                        cache.expires_at = expires

            if discovered:
                report["domains_with_emails"] += 1
                if not cache_valid:
                    report["estimated_credits"] += 1
            report["emails_found"] += len(discovered)

            existing = {str(v).strip().lower() for v in (lead.emails or []) if v}
            added, notes = [], list(lead.validation_notes or [])
            urls = list(lead.source_urls or [])
            for item in discovered:
                email = str(item.get("email") or "").strip().lower()
                if email and email not in existing:
                    existing.add(email)
                    added.append(email)
                if email:
                    notes.append(
                        f"Hunter.io Domain Search: {email} "
                        f"(verification status: {item.get('verification_status') or 'unknown'}; "
                        f"confidence: {item.get('confidence', 0)}/100)."
                    )
                for source_url in item.get("source_urls") or []:
                    if source_url not in urls:
                        urls.append(source_url)

            if added:
                lead.emails = list(lead.emails or []) + added
                lead.source_names = list(dict.fromkeys(list(lead.source_names or []) + ["Hunter.io"]))
                lead.source_urls = urls
                lead.validation_notes = notes[-100:]
                targeting = campaign.targeting or {}
                score, status, score_notes = score_lead(
                    {
                        "company_name": lead.company_name, "website": lead.website,
                        "industry": lead.industry, "country": lead.country,
                        "phones": lead.phones or [], "emails": lead.emails or [],
                        "decision_makers": lead.decision_makers or [],
                        "location_match": lead.location_match,
                    },
                    campaign.industry, campaign.location,
                    decision_maker_titles=targeting.get("decision_maker_titles") or None,
                    decision_maker_departments=targeting.get("decision_maker_departments") or None,
                )
                lead.score, lead.status = score, status
                lead.validation_notes = (lead.validation_notes or [])[-90:] + score_notes[-10:]
                lead.updated_at = datetime.now(timezone.utc)
                report["emails_added"] += len(added)
            elif discovered:
                lead.validation_notes = (lead.validation_notes or [])[-100:] + notes[-len(discovered):]
                lead.source_urls = urls
        except HunterProviderError as exc:
            report["errors"] += 1
            if exc.status_code in {401, 403, 429}:
                break
        except Exception:
            report["errors"] += 1

    db.commit()
    return report


@router.post("/{campaign_id}/decision-makers")
def enrich_campaign_decision_makers(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Enrich existing campaign leads with decision-makers only."""

    if not settings.getprospect_api_key:
        raise HTTPException(
            status_code=503,
            detail="GetProspect API key is not configured",
        )

    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    leads = list(
        db.scalars(
            select(Lead)
            .where(Lead.campaign_id == campaign_id)
            .order_by(Lead.score.desc(), Lead.company_name.asc())
            .limit(limit)
        ).all()
    )

    targeting = campaign.targeting or {}
    titles = targeting.get("decision_maker_titles") or None
    departments = targeting.get("decision_maker_departments") or None

    try:
        max_contacts = int(
            targeting.get("max_decision_makers_per_company", 3)
        )
    except (TypeError, ValueError):
        max_contacts = 3

    max_contacts = max(1, min(max_contacts, 10))

    candidates = []
    candidate_leads = []

    for lead in leads:
        if not lead.website:
            continue

        candidates.append({
            "company_name": lead.company_name,
            "website": lead.website,
            "industry": lead.industry,
            "address": lead.address,
            "city": lead.city,
            "region": lead.region,
            "country": lead.country,
            "phones": list(lead.phones or []),
            "emails": list(lead.emails or []),

            # Keep existing contacts separate. GetProspect should return
            # only newly discovered decision-makers for this candidate.
            "decision_makers": [],

            "industry_match": lead.industry_match,
            "location_match": lead.location_match,
            "description": lead.description,
            "source_names": list(lead.source_names or []),
            "source_urls": list(lead.source_urls or []),
        })
        candidate_leads.append(lead)

    report = GetProspectProvider().enrich_candidates(
        candidates,
        job_titles=titles,
        departments=departments,
        max_people_per_company=max_contacts,
        db=db,
    )

    updated_leads = 0

    for lead, candidate in zip(candidate_leads, candidates):
        existing_people = lead.decision_makers or []
        discovered_people = candidate.get("decision_makers") or []

        # Apply the campaign limit to newly discovered contacts only.
        new_people = merge_decision_makers(
            [],
            discovered_people,
            limit=max_contacts,
        )

        # Preserve every existing contact. The merge limit is deliberately
        # large enough for all existing and newly discovered unique contacts.
        merged_people = merge_decision_makers(
            existing_people,
            new_people,
            limit=max(
                len(existing_people) + len(new_people),
                max_contacts,
            ),
        )

        if merged_people != existing_people:
            lead.decision_makers = merged_people

            score, status, notes = score_lead(
                {
                    "company_name": lead.company_name,
                    "website": lead.website,
                    "industry": lead.industry,
                    "country": lead.country,
                    "phones": lead.phones or [],
                    "emails": lead.emails or [],
                    "decision_makers": merged_people,
                    "location_match": lead.location_match,
                },
                campaign.industry,
                campaign.location,
                decision_maker_titles=titles,
                decision_maker_departments=departments,
            )

            lead.score = score
            lead.status = status
            lead.validation_notes = notes
            lead.updated_at = datetime.now(timezone.utc)
            updated_leads += 1

    db.commit()

    return {
        "campaign_id": campaign_id,
        "companies_considered": len(leads),
        "companies_with_websites": len(candidates),
        "decision_makers_found": report.get("people_found", 0),
        "updated_leads": updated_leads,
        "provider_report": report,
    }


@router.get("/{campaign_id}/jobs", response_model=list[JobRead])
def list_jobs(campaign_id: int, db: Session = Depends(get_db)):
    if not db.get(Campaign, campaign_id):
        raise HTTPException(404, "Campaign not found")
    return list(db.scalars(select(DiscoveryJob).where(DiscoveryJob.campaign_id == campaign_id).order_by(DiscoveryJob.created_at.desc()).limit(25)).all())


@router.get("/{campaign_id}/leads", response_model=list[LeadRead])
def list_leads(
    campaign_id: int,
    search: str | None = None,
    status: str | None = None,
    min_score: int = Query(default=0, ge=0, le=100),
    has_email: bool | None = None,
    has_phone: bool | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    if not db.get(Campaign, campaign_id):
        raise HTTPException(404, "Campaign not found")
    query = select(Lead).where(Lead.campaign_id == campaign_id, Lead.score >= min_score)
    if search:
        term = f"%{search.strip()}%"
        query = query.where(Lead.company_name.ilike(term))
    if status:
        query = query.where(Lead.status == status)
    if has_email is True:
        query = query.where(func.json_array_length(Lead.emails) > 0)
    if has_phone is True:
        query = query.where(func.json_array_length(Lead.phones) > 0)
    return list(db.scalars(query.order_by(Lead.score.desc(), Lead.company_name.asc()).limit(limit)).all())


@router.get("/{campaign_id}/export.csv")
def export_leads(campaign_id: int, db: Session = Depends(get_db)):
    if not db.get(Campaign, campaign_id):
        raise HTTPException(404, "Campaign not found")
    leads = db.scalars(select(Lead).where(Lead.campaign_id == campaign_id).order_by(Lead.score.desc())).all()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Company", "Website", "Industry", "Address", "City", "Region", "Country", "Phones", "Emails", "LinkedIn", "Decision Makers", "Score", "Status", "Sources"])
    for lead in leads:
        writer.writerow([
            lead.company_name, lead.website or "", lead.industry or "", lead.address or "", lead.city or "", lead.region or "", lead.country or "",
            " | ".join(lead.phones or []), " | ".join(lead.emails or []), lead.linkedin_url or "", " | ".join((p.get("name", "") + (f" ({p.get('title','')})" if p.get("title") else "")) for p in (lead.decision_makers or [])),
            lead.score, lead.status, " | ".join(lead.source_names or []),
        ])
    filename = f"ringo-campaign-{campaign_id}-leads.csv"
    return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})