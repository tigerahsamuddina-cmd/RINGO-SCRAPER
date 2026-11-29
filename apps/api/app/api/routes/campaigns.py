from __future__ import annotations

import csv
import io
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlparse
from time import perf_counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy import String, case, cast, delete as sa_delete, func, or_, select, update
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db, SessionLocal
from app.models import Campaign, CrmLink, CampaignApifyActor, CampaignApifyExecutionPolicy, CampaignApifyRunRequest, CampaignApifySpendLedger, DiscoveryJob, Lead, User, WebsiteEnrichmentCache, EmailFinderLookup
from app.schemas.entities import (
    ApifyActorInputConfigRead, ApifyActorInputConfigUpdate, ApifyActorInputSchemaRead,
    ApifyActorSelectionCreate, ApifyActorSelectionRead, ApifyExecutionPolicyRead,
    ApifyExecutionPolicyUpdate, ApifyRunApproval, ApifyRunRejection,
    ApifyRunRequestCreate, ApifyRunRequestRead, ApifySpendLedgerRead,
    CampaignCreate, CampaignRead,
    DiscoveryRequest, JobRead, LeadBulkDeleteRequest, LeadOutreachUpdate, LeadRead,
    OUTREACH_STAGES,
)
from app.services.auth import get_current_user, require_owner
from app.services.apify_accounting import ApifyAccountingError, settle_apify_run
from app.services.decision_makers import (
    merge_decision_makers,
    normalize_person_name,
    normalize_person_title,
    normalize_linkedin_profile,
)
from app.services.discovery import run_discovery_job
from app.services.getprospect import GetProspectProvider
from app.services.people_data_labs import (
    PeopleDataLabsProvider,
    MAX_COMPANIES_PER_ACTION,
    MAX_PROFILES_PER_COMPANY,
)
from app.services.providers.apify import ApifyProvider, ApifyProviderError, apify_http_status
from app.services.providers.hunter import HunterProvider, HunterProviderError, normalize_domain as hunter_normalize_domain
from app.services.email_finder import (
    EmailFinderOptOut,
    PROVIDER_LABELS,
    configured_email_provider_names,
    configured_provider_slugs,
    find_person_work_email,
)
from app.services.scoring import score_lead
from app.services.ai import ai_available, ai_fields, analyze_campaign_leads
from app.services.lead_quality import review_lead_quality
from app.services.enrichment import is_valid_business_email, enrich_candidates
from app.services import enrichment as website_enrichment
import httpx
from app.services.open_data_enrichment import enrich_public_company_data
from app.services.website_intelligence import analyze_website_external_signals
from app.services.official_domain_discovery import discover_official_domains


router = APIRouter(
    prefix="/campaigns",
    tags=["campaigns"],
    dependencies=[Depends(get_current_user)],
)


@router.get("", response_model=list[CampaignRead])
def list_campaigns(db: Session = Depends(get_db)):
    campaigns = list(db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all())
    counts = dict(db.execute(
        select(Lead.campaign_id, func.count(Lead.id)).group_by(Lead.campaign_id)
    ).all())
    result = []
    for campaign in campaigns:
        payload = CampaignRead.model_validate(campaign)
        payload.lead_count = int(counts.get(campaign.id, 0))
        result.append(payload)
    return result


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


@router.put("/{campaign_id}", response_model=CampaignRead)
def update_campaign(
    campaign_id: int,
    payload: CampaignCreate,
    db: Session = Depends(get_db),
):
    """Update a campaign's profile and targeting without changing its leads or history."""
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    values = payload.model_dump()
    campaign.name = values["name"]
    campaign.industry = values["industry"]
    campaign.location = values["location"]
    campaign.description = values["description"]
    campaign.targeting = values["targeting"]
    campaign.updated_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(campaign)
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
    background.add_task(run_discovery_job, job.id, SessionLocal, locations, payload.providers)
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
    current_user: User = Depends(get_current_user),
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
        existing.selected_by_email = current_user.email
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

    record = CampaignApifyActor(
        campaign_id=campaign_id,
        selected_by_email=current_user.email,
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
    current_user: User = Depends(get_current_user),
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

    active_requests = list(db.scalars(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.actor_id == actor_id,
        CampaignApifyRunRequest.status.in_(["APPROVED_STAGED", "STARTING", "RUNNING"]),
    ).with_for_update()).all())
    if any(item.status in {"STARTING", "RUNNING"} for item in active_requests):
        raise HTTPException(
            409,
            "This Actor has a starting or running request and cannot be removed until its provider outcome and charges are reconciled.",
        )

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ).with_for_update())
    if policy is not None:
        policy.allowed_actor_ids = [
            value for value in (policy.allowed_actor_ids or []) if value != actor_id
        ]

    pending_requests = list(db.scalars(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.actor_id == actor_id,
        CampaignApifyRunRequest.status == "PENDING_APPROVAL",
    )).all())
    for item in pending_requests + active_requests:
        if item.status in {"APPROVED_STAGED", "STARTING"} and policy is not None:
            reservation = float(item.reserved_cost_usd or 0)
            policy.reserved_spend_usd = max(0.0, policy.reserved_spend_usd - reservation)
            policy.reserved_run_count = max(0, policy.reserved_run_count - 1)
            db.add(CampaignApifySpendLedger(
                campaign_id=campaign_id,
                run_request_id=item.id,
                actor_id=item.actor_id,
                entry_type="RELEASE",
                amount_usd=reservation,
                idempotency_key=f"run:{item.id}:release:actor-removed",
                note="Reservation released because the Actor was removed from this campaign.",
                created_by_email=current_user.email,
            ))
            item.reserved_cost_usd = 0
        item.status = "CANCELLED"
        item.reviewed_by_email = current_user.email
        item.approval_note = "Cancelled because the Actor was removed from this campaign."

    db.delete(record)
    db.commit()
    return Response(status_code=204)



@router.get(
    "/{campaign_id}/apify-execution-policy",
    response_model=ApifyExecutionPolicyRead,
)
def get_campaign_apify_execution_policy(
    campaign_id: int,
    db: Session = Depends(get_db),
):
    """Return staged Actor guardrails. Missing policies use safe defaults without writing."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ))
    if policy is not None:
        return policy
    return ApifyExecutionPolicyRead(campaign_id=campaign_id)


@router.put(
    "/{campaign_id}/apify-execution-policy",
    response_model=ApifyExecutionPolicyRead,
)
def update_campaign_apify_execution_policy(
    campaign_id: int,
    payload: ApifyExecutionPolicyUpdate,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Save owner-controlled spend/resource limits. This endpoint cannot enable or run Actors."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")

    shortlisted_ids = set(db.scalars(
        select(CampaignApifyActor.actor_id).where(
            CampaignApifyActor.campaign_id == campaign_id
        )
    ).all())
    requested_ids = set(payload.allowed_actor_ids)
    unknown_ids = sorted(requested_ids - shortlisted_ids)
    if unknown_ids:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Only Actors already shortlisted for this campaign can be allowlisted.",
                "unknown_actor_ids": unknown_ids[:20],
            },
        )

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ).with_for_update())
    # Saving limits locks execution, and a lock aborts tracked runs. Never let a routine
    # save silently kill a run that is already starting or running on Apify.
    in_flight = int(db.scalar(select(func.count(CampaignApifyRunRequest.id)).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.status.in_(["STARTING", "RUNNING"]),
    )) or 0)
    if in_flight:
        raise HTTPException(
            409,
            "An Actor is running in this campaign right now. Wait for it to finish before changing limits, "
            "or press Disable campaign execution to stop it.",
        )
    values = payload.model_dump()
    if policy is not None:
        removed_actor_ids = set(policy.allowed_actor_ids or []) - set(payload.allowed_actor_ids)
        newly_blocked_pricing = set(policy.allowed_pricing_models or []) - set(payload.allowed_pricing_models)
        staged_requests = list(db.scalars(select(CampaignApifyRunRequest).where(
            CampaignApifyRunRequest.campaign_id == campaign_id,
            CampaignApifyRunRequest.status.in_(["APPROVED_STAGED", "STARTING", "RUNNING"]),
        )).all())
        conflicts = [
            item for item in staged_requests
            if item.actor_id in removed_actor_ids
            or item.pricing_model in newly_blocked_pricing
            or payload.free_only and item.pricing_model != "FREE"
            or item.requested_cost_cap_usd > payload.max_cost_usd
        ]
        if conflicts:
            raise HTTPException(
                status_code=409,
                detail="Cancel active staged approvals before removing their Actor, pricing permission, or approved cost ceiling.",
            )
    if policy is not None and payload.campaign_budget_usd < (
        policy.spent_to_date_usd + policy.reserved_spend_usd
    ):
        raise HTTPException(
            status_code=422,
            detail="Campaign budget cannot be lower than recorded spend plus active reservations.",
        )
    if policy is not None and payload.max_concurrent_runs < policy.reserved_run_count:
        raise HTTPException(
            status_code=422,
            detail="Concurrency limit cannot be lower than the number of active approved requests.",
        )
    if policy is None:
        policy = CampaignApifyExecutionPolicy(
            campaign_id=campaign_id,
            updated_by_email=owner.email,
            execution_enabled=False,
            **values,
        )
        db.add(policy)
    else:
        for key, value in values.items():
            setattr(policy, key, value)
        policy.updated_by_email = owner.email
        policy.execution_enabled = False

    db.commit()
    db.refresh(policy)
    return policy


@router.get(
    "/{campaign_id}/apify-run-requests",
    response_model=list[ApifyRunRequestRead],
)
def list_campaign_apify_run_requests(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=250),
    db: Session = Depends(get_db),
):
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    return list(db.scalars(
        select(CampaignApifyRunRequest)
        .where(CampaignApifyRunRequest.campaign_id == campaign_id)
        .order_by(CampaignApifyRunRequest.created_at.desc())
        .limit(limit)
    ).all())


@router.get(
    "/{campaign_id}/apify-spend-ledger",
    response_model=list[ApifySpendLedgerRead],
)
def list_campaign_apify_spend_ledger(
    campaign_id: int,
    limit: int = Query(default=250, ge=1, le=500),
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    return list(db.scalars(
        select(CampaignApifySpendLedger)
        .where(CampaignApifySpendLedger.campaign_id == campaign_id)
        .order_by(CampaignApifySpendLedger.created_at.desc(), CampaignApifySpendLedger.id.desc())
        .limit(limit)
    ).all())


@router.post(
    "/{campaign_id}/apify-run-requests",
    response_model=ApifyRunRequestRead,
    status_code=201,
)
def create_campaign_apify_run_request(
    campaign_id: int,
    payload: ApifyRunRequestCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create an approval request from saved, schema-validated Actor input. Never starts an Actor."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")

    existing = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.idempotency_key == payload.idempotency_key,
    ))
    if existing is not None:
        if (
            existing.actor_id == payload.actor_id
            and existing.requested_by_email == current_user.email
        ):
            return existing
        raise HTTPException(409, "This idempotency key has already been used for another request.")

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ))
    if policy is None:
        raise HTTPException(409, "Configure campaign Actor safety limits before requesting approval.")

    actor = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == payload.actor_id,
    ))
    if actor is None:
        raise HTTPException(404, "Actor is not shortlisted for this campaign.")
    if payload.actor_id not in (policy.allowed_actor_ids or []):
        raise HTTPException(403, "This Actor is not approved in the campaign allowlist.")

    pricing_model = str(actor.pricing_model or "UNKNOWN").upper()
    if pricing_model not in {"FREE", "PRICE_PER_DATASET_ITEM", "PAY_PER_EVENT"}:
        raise HTTPException(422, "This Actor has an unsupported or unknown pricing model.")
    if pricing_model not in (policy.allowed_pricing_models or []):
        raise HTTPException(403, "This Actor's pricing model is not allowed by the campaign policy.")
    if policy.free_only and pricing_model != "FREE":
        raise HTTPException(403, "Free-only mode blocks paid Actors.")
    if (
        policy.max_cost_usd <= 0
        or policy.campaign_budget_usd <= 0
        or policy.max_cost_usd > policy.campaign_budget_usd
    ):
        raise HTTPException(
            409,
            "Set a positive per-run spend ceiling and campaign budget. Even FREE Actors can incur Apify platform-usage charges.",
        )

    if actor.input_schema_fetched_at is None or not isinstance(actor.input_schema, dict):
        raise HTTPException(409, "Inspect and load this Actor's input schema before requesting approval.")

    input_config = actor.input_config if isinstance(actor.input_config, dict) else {}
    config_errors = _actor_config_errors(input_config, actor.input_schema)
    if config_errors:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Saved Actor inputs are not ready for approval.",
                "errors": config_errors[:30],
            },
        )

    # Reserve for total Apify charges, not only charges from the Actor publisher.
    # A Store listing marked FREE can still consume billable platform resources.
    cost_cap = float(policy.max_cost_usd)
    request_record = CampaignApifyRunRequest(
        campaign_id=campaign_id,
        actor_id=actor.actor_id,
        actor_title=actor.title,
        pricing_model=pricing_model,
        input_config=input_config,
        request_note=payload.request_note,
        idempotency_key=payload.idempotency_key,
        status="PENDING_APPROVAL",
        requested_cost_cap_usd=cost_cap,
        reserved_cost_usd=0,
        requested_by_email=current_user.email,
    )
    db.add(request_record)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        # Idempotency protects retries when the client did not receive the first response.
        retry = db.scalar(select(CampaignApifyRunRequest).where(
            CampaignApifyRunRequest.campaign_id == campaign_id,
            CampaignApifyRunRequest.idempotency_key == payload.idempotency_key,
        ))
        if retry is not None and retry.actor_id == payload.actor_id and retry.requested_by_email == current_user.email:
            return retry
        raise HTTPException(409, "Could not create a duplicate-safe approval request.") from exc
    db.refresh(request_record)
    return request_record


@router.post(
    "/{campaign_id}/apify-run-requests/{request_id}/approve",
    response_model=ApifyRunRequestRead,
)
def approve_campaign_apify_run_request(
    campaign_id: int,
    request_id: int,
    payload: ApifyRunApproval,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Approve and reserve campaign budget/concurrency. Approval is staged; no Actor starts."""
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ).with_for_update())
    if request_record is None:
        raise HTTPException(404, "Actor run approval request not found.")
    if request_record.status == "APPROVED_STAGED":
        return request_record
    if request_record.status != "PENDING_APPROVAL":
        raise HTTPException(409, f"Cannot approve a request in status {request_record.status}.")

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ).with_for_update())
    if policy is None:
        raise HTTPException(409, "Campaign execution policy not found.")
    actor = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == request_record.actor_id,
    ))
    if actor is None or request_record.actor_id not in (policy.allowed_actor_ids or []):
        raise HTTPException(409, "Actor was removed or is no longer approved by the campaign allowlist.")
    if request_record.pricing_model not in (policy.allowed_pricing_models or []):
        raise HTTPException(409, "Actor pricing model is no longer allowed by campaign policy.")
    if policy.free_only and request_record.pricing_model != "FREE":
        raise HTTPException(409, "Free-only policy blocks this paid Actor.")
    if (
        policy.max_cost_usd <= 0
        or policy.campaign_budget_usd <= 0
        or policy.max_cost_usd > policy.campaign_budget_usd
        or request_record.requested_cost_cap_usd <= 0
        or request_record.requested_cost_cap_usd > policy.max_cost_usd
    ):
        raise HTTPException(
            409,
            "The current policy must provide a positive total run-cost cap and campaign budget for every Actor, including FREE Actors.",
        )

    reservation = float(request_record.requested_cost_cap_usd or 0)
    result = db.execute(
        update(CampaignApifyExecutionPolicy)
        .where(
            CampaignApifyExecutionPolicy.id == policy.id,
            CampaignApifyExecutionPolicy.reserved_run_count < CampaignApifyExecutionPolicy.max_concurrent_runs,
            CampaignApifyExecutionPolicy.campaign_budget_usd >= (
                CampaignApifyExecutionPolicy.spent_to_date_usd
                + CampaignApifyExecutionPolicy.reserved_spend_usd
                + reservation
            ),
        )
        .values(
            reserved_spend_usd=CampaignApifyExecutionPolicy.reserved_spend_usd + reservation,
            reserved_run_count=CampaignApifyExecutionPolicy.reserved_run_count + 1,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Campaign budget or concurrent approval capacity is exhausted.",
        )

    request_record.status = "APPROVED_STAGED"
    request_record.reserved_cost_usd = reservation
    request_record.approved_by_email = owner.email
    request_record.reviewed_by_email = owner.email
    request_record.approval_note = payload.approval_note
    request_record.approved_at = datetime.now(timezone.utc)
    db.add(CampaignApifySpendLedger(
        campaign_id=campaign_id,
        run_request_id=request_record.id,
        actor_id=request_record.actor_id,
        entry_type="RESERVE",
        amount_usd=reservation,
        idempotency_key=f"run:{request_record.id}:reserve",
        note="Owner-approved reservation. Actor execution remains disabled.",
        created_by_email=owner.email,
    ))
    db.commit()
    db.refresh(request_record)
    return request_record


@router.post(
    "/{campaign_id}/apify-run-requests/{request_id}/reject",
    response_model=ApifyRunRequestRead,
)
def reject_campaign_apify_run_request(
    campaign_id: int,
    request_id: int,
    payload: ApifyRunRejection,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ))
    if request_record is None:
        raise HTTPException(404, "Actor run approval request not found.")
    if request_record.status != "PENDING_APPROVAL":
        raise HTTPException(409, f"Cannot reject a request in status {request_record.status}.")
    request_record.status = "REJECTED"
    request_record.reviewed_by_email = owner.email
    request_record.approval_note = payload.reason
    db.commit()
    db.refresh(request_record)
    return request_record


@router.post(
    "/{campaign_id}/apify-run-requests/{request_id}/cancel",
    response_model=ApifyRunRequestRead,
)
def cancel_campaign_apify_run_request(
    campaign_id: int,
    request_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ).with_for_update())
    if request_record is None:
        raise HTTPException(404, "Actor run approval request not found.")
    if request_record.status == "CANCELLED":
        return request_record
    if request_record.status not in {"PENDING_APPROVAL", "APPROVED_STAGED"}:
        raise HTTPException(409, f"Cannot cancel a request in status {request_record.status}.")

    if request_record.status == "APPROVED_STAGED":
        policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
            CampaignApifyExecutionPolicy.campaign_id == campaign_id
        ).with_for_update())
        if policy is None:
            raise HTTPException(409, "Campaign execution policy not found.")
        reservation = float(request_record.reserved_cost_usd or 0)
        db.execute(
            update(CampaignApifyExecutionPolicy)
            .where(CampaignApifyExecutionPolicy.id == policy.id)
            .values(
                reserved_spend_usd=case(
                    (CampaignApifyExecutionPolicy.reserved_spend_usd >= reservation,
                     CampaignApifyExecutionPolicy.reserved_spend_usd - reservation),
                    else_=0.0,
                ),
                reserved_run_count=case(
                    (CampaignApifyExecutionPolicy.reserved_run_count > 0,
                     CampaignApifyExecutionPolicy.reserved_run_count - 1),
                    else_=0,
                ),
            )
        )
        db.add(CampaignApifySpendLedger(
            campaign_id=campaign_id,
            run_request_id=request_record.id,
            actor_id=request_record.actor_id,
            entry_type="RELEASE",
            amount_usd=reservation,
            idempotency_key=f"run:{request_record.id}:release:cancel",
            note="Owner cancelled the staged approval; reservation released.",
            created_by_email=owner.email,
        ))
        request_record.reserved_cost_usd = 0

    request_record.status = "CANCELLED"
    request_record.approval_note = "Cancelled by campaign owner."
    db.commit()
    db.refresh(request_record)
    return request_record


def _parse_apify_finished_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _apify_run_cost_is_stable(finished_at: str | None) -> bool:
    parsed = _parse_apify_finished_at(finished_at)
    return bool(
        parsed is not None
        and datetime.now(timezone.utc) >= parsed + timedelta(seconds=10)
    )


def _get_tracked_apify_run_status(request_record: CampaignApifyRunRequest) -> dict:
    if not request_record.apify_run_id:
        raise HTTPException(409, "This approval has not been linked to an Apify run.")
    try:
        run_info = ApifyProvider().actor_run_info(request_record.apify_run_id)
    except ApifyProviderError as exc:
        status_code = apify_http_status(exc)
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    if run_info["run_id"] != request_record.apify_run_id:
        raise HTTPException(502, "Apify returned a different run ID.")
    if run_info["actor_id"] != request_record.actor_id:
        raise HTTPException(409, "The Apify run Actor ID does not match the approved campaign Actor.")
    return run_info


@router.get(
    "/{campaign_id}/apify-run-requests/{request_id}/status",
)
def get_campaign_apify_run_status(
    campaign_id: int,
    request_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Read the live status of a linked run. This does not change request or billing records."""
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ))
    if request_record is None:
        raise HTTPException(404, "Actor run approval request not found.")
    if request_record.status not in {"RUNNING", "SUCCEEDED", "FAILED"}:
        raise HTTPException(409, "Only a linked running or settled Actor run can be refreshed.")

    run_info = _get_tracked_apify_run_status(request_record)
    terminal = run_info["status"] in {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
    return {
        "request": ApifyRunRequestRead.model_validate(request_record),
        "apify_run": run_info,
        "terminal": terminal,
        "reconciliation_ready": (
            terminal
            and run_info["usage_total_usd"] is not None
            and _apify_run_cost_is_stable(run_info["finished_at"])
        ),
        "note": (
            "Read-only status refresh. Apify's first terminal response may contain preliminary cost figures."
            if terminal else
            "Run is not yet terminal. No billing ledger entries were changed."
        ),
    }


@router.post(
    "/{campaign_id}/apify-run-requests/{request_id}/reconcile",
)
def reconcile_campaign_apify_run(
    campaign_id: int,
    request_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Reconcile verified Apify actual cost after terminal figures have stabilized."""
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ).with_for_update())
    if request_record is None:
        raise HTTPException(404, "Actor run approval request not found.")
    if request_record.status not in {"RUNNING", "SUCCEEDED", "FAILED"}:
        raise HTTPException(409, "Only a linked running or settled Actor run can be reconciled.")

    run_info = _get_tracked_apify_run_status(request_record)
    terminal_statuses = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
    if run_info["status"] not in terminal_statuses:
        raise HTTPException(409, "Apify has not reported a terminal status yet.")
    if not run_info["finished_at"]:
        raise HTTPException(409, "Apify has not supplied a run completion timestamp.")
    if run_info["usage_total_usd"] is None:
        raise HTTPException(409, "Apify did not return a trusted total run cost. No spend was recorded.")

    finished_at = _parse_apify_finished_at(run_info["finished_at"])
    if finished_at is None:
        raise HTTPException(502, "Apify returned an invalid run completion timestamp.")

    # Apify warns that the first terminal response can carry preliminary costs.
    # Wait ten seconds after completion before writing actual charges to the ledger.
    if not _apify_run_cost_is_stable(run_info["finished_at"]):
        raise HTTPException(
            status_code=409,
            detail="Apify's completed-run figures may still be preliminary. Refresh again after the ten-second stabilization window.",
        )

    final_status = "SUCCEEDED" if run_info["status"] == "SUCCEEDED" else "FAILED"
    try:
        settled = settle_apify_run(
            db,
            request_record.id,
            request_record.apify_run_id,
            actual_cost_usd=run_info["usage_total_usd"],
            final_status=final_status,
            actor_email=owner.email,
            finished_at=finished_at.astimezone(timezone.utc),
        )
    except ApifyAccountingError as exc:
        raise HTTPException(409, str(exc)) from exc

    return {
        "request": ApifyRunRequestRead.model_validate(settled),
        "apify_run": run_info,
        "reconciled": True,
        "note": "Apify-reported actual cost was recorded through the idempotent spend ledger.",
    }

def _actor_config_errors(value: dict, schema: dict) -> list[str]:
    errors: list[str] = []
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []

    for key in required:
        if key not in value:
            errors.append(f"Missing required field: {key}")

    if schema.get("additionalProperties") is False:
        for key in value:
            if key not in properties:
                errors.append(f"Unknown field: {key}")

    def check_field(field_value, field_schema, path: str, depth: int = 0):
        if len(errors) >= 30:
            return
        if depth > 8:
            errors.append(f"{path}: maximum nested input depth exceeded")
            return
        if field_schema.get("isSecret") is True:
            errors.append(f"{path}: secret fields cannot be saved in RINGO yet")
            return

        expected = field_schema.get("type")
        valid = {
            "string": lambda item: isinstance(item, str),
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "boolean": lambda item: isinstance(item, bool),
            "array": lambda item: isinstance(item, list),
            "object": lambda item: isinstance(item, dict),
        }.get(expected)
        if valid and not valid(field_value):
            errors.append(f"{path}: expected {expected}")
            return

        if isinstance(field_value, str):
            if field_schema.get("minLength") is not None and len(field_value) < field_schema["minLength"]:
                errors.append(f"{path}: value is shorter than allowed")
            if field_schema.get("maxLength") is not None and len(field_value) > field_schema["maxLength"]:
                errors.append(f"{path}: value is longer than allowed")
        if isinstance(field_value, int) and not isinstance(field_value, bool):
            if field_schema.get("minimum") is not None and field_value < field_schema["minimum"]:
                errors.append(f"{path}: value is below the minimum")
            if field_schema.get("maximum") is not None and field_value > field_schema["maximum"]:
                errors.append(f"{path}: value is above the maximum")
        if "enum" in field_schema and field_value not in field_schema["enum"]:
            errors.append(f"{path}: value is not one of the allowed options")

        if isinstance(field_value, dict):
            nested_props = field_schema.get("properties") if isinstance(field_schema.get("properties"), dict) else {}
            for key in field_schema.get("required") or []:
                if key not in field_value:
                    errors.append(f"{path}.{key}: required field is missing")
            if field_schema.get("additionalProperties") is False:
                for key in field_value:
                    if key not in nested_props:
                        errors.append(f"{path}.{key}: unknown field")
            for key, item in field_value.items():
                nested_schema = nested_props.get(key)
                if isinstance(nested_schema, dict):
                    check_field(item, nested_schema, f"{path}.{key}", depth + 1)
                elif field_schema.get("additionalProperties") is False:
                    continue
        if isinstance(field_value, list) and isinstance(field_schema.get("items"), dict):
            for index, item in enumerate(field_value[:100]):
                check_field(item, field_schema["items"], f"{path}[{index}]", depth + 1)

    for key, field_value in value.items():
        field_schema = properties.get(key)
        if isinstance(field_schema, dict):
            check_field(field_value, field_schema, key)
    return errors


@router.get(
    "/{campaign_id}/apify-actors/{actor_id}/input-schema",
    response_model=ApifyActorInputSchemaRead,
)
def refresh_campaign_apify_actor_schema(
    campaign_id: int,
    actor_id: str,
    db: Session = Depends(get_db),
):
    """Read the Actor's published input schema and cache it for this campaign."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    record = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == actor_id,
    ))
    if record is None:
        raise HTTPException(404, "Actor is not shortlisted for this campaign.")

    try:
        schema = ApifyProvider().actor_input_schema(actor_id)
    except ApifyProviderError as exc:
        status_code = 404 if exc.status_code == 404 else (503 if exc.status_code is None else 502)
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    fetched_at = datetime.now(timezone.utc).isoformat()
    record.input_schema = schema
    record.input_schema_fetched_at = fetched_at
    db.commit()
    return {
        "actor_id": actor_id,
        "schema_available": schema is not None,
        "input_schema": schema,
        "fetched_at": fetched_at,
        "message": (
            "Input schema loaded. Secret fields are identified and cannot be saved in RINGO."
            if schema is not None
            else "This Actor does not publish a structured input schema. A raw JSON configuration can still be reviewed separately."
        ),
    }


@router.put(
    "/{campaign_id}/apify-actors/{actor_id}/input-config",
    response_model=ApifyActorInputConfigRead,
)
def save_campaign_apify_actor_config(
    campaign_id: int,
    actor_id: str,
    payload: ApifyActorInputConfigUpdate,
    db: Session = Depends(get_db),
):
    """Save validated, non-secret Actor input values without executing the Actor."""
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")
    record = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == actor_id,
    ))
    if record is None:
        raise HTTPException(404, "Actor is not shortlisted for this campaign.")
    if record.input_schema is None:
        raise HTTPException(409, "Fetch this Actor's input schema before saving its input configuration.")

    try:
        serialized = json.dumps(payload.input_config, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Actor input configuration must contain valid JSON values.") from exc
    if len(serialized.encode("utf-8")) > 65_536:
        raise HTTPException(413, "Actor input configuration cannot exceed 64 KB.")
    errors = _actor_config_errors(payload.input_config, record.input_schema)
    if errors:
        raise HTTPException(422, detail={"message": "Actor input configuration is invalid.", "errors": errors})

    record.input_config = payload.input_config
    record.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(record)
    return {
        "actor_id": record.actor_id,
        "input_config": record.input_config,
        "updated_at": record.updated_at,
    }


@router.post("/{campaign_id}/hunter-domain-search")
def enrich_campaign_hunter_emails(
    campaign_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    lead_id: int | None = Query(default=None, ge=1),
    lead_ids: list[int] | None = Query(default=None),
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

    lead_query = select(Lead).where(Lead.campaign_id == campaign_id)
    if lead_id is not None and lead_ids is not None:
        raise HTTPException(422, "Use either lead_id or lead_ids, not both.")
    if lead_ids is not None:
        selected_ids = list(dict.fromkeys(lead_ids))
        if not selected_ids or len(selected_ids) > 25 or any(value < 1 for value in selected_ids):
            raise HTTPException(422, "Select between 1 and 25 valid company IDs.")
        lead_query = lead_query.where(Lead.id.in_(selected_ids)).order_by(
            Lead.score.desc(), Lead.company_name.asc()
        )
    elif lead_id is not None:
        lead_query = lead_query.where(Lead.id == lead_id)
    else:
        lead_query = lead_query.order_by(Lead.score.desc(), Lead.company_name.asc()).limit(limit)
    leads = list(db.scalars(lead_query).all())
    if lead_id is not None and not leads:
        raise HTTPException(404, "Company not found in this campaign.")
    if lead_ids is not None and {lead.id for lead in leads} != set(selected_ids):
        raise HTTPException(404, "One or more selected companies are not in this campaign.")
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
            hunter_email_results = {}
            for item in discovered:
                email = str(item.get("email") or "").strip().lower()
                if email and not is_valid_business_email(email):
                    report["skipped"] += 1
                    continue
                if email and email not in existing:
                    existing.add(email)
                    added.append(email)
                if email:
                    verification_status = str(item.get("verification_status") or "unknown").casefold()
                    notes.append(
                        f"Hunter.io Domain Search: {email} "
                        f"(verification status: {verification_status}; "
                        f"confidence: {item.get('confidence', 0)}/100)."
                    )
                    hunter_email_results[email] = {
                        "verification_status": verification_status,
                        "confidence": max(0, min(100, int(item.get("confidence") or 0))),
                        "type": str(item.get("type") or "unknown"),
                        "position": item.get("position"),
                        "seniority": item.get("seniority"),
                        "department": item.get("department"),
                        "source_urls": list(item.get("source_urls") or []),
                        "provider": "Hunter.io",
                    }
                for source_url in item.get("source_urls") or []:
                    if source_url not in urls:
                        urls.append(source_url)

            if discovered:
                public_data = dict(lead.public_data or {})
                existing_hunter_results = dict(public_data.get("hunter_email_results") or {})
                existing_hunter_results.update(hunter_email_results)
                public_data["hunter_email_results"] = existing_hunter_results
                lead.public_data = public_data
                lead.source_names = list(dict.fromkeys(
                    list(lead.source_names or []) + ["Hunter.io"]
                ))
                lead.source_urls = urls

            if added:
                lead.emails = list(lead.emails or []) + added
                lead.source_names = list(dict.fromkeys(list(lead.source_names or []) + ["Hunter.io"]))
                lead.source_urls = urls
                lead.validation_notes = notes[-100:]
                targeting = campaign.targeting or {}
                score, status, score_notes = score_lead(
                    {
                        **ai_fields(lead),
                        "company_name": lead.company_name, "website": lead.website,
                        "industry": lead.industry, "country": lead.country,
                        "phones": lead.phones or [], "emails": lead.emails or [],
                        "decision_makers": lead.decision_makers or [],
                        "employee_count": lead.employee_count,
                        "employee_range": lead.employee_range,
                        "location_match": lead.location_match,
                    },
                    campaign.industry, campaign.location,
                    decision_maker_titles=targeting.get("decision_maker_titles") or None,
                    decision_maker_departments=targeting.get("decision_maker_departments") or None,
                    target_industries=targeting.get("industries") or None,
                    company_sizes=targeting.get("company_sizes") or None,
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


def _record_email_finder_lookup(
    db: Session,
    *,
    provider_slug: str,
    campaign_id: int,
    lead_id: int,
    domain: str,
    result: dict,
    cached: bool,
    started_at: float,
) -> None:
    if result.get("email"):
        outcome = "found"
    elif str(result.get("status") or "").casefold() == "pending":
        outcome = "pending"
    else:
        attempts = result.get("provider_attempts") or []
        attempt_status = (
            str(attempts[-1].get("status") or "").casefold()
            if attempts and isinstance(attempts[-1], dict)
            else ""
        )
        if attempt_status in {"error", "unavailable", "rate_limited", "unauthorized"}:
            outcome = "error"
        elif attempt_status in {"rejected", "exhausted"}:
            outcome = attempt_status
        else:
            outcome = "not_found"

    db.add(EmailFinderLookup(
        provider=provider_slug,
        campaign_id=campaign_id,
        lead_id=lead_id,
        domain=domain,
        outcome=outcome,
        cached=bool(cached),
        estimated_credits=0 if cached else max(0, int(result.get("estimated_credits") or 0)),
        estimated_credits_max=0 if cached else max(
            0,
            int(result.get("estimated_credits_max") or result.get("estimated_credits") or 0),
        ),
        duration_ms=max(0, int((perf_counter() - started_at) * 1000)),
    ))


@router.post("/{campaign_id}/hunter-email-finder")
def find_hunter_email_for_decision_maker(
    campaign_id: int,
    lead_id: int = Query(ge=1),
    person_name: str = Query(min_length=2, max_length=160),
    person_title: str = Query(default="", max_length=160),
    linkedin_url: str | None = Query(default=None, max_length=500),
    provider: str = Query(min_length=1, max_length=40),
    db: Session = Depends(get_db),
):
    """Find one named decision-maker's work email using only the provider selected by the user."""
    provider_names = configured_email_provider_names()
    if not provider_names:
        raise HTTPException(
            status_code=503,
            detail=(
                "No email finder provider is configured. Add at least one of "
                "HUNTER_API_KEY, PROSPEO_API_KEY, FINDYMAIL_API_KEY, "
                "DROPCONTACT_API_KEY, SNOV_CLIENT_ID/SNOV_CLIENT_SECRET, or APOLLO_API_KEY."
            ),
        )

    selected_provider = provider.strip().casefold()
    if selected_provider not in PROVIDER_LABELS:
        raise HTTPException(422, "Choose a supported email finder provider.")
    if selected_provider not in configured_provider_slugs():
        raise HTTPException(409, f"{PROVIDER_LABELS[selected_provider]} is not configured on the RINGO backend.")

    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found.")

    lead = db.scalar(
        select(Lead).where(
            Lead.id == lead_id,
            Lead.campaign_id == campaign_id,
        )
    )
    if lead is None:
        raise HTTPException(404, "Company not found in this campaign.")

    domain = hunter_normalize_domain(lead.website or "")
    if not domain:
        raise HTTPException(422, "This company needs a valid website domain first.")

    expected_name = normalize_person_name(person_name)
    expected_title = normalize_person_title(person_title)
    expected_linkedin = normalize_linkedin_profile(linkedin_url)
    if not expected_name or len(expected_name.split()) < 2:
        raise HTTPException(422, "A full first and last name is required.")

    people = [
        dict(person)
        for person in (lead.decision_makers or [])
        if isinstance(person, dict)
    ]
    matches = []
    for index, candidate in enumerate(people):
        if normalize_person_name(candidate.get("name")) != expected_name:
            continue
        if expected_title and normalize_person_title(candidate.get("title")) != expected_title:
            continue
        if expected_linkedin and normalize_linkedin_profile(candidate.get("linkedin_url")) != expected_linkedin:
            continue
        matches.append(index)

    if len(matches) != 1:
        if not matches:
            raise HTTPException(
                404,
                "That decision-maker is no longer on this company record. Refresh the campaign and try again.",
            )
        raise HTTPException(
            409,
            "More than one matching decision-maker was found. Add or select a unique LinkedIn profile.",
        )

    person_index = matches[0]
    person = people[person_index]
    existing_email = str(person.get("email") or "").strip().lower()
    if existing_email:
        return {
            "campaign_id": campaign_id,
            "lead_id": lead_id,
            "person_name": person.get("name"),
            "email_found": True,
            "email": existing_email,
            "verification_status": person.get("email_verification_status") or "unknown",
            "provenance": person.get("email_provenance") or "unknown",
            "confidence": person.get("email_confidence") or 0,
            "provider": person.get("email_provider") or "Previously saved",
            "provider_attempts": [],
            "cached": True,
            "already_saved": True,
            "estimated_credits": 0,
            "estimated_credits_max": 0,
        }

    provider_signature = selected_provider
    cache_key = (
        "email-finder-person:v3:"
        + provider_signature[:120]
        + ":"
        + expected_name[:160]
        + ":"
        + expected_title[:100]
        + ":"
        + (expected_linkedin.casefold()[:100] if expected_linkedin else "no-linkedin")
    )
    now = datetime.now(timezone.utc)
    lookup_started_at = perf_counter()
    try:
        ttl_days = max(0, int(settings.email_finder_cache_ttl_days))
    except (TypeError, ValueError):
        ttl_days = 30
    try:
        negative_ttl_hours = max(1, min(168, int(settings.email_finder_negative_cache_hours)))
    except (TypeError, ValueError):
        negative_ttl_hours = 24

    cache = db.scalar(
        select(WebsiteEnrichmentCache).where(
            WebsiteEnrichmentCache.domain == domain,
            WebsiteEnrichmentCache.company_key == cache_key,
        )
    ) if ttl_days > 0 else None

    cache_valid = False
    cached_result = None
    if cache is not None:
        expiry = cache.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        cache_valid = expiry > now
        if cache_valid:
            stored = list(cache.emails or [])
            cached_result = stored[0] if stored and isinstance(stored[0], dict) else None

    pending_tasks = (
        list(cached_result.get("pending_tasks") or [])
        if isinstance(cached_result, dict) else []
    )
    cache_hit = cache_valid and not pending_tasks and isinstance(cached_result, dict)

    if cache_hit:
        result = cached_result
    else:
        try:
            result = find_person_work_email(
                domain,
                str(person.get("name") or person_name),
                person.get("linkedin_url") or linkedin_url,
                pending_tasks=pending_tasks,
                prior_attempts=(
                    list(cached_result.get("provider_attempts") or [])
                    if isinstance(cached_result, dict) else []
                ),
                provider_slugs=[selected_provider],
                hunter_provider_cls=HunterProvider,
            )
        except EmailFinderOptOut as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        if ttl_days > 0:
            if result.get("email"):
                expires = now + timedelta(days=ttl_days)
            else:
                expires = now + timedelta(hours=negative_ttl_hours)
            values = [result]
            if cache is None:
                cache = WebsiteEnrichmentCache(
                    domain=domain,
                    company_key=cache_key,
                    emails=values,
                    phones=[],
                    decision_makers=[],
                    description=None,
                    fetched_at=now,
                    expires_at=expires,
                )
                db.add(cache)
            else:
                cache.emails = values
                cache.fetched_at = now
                cache.expires_at = expires

    email = str(result.get("email") or "").strip().lower()
    provider = str(result.get("provider") or "").strip() or None
    provider_attempts = list(result.get("provider_attempts") or [])
    if not email:
        _record_email_finder_lookup(
            db,
            provider_slug=selected_provider,
            campaign_id=campaign_id,
            lead_id=lead_id,
            domain=domain,
            result=result,
            cached=cache_hit,
            started_at=lookup_started_at,
        )
        db.commit()
        pending = str(result.get("status") or "") == "pending"
        return {
            "campaign_id": campaign_id,
            "lead_id": lead_id,
            "person_name": person.get("name"),
            "email_found": False,
            "email": None,
            "status": "pending" if pending else "not_found",
            "pending": pending,
            "verification_status": result.get("verification_status") or ("pending" if pending else "not_found"),
            "provenance": result.get("provenance"),
            "confidence": result.get("confidence") or 0,
            "provider": provider,
            "provider_attempts": provider_attempts,
            "rejection_reason": result.get("rejection_reason"),
            "cached": cache_hit,
            "already_saved": False,
            "estimated_credits": 0 if cache_hit else int(result.get("estimated_credits") or 0),
            "estimated_credits_max": 0 if cache_hit else int(result.get("estimated_credits_max") or 0),
        }

    email_domain = email.rsplit("@", 1)[-1]
    if (
        not is_valid_business_email(email)
        or (email_domain != domain and not email_domain.endswith("." + domain))
    ):
        raise HTTPException(422, "The email finder result did not pass RINGO's business-domain checks.")

    verification_status = str(result.get("verification_status") or "unknown").casefold()
    provenance = str(result.get("provenance") or "unknown").casefold()
    source_urls = list(result.get("source_urls") or [])
    person = dict(person)
    person.update({
        "email": email,
        "email_verification_status": verification_status,
        "email_provenance": provenance,
        "email_confidence": max(0, min(int(result.get("confidence") or 0), 100)),
        "email_source_urls": source_urls,
        "email_provider": provider or "Unknown",
        "email_found_at": now.isoformat(),
    })
    people[person_index] = person
    lead.decision_makers = people

    current_emails = [
        str(value).strip().lower()
        for value in (lead.emails or [])
        if value
    ]
    if email not in current_emails:
        lead.emails = current_emails + [email]

    public_data = dict(lead.public_data or {})
    person_email_results = dict(public_data.get("email_finder_person_email_results") or {})
    person_email_results[cache_key] = {
        "email": email,
        "verification_status": verification_status,
        "provenance": provenance,
        "confidence": person["email_confidence"],
        "source_urls": source_urls,
        "provider": provider,
        "provider_attempts": provider_attempts,
        "checked_at": now.isoformat(),
    }
    public_data["email_finder_person_email_results"] = person_email_results
    lead.public_data = public_data
    if provider:
        lead.source_names = list(dict.fromkeys(list(lead.source_names or []) + [provider]))
    lead.source_urls = list(dict.fromkeys(list(lead.source_urls or []) + source_urls))
    lead.validation_notes = list(lead.validation_notes or []) + [
        f"{provider or 'Email finder'} matched {person.get('name')}: {email} "
        f"(verification: {verification_status}; provenance: {provenance}; "
        f"confidence: {person['email_confidence']}/100)."
    ]
    lead.updated_at = now

    targeting = campaign.targeting or {}
    score, status, score_notes = score_lead(
        {
            **ai_fields(lead),
            "company_name": lead.company_name,
            "website": lead.website,
            "industry": lead.industry,
            "country": lead.country,
            "phones": lead.phones or [],
            "emails": lead.emails or [],
            "decision_makers": lead.decision_makers or [],
            "employee_count": lead.employee_count,
            "employee_range": lead.employee_range,
            "location_match": lead.location_match,
        },
        campaign.industry,
        campaign.location,
        decision_maker_titles=targeting.get("decision_maker_titles") or None,
        decision_maker_departments=targeting.get("decision_maker_departments") or None,
        target_industries=targeting.get("industries") or None,
        company_sizes=targeting.get("company_sizes") or None,
    )
    lead.score, lead.status = score, status
    lead.validation_notes = (lead.validation_notes or [])[-90:] + score_notes[-10:]
    _record_email_finder_lookup(
        db,
        provider_slug=selected_provider,
        campaign_id=campaign_id,
        lead_id=lead_id,
        domain=domain,
        result=result,
        cached=cache_hit,
        started_at=lookup_started_at,
    )
    db.commit()

    return {
        "campaign_id": campaign_id,
        "lead_id": lead_id,
        "person_name": person.get("name"),
        "email_found": True,
        "email": email,
        "status": "found",
        "pending": False,
        "verification_status": verification_status,
        "provenance": provenance,
        "confidence": person["email_confidence"],
        "provider": provider,
        "provider_attempts": provider_attempts,
        "source_urls": source_urls,
        "cached": cache_hit,
        "already_saved": False,
        "estimated_credits": 0 if cache_hit else int(result.get("estimated_credits") or 1),
        "estimated_credits_max": 0 if cache_hit else int(result.get("estimated_credits_max") or result.get("estimated_credits") or 1),
    }


class FreePeopleIn(BaseModel):
    lead_ids: list[int] = Field(default_factory=list)
    search: bool = True


@router.post("/{campaign_id}/free-people")
def find_people_free(campaign_id: int, payload: FreePeopleIn, db: Session = Depends(get_db)):
    """Free decision-maker finder: public search results + email patterns + Reoon checks. No keys needed."""
    from app.services import people_finder

    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    ids = list(dict.fromkeys(payload.lead_ids))
    if not 1 <= len(ids) <= 10:
        raise HTTPException(422, "Pick between 1 and 10 companies at a time (free search limits).")
    leads = list(db.scalars(select(Lead).where(Lead.campaign_id == campaign_id, Lead.id.in_(ids))).all())
    if len(leads) != len(ids):
        raise HTTPException(404, "One or more companies are not in this campaign.")
    leads.sort(key=lambda lead: ids.index(lead.id))
    return people_finder.find_people(db, leads, reoon_budget=10, search=payload.search)


@router.post("/{campaign_id}/decision-makers")
def enrich_campaign_decision_makers(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    lead_id: int | None = Query(default=None, ge=1),
    lead_ids: list[int] | None = Query(default=None),
    force_refresh: bool = Query(default=False),
    provider: str = Query(default="getprospect", min_length=1, max_length=20),
    db: Session = Depends(get_db),
):
    """Enrich campaign leads using exactly one people-search provider selected by the user."""

    selected_provider = provider.strip().casefold()
    if selected_provider not in {"getprospect", "pdl"}:
        raise HTTPException(422, "Choose GetProspect or People Data Labs.")

    if selected_provider == "getprospect" and not settings.getprospect_api_key:
        raise HTTPException(status_code=503, detail="GetProspect API key is not configured.")
    if selected_provider == "pdl" and not settings.peopledatalabs_api_key:
        raise HTTPException(status_code=503, detail="People Data Labs API key is not configured.")

    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    company_action_limit = MAX_COMPANIES_PER_ACTION if selected_provider == "pdl" else 25
    leads_query = select(Lead).where(Lead.campaign_id == campaign_id)
    if lead_id is not None and lead_ids is not None:
        raise HTTPException(422, "Use either lead_id or lead_ids, not both.")
    if lead_ids is not None:
        selected_ids = list(dict.fromkeys(lead_ids))
        if (
            not selected_ids
            or len(selected_ids) > company_action_limit
            or any(value < 1 for value in selected_ids)
        ):
            raise HTTPException(
                422,
                f"Select between 1 and {company_action_limit} valid company IDs for this provider.",
            )
        leads_query = leads_query.where(Lead.id.in_(selected_ids)).order_by(
            Lead.score.desc(), Lead.company_name.asc()
        )
    elif lead_id is not None:
        leads_query = leads_query.where(Lead.id == lead_id)
    else:
        safe_limit = min(limit, company_action_limit) if selected_provider == "pdl" else limit
        leads_query = leads_query.order_by(
            Lead.score.desc(), Lead.company_name.asc()
        ).limit(safe_limit)

    leads = list(db.scalars(leads_query).all())
    if lead_id is not None and not leads:
        raise HTTPException(404, "Lead not found in this campaign")
    if lead_ids is not None and {lead.id for lead in leads} != set(selected_ids):
        raise HTTPException(404, "One or more selected leads are not in this campaign.")

    targeting = campaign.targeting or {}
    titles = targeting.get("decision_maker_titles") or None
    departments = targeting.get("decision_maker_departments") or None
    try:
        max_contacts = int(targeting.get("max_decision_makers_per_company", 3))
    except (TypeError, ValueError):
        max_contacts = 3
    max_contacts = max(1, min(max_contacts, 10))
    if selected_provider == "pdl":
        max_contacts = min(max_contacts, MAX_PROFILES_PER_COMPANY)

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
            "decision_makers": [],
            "industry_match": lead.industry_match,
            "location_match": lead.location_match,
            "description": lead.description,
            "source_names": list(lead.source_names or []),
            "source_urls": list(lead.source_urls or []),
        })
        candidate_leads.append(lead)

    # This is deliberately a single-adapter branch, never a provider waterfall.
    adapter = PeopleDataLabsProvider() if selected_provider == "pdl" else GetProspectProvider()
    report = adapter.enrich_candidates(
        candidates,
        job_titles=titles,
        departments=departments,
        max_people_per_company=max_contacts,
        db=db,
        force_refresh=force_refresh,
    )

    updated_leads = 0
    for lead, candidate in zip(candidate_leads, candidates):
        existing_people = lead.decision_makers or []
        discovered_people = candidate.get("decision_makers") or []
        new_people = merge_decision_makers([], discovered_people, limit=max_contacts)
        merged_people = merge_decision_makers(
            existing_people,
            new_people,
            limit=max(len(existing_people) + len(new_people), max_contacts),
        )
        if merged_people != existing_people:
            lead.decision_makers = merged_people
            score, status, notes = score_lead(
                {
                    **ai_fields(lead),
                    "company_name": lead.company_name,
                    "website": lead.website,
                    "industry": lead.industry,
                    "country": lead.country,
                    "phones": lead.phones or [],
                    "emails": lead.emails or [],
                    "decision_makers": merged_people,
                    "employee_count": lead.employee_count,
                    "employee_range": lead.employee_range,
                    "location_match": lead.location_match,
                },
                campaign.industry,
                campaign.location,
                decision_maker_titles=titles,
                decision_maker_departments=departments,
                target_industries=targeting.get("industries") or None,
                company_sizes=targeting.get("company_sizes") or None,
            )
            lead.score = score
            lead.status = status
            lead.validation_notes = notes
            lead.updated_at = datetime.now(timezone.utc)
            updated_leads += 1

    db.commit()
    return {
        "campaign_id": campaign_id,
        "provider": "People Data Labs" if selected_provider == "pdl" else "GetProspect",
        "companies_considered": len(leads),
        "companies_with_websites": len(candidates),
        "decision_makers_found": report.get("people_found", 0),
        "updated_leads": updated_leads,
        "provider_report": report,
    }

@router.post("/{campaign_id}/firmographics")
def enrich_campaign_firmographics(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Refresh public website firmographics and public data for existing prospects.

    Only explicit published facts are stored. Missing employee counts or
    revenue remain unknown rather than being estimated. Website fetch failures
    include bounded diagnostics so operators can distinguish DNS, network,
    HTTP, redirect and response-format problems.
    """
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    leads = list(db.scalars(
        select(Lead)
        .where(Lead.campaign_id == campaign_id)
        .order_by(Lead.score.desc(), Lead.company_name.asc())
        .limit(limit)
    ).all())

    candidates = []
    candidate_leads = []
    for lead in leads:
        candidate = {
            "company_name": lead.company_name,
            "website": lead.website,
            "domain": lead.domain,
            "address": lead.address,
            "city": lead.city,
            "region": lead.region,
            "country": lead.country,
            "phones": list(lead.phones or []),
            "emails": list(lead.emails or []),
            "decision_makers": list(lead.decision_makers or []),
            "description": lead.description,
            "source_names": list(lead.source_names or []),
            "source_urls": list(lead.source_urls or []),
            "employee_count": None,
            "employee_range": None,
            "annual_revenue": None,
            "founded_year": None,
            "company_type": None,
            "headquarters": None,
            "firmographic_source": None,
            "firmographic_confidence": None,
            "public_data": dict(lead.public_data or {}),
            "website_firmographic_evidence": {},
        }
        candidates.append(candidate)
        candidate_leads.append(lead)

    try:
        batch_size = max(1, min(int(settings.website_enrichment_max_leads), 50))
    except (TypeError, ValueError):
        batch_size = 50

    report = {
        "attempted": 0, "enriched": 0, "errors": 0, "skipped": 0,
        "cache_hits": 0, "cache_misses": 0, "cache_saved": 0,
        "network_attempted": 0, "failures": [], "website_checks": [],
    }
    firmographics_updated = 0
    contacts_updated = 0
    website_data_report = {
        "employee_counts_found": 0,
        "employee_ranges_found": 0,
        "revenues_found": 0,
        "founded_years_found": 0,
    }
    available_data_report = {
        "companies_with_employee_data": 0,
        "companies_with_revenue": 0,
    }
    open_data_report = {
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
    fields = (
        "employee_count", "employee_range", "annual_revenue",
        "founded_year", "company_type", "headquarters",
        "firmographic_source", "firmographic_confidence",
    )
    targeting = campaign.targeting or {}

    for start in range(0, len(candidates), batch_size):
        batch_candidates = candidates[start:start + batch_size]
        batch_leads = candidate_leads[start:start + batch_size]
        batch_report = enrich_candidates(
            batch_candidates,
            db=db,
            force_refresh=True,
        )
        for key, value in batch_report.items():
            if key in {"failures", "website_checks"}:
                report[key].extend(value or [])
            else:
                report[key] = report.get(key, 0) + int(value or 0)
        batch_failed_companies = {
            str(item.get("company_name") or "").strip().casefold()
            for item in (batch_report.get("failures") or [])
            if item.get("company_name")
        }

        for candidate in batch_candidates:
            if candidate.get("employee_count") is not None:
                website_data_report["employee_counts_found"] += 1
            if candidate.get("employee_range") is not None:
                website_data_report["employee_ranges_found"] += 1
            if candidate.get("annual_revenue") is not None:
                website_data_report["revenues_found"] += 1
            if candidate.get("founded_year") is not None:
                website_data_report["founded_years_found"] += 1

        batch_open_data_report = enrich_public_company_data(
            batch_candidates,
            db=db,
        )
        for key in (
            "companies_checked", "companies_with_public_data",
            "companies_with_firmographics", "employee_counts_found",
            "revenues_found", "cache_hits", "cache_misses",
            "cache_saved", "provider_errors",
        ):
            open_data_report[key] += int(batch_open_data_report.get(key) or 0)
        for source, count in (batch_open_data_report.get("sources_matched") or {}).items():
            open_data_report["sources_matched"][source] = (
                open_data_report["sources_matched"].get(source, 0) + int(count or 0)
            )

        # Count distinct prospects with data available after both website and
        # registry enrichment. Exact employee counts also carry a derived band,
        # so do not add counts and ranges together as separate companies.
        available_data_report["companies_with_employee_data"] += sum(
            1 for candidate in batch_candidates
            if candidate.get("employee_count") is not None
            or candidate.get("employee_range")
        )
        available_data_report["companies_with_revenue"] += sum(
            1 for candidate in batch_candidates
            if candidate.get("annual_revenue") is not None
        )

        for lead, candidate in zip(batch_leads, batch_candidates):
            before_firmographics = tuple(getattr(lead, field) for field in fields)
            website_fetch_failed = (
                str(lead.company_name or "").strip().casefold()
                in batch_failed_companies
            )
            existing_sources = {
                source.strip().casefold()
                for source in str(lead.firmographic_source or "").split(";")
                if source.strip()
            }
            website_only_facts = (
                not website_fetch_failed
                and any("company website" in source for source in existing_sources)
                and not any(
                    provider in source
                    for source in existing_sources
                    for provider in ("wikidata", "sec", "gleif", "usaspending")
                )
            )
            for field in fields:
                value = candidate.get(field)
                # A force-refresh re-evaluates website facts. Clear previously
                # scraped website-only values that are no longer supported;
                # preserve registry-backed values if the public lookup was not
                # able to refresh them this time.
                if value is not None or website_only_facts:
                    setattr(lead, field, value)
            lead.public_data = dict(lead.public_data or {})
            for provider, details in (candidate.get("public_data") or {}).items():
                merged_details = dict(lead.public_data.get(provider) or {})
                merged_details.update({
                    field: value for field, value in (details or {}).items()
                    if value is not None and value != ""
                })
                lead.public_data[provider] = merged_details

            if lead.website and not website_fetch_failed:
                website_evidence = candidate.get("website_firmographic_evidence") or {}
                if website_evidence:
                    lead.public_data["website_firmographics"] = website_evidence
                else:
                    lead.public_data.pop("website_firmographics", None)

            lead.source_names = list(dict.fromkeys(
                (lead.source_names or []) + (candidate.get("source_names") or [])
            ))
            lead.source_urls = list(dict.fromkeys(
                (lead.source_urls or []) + (candidate.get("source_urls") or [])
            ))
            if website_only_facts:
                lead.firmographic_source = candidate.get("firmographic_source")
                lead.firmographic_confidence = candidate.get("firmographic_confidence")
            else:
                lead.firmographic_source = candidate.get("firmographic_source") or lead.firmographic_source
                lead.firmographic_confidence = max(
                    float(lead.firmographic_confidence or 0),
                    float(candidate.get("firmographic_confidence") or 0),
                ) or None
            after_firmographics = tuple(getattr(lead, field) for field in fields)
            if after_firmographics != before_firmographics:
                firmographics_updated += 1

            old_contacts = (
                list(lead.emails or []),
                list(lead.phones or []),
                list(lead.decision_makers or []),
                lead.description,
            )
            lead.emails = candidate.get("emails") or []
            lead.phones = candidate.get("phones") or []
            lead.decision_makers = merge_decision_makers(
                lead.decision_makers or [],
                candidate.get("decision_makers") or [],
                limit=20,
            )
            if not lead.description and candidate.get("description"):
                lead.description = candidate["description"]
            lead.source_names = list(dict.fromkeys(
                (lead.source_names or []) + (candidate.get("source_names") or [])
            ))
            lead.source_urls = list(dict.fromkeys(
                (lead.source_urls or []) + (candidate.get("source_urls") or [])
            ))
            new_contacts = (
                list(lead.emails or []),
                list(lead.phones or []),
                list(lead.decision_makers or []),
                lead.description,
            )
            if new_contacts != old_contacts:
                contacts_updated += 1

            score, status, notes = score_lead(
                {
                    **ai_fields(lead),
                    "company_name": lead.company_name,
                    "website": lead.website,
                    "industry": lead.industry,
                    "description": lead.description,
                    "country": lead.country,
                    "phones": lead.phones or [],
                    "emails": lead.emails or [],
                    "decision_makers": lead.decision_makers or [],
                    "industry_match": lead.industry_match,
                    "employee_count": lead.employee_count,
                    "employee_range": lead.employee_range,
                    "location_match": lead.location_match,
                },
                campaign.industry,
                campaign.location,
                decision_maker_titles=targeting.get("decision_maker_titles") or None,
                decision_maker_departments=targeting.get("decision_maker_departments") or None,
                target_industries=targeting.get("industries") or None,
                company_sizes=(campaign.targeting or {}).get("company_sizes") or None,
            )
            lead.score = score
            lead.status = status
            lead.validation_notes = notes
            lead.updated_at = datetime.now(timezone.utc)

    db.commit()
    return {
        "campaign_id": campaign_id,
        "companies_considered": len(leads),
        "companies_with_websites": len(candidates),
        "firmographics_updated": firmographics_updated,
        "contacts_updated": contacts_updated,
        "website_data_report": website_data_report,
        "available_data_report": available_data_report,
        "public_data_report": open_data_report,
        "provider_report": report,
    }


@router.post("/{campaign_id}/ai-analyze")
def ai_analyze_campaign(
    campaign_id: int,
    limit: int = Query(default=40, ge=1, le=500),
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Run free-tier AI analysis on existing campaign leads.

    Verifies industry fit, writes a short summary, a fit reason and a cold
    email opening line, then re-scores each lead. Leads whose data has not
    changed since their last analysis are skipped unless ``force`` is set.
    """

    if not ai_available():
        raise HTTPException(
            status_code=503,
            detail=(
                "AI is not configured. Add a free GROQ_API_KEY or "
                "GEMINI_API_KEY to the API environment variables."
            ),
        )

    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found")

    report = analyze_campaign_leads(db, campaign, limit=limit, force=force)
    return {"campaign_id": campaign_id, **report}


@router.post("/{campaign_id}/jobs/{job_id}/cancel", response_model=JobRead)
def cancel_discovery_job(
    campaign_id: int,
    job_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Request cooperative cancellation of one queued or running discovery job."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    job = db.scalar(
        select(DiscoveryJob).where(
            DiscoveryJob.id == job_id,
            DiscoveryJob.campaign_id == campaign_id,
        ).with_for_update()
    )
    if job is None:
        raise HTTPException(404, "Discovery run not found")
    if job.status in {"completed", "failed", "cancelled"}:
        raise HTTPException(409, f"This discovery run is already {job.status}.")
    if job.status not in {"queued", "running", "cancelling"}:
        raise HTTPException(409, f"This discovery run cannot be cancelled from status {job.status}.")
    if job.status != "cancelling":
        job.status = "cancelling"
        db.commit()
        db.refresh(job)
    return job


@router.get("/{campaign_id}/jobs", response_model=list[JobRead])
def list_jobs(campaign_id: int, db: Session = Depends(get_db)):
    if not db.get(Campaign, campaign_id):
        raise HTTPException(404, "Campaign not found")
    return list(db.scalars(select(DiscoveryJob).where(DiscoveryJob.campaign_id == campaign_id).order_by(DiscoveryJob.created_at.desc()).limit(25)).all())


@router.delete("/{campaign_id}/leads")
def bulk_delete_campaign_leads(
    campaign_id: int,
    payload: LeadBulkDeleteRequest,
    current_user: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Permanently delete up to 100 explicitly selected leads from one campaign.

    Only the founder/owner may use this operation. Deletion is blocked while a
    discovery job is queued or running, so an in-flight job cannot immediately
    recreate or mutate records while the owner is cleaning the list.
    """
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found.")

    active_job = db.scalar(
        select(DiscoveryJob.id)
        .where(
            DiscoveryJob.campaign_id == campaign_id,
            DiscoveryJob.status.in_(["queued", "running"]),
        )
        .limit(1)
    )
    if active_job is not None:
        raise HTTPException(
            status_code=409,
            detail="Wait for the active discovery run to finish before deleting prospects.",
        )

    selected_ids = payload.ids
    matching_ids = list(
        db.scalars(
            select(Lead.id).where(
                Lead.campaign_id == campaign_id,
                Lead.id.in_(selected_ids),
            )
        ).all()
    )
    if set(matching_ids) != set(selected_ids):
        raise HTTPException(
            status_code=404,
            detail="One or more selected prospects were not found in this campaign. Refresh the list and try again.",
        )

    result = db.execute(
        sa_delete(Lead).where(
            Lead.campaign_id == campaign_id,
            Lead.id.in_(selected_ids),
        )
    )
    db.commit()

    return {
        "campaign_id": campaign_id,
        "deleted_count": result.rowcount or len(selected_ids),
        "deleted_ids": selected_ids,
    }


@router.post("/{campaign_id}/validate")
def validate_campaign_leads(
    campaign_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Persist a non-destructive quality review of existing campaign prospects."""

    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    active_job = db.scalar(
        select(DiscoveryJob.id)
        .where(
            DiscoveryJob.campaign_id == campaign_id,
            DiscoveryJob.status.in_(["queued", "running"]),
        )
        .limit(1)
    )
    if active_job is not None:
        raise HTTPException(
            status_code=409,
            detail="Wait for the active discovery run to finish before reviewing prospect data.",
        )

    leads = list(db.scalars(
        select(Lead).where(Lead.campaign_id == campaign_id)
    ).all())
    report = {
        "campaign_id": campaign_id,
        "companies_checked": len(leads),
        "records_rescored": 0,
        "invalid_emails_removed": 0,
        "duplicate_emails_removed": 0,
        "invalid_phones_removed": 0,
        "duplicate_phones_removed": 0,
        "personal_emails_flagged": 0,
        "industry_mismatches_found": 0,
        "qualified_after_review": 0,
        "needs_review_after_review": 0,
        "company_only_after_review": 0,
    }

    for lead in leads:
        review = review_lead_quality(lead, campaign)
        lead.emails = review["emails"]
        lead.phones = review["phones"]
        lead.industry_match = review["industry_match"]
        lead.score = review["score"]
        lead.status = review["status"]
        lead.validation_notes = review["validation_notes"]

        report["records_rescored"] += 1
        for key in (
            "invalid_emails_removed",
            "duplicate_emails_removed",
            "invalid_phones_removed",
            "duplicate_phones_removed",
            "personal_emails_flagged",
        ):
            report[key] += review[key]

        if not review["industry_match"]:
            report["industry_mismatches_found"] += 1
        if review["status"] == "qualified":
            report["qualified_after_review"] += 1
        elif review["status"] == "needs_review":
            report["needs_review_after_review"] += 1
        else:
            report["company_only_after_review"] += 1

    db.commit()
    return report





class _CompanyPageParser(HTMLParser):
    """Extract visible page text and JSON-LD blocks without executing page content."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts = []
        self.text_parts = []
        self.json_ld_parts = []
        self._in_title = False
        self._in_json_ld = False
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag.lower() in {"script", "style", "noscript"}:
            if tag.lower() == "script" and "ld+json" in (attrs.get("type") or "").lower():
                self._in_json_ld = True
            else:
                self._skip_depth += 1
        elif tag.lower() == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self._in_title = False
        elif tag.lower() == "script" and self._in_json_ld:
            self._in_json_ld = False
        elif tag.lower() in {"script", "style", "noscript"} and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        value = (data or "").strip()
        if not value:
            return
        if self._in_json_ld:
            self.json_ld_parts.append(value)
        elif self._in_title:
            self.title_parts.append(value)
        elif not self._skip_depth:
            self.text_parts.append(value)


def _verify_company_domain_identity(lead, html, final_url):
    """Verify a company/domain match using independent website and lead signals.

    City or region appearing on a page is weak context only; it can never
    independently turn a domain into a verified company website.
    """
    parser = _CompanyPageParser()
    try:
        parser.feed(html or "")
    except Exception:
        pass

    page_title = " ".join(parser.title_parts)
    page_text = " ".join(parser.title_parts + parser.text_parts)
    page_lower = page_text.lower()
    page_norm = re.sub(r"[^a-z0-9]+", " ", page_lower).strip()

    stop_words = {
        "and", "the", "of", "for", "a", "an", "co", "company", "inc", "llc",
        "llp", "lp", "corp", "corporation", "incorporated", "limited", "ltd",
        "services", "service", "group", "holdings", "holding", "partners",
    }

    def tokens(value, keep_short=False):
        found = re.findall(r"[a-z0-9]+", str(value or "").lower())
        return [
            token for token in found
            if token not in stop_words and (keep_short or len(token) > 2)
        ]

    company = (getattr(lead, "company_name", None) or "").strip()
    company_raw_tokens = tokens(company, keep_short=True)
    company_tokens = [token for token in company_raw_tokens if len(token) > 2]
    if not company_tokens and company_raw_tokens:
        company_tokens = company_raw_tokens

    def token_matches(left, right):
        if left == right:
            return True
        if len(left) >= 5 and len(right) >= 5:
            return left[:5] == right[:5]
        return False

    def name_coverage(candidate):
        candidate_tokens = tokens(candidate)
        if not company_tokens or not candidate_tokens:
            return 0.0
        matched = sum(
            1 for company_token in company_tokens
            if any(token_matches(company_token, candidate_token) for candidate_token in candidate_tokens)
        )
        return matched / len(company_tokens)

    schema_names = []
    schema_phones = []
    schema_emails = []

    def collect_schema(value):
        if isinstance(value, list):
            for item in value:
                collect_schema(item)
        elif isinstance(value, dict):
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                schema_names.append(name.strip())
            telephone = value.get("telephone")
            if isinstance(telephone, str):
                schema_phones.append(re.sub(r"\D", "", telephone))
            email = value.get("email")
            if isinstance(email, str):
                schema_emails.append(email.lower().replace("mailto:", "").strip())
            for key, child in value.items():
                if key in {"@graph", "mainEntity", "publisher", "provider"}:
                    collect_schema(child)

    for block in parser.json_ld_parts:
        try:
            collect_schema(json.loads(block))
        except (TypeError, ValueError):
            continue

    title_name_match = name_coverage(page_title) >= 0.75 and (
        len(company_tokens) >= 2 or (company_tokens and len(company_tokens[0]) >= 6)
    )
    schema_name_match = any(
        name_coverage(schema_name) >= 0.75
        and (len(company_tokens) >= 2 or (company_tokens and len(company_tokens[0]) >= 6))
        for schema_name in schema_names
    )
    body_name_match = name_coverage(page_text) >= 0.80 and (
        len(company_tokens) >= 2 or (company_tokens and len(company_tokens[0]) >= 6)
    )
    name_match = title_name_match or schema_name_match or body_name_match

    hostname = (urlparse(final_url).hostname or "").lower().strip(".")
    if hostname.startswith("www."):
        hostname = hostname[4:]
    host_label = hostname.split(".", 1)[0]
    host_compact = re.sub(r"[^a-z0-9]", "", host_label)

    domain_tokens = company_tokens
    matched_domain_tokens = [
        token for token in domain_tokens
        if token in host_compact or (len(token) >= 6 and token[:5] in host_compact)
    ]
    domain_coverage = (
        len(matched_domain_tokens) / len(domain_tokens) if domain_tokens else 0.0
    )

    domain_variants = []
    compact_name = "".join(company_tokens)
    if compact_name:
        domain_variants.append(compact_name)
        for size in (1, 2, 3):
            if len(company_tokens) >= size:
                domain_variants.append("".join(company_tokens[:size]))

    initials = "".join(token for token in company_raw_tokens if len(token) == 1)
    if initials and company_tokens:
        domain_variants.append(initials + company_tokens[0])

    from difflib import SequenceMatcher
    domain_similarity = max(
        (SequenceMatcher(None, variant, host_compact).ratio()
         for variant in domain_variants if len(variant) >= 6 and len(host_compact) >= 6),
        default=0.0,
    )
    domain_match = bool(
        len(host_compact) >= 6
        and (
            (len(domain_tokens) == 1 and len(domain_tokens[0]) >= 6 and domain_coverage == 1.0)
            or (len(domain_tokens) >= 2 and domain_coverage >= 0.67)
            or domain_similarity >= 0.78
        )
    )

    def flatten_values(values, preferred_keys):
        flattened = []
        for item in values or []:
            if isinstance(item, dict):
                for key in preferred_keys:
                    if item.get(key):
                        flattened.append(str(item[key]))
                        break
            elif item:
                flattened.append(str(item))
        return flattened

    lead_phones = flatten_values(getattr(lead, "phones", []) or [], ("value", "phone", "number"))
    lead_emails = flatten_values(getattr(lead, "emails", []) or [], ("value", "email", "address"))

    page_phone_values = list(schema_phones)
    page_phone_values.extend(re.findall(r"\+?\d[\d\s().-]{5,}\d", page_text))
    normalized_page_phones = [
        re.sub(r"\D", "", value) for value in page_phone_values
    ]
    phone_match = any(
        len(digits) >= 7 and any(
            len(page_digits) >= 7
            and (digits[-10:] in page_digits or page_digits[-10:] in digits)
            for page_digits in normalized_page_phones
        )
        for digits in (re.sub(r"\D", "", value) for value in lead_phones)
    )

    email_domains = [
        value.lower().strip().rsplit("@", 1)[-1]
        for value in lead_emails if "@" in value
    ]
    host_matches_email = any(
        domain == hostname
        or hostname.endswith("." + domain)
        or domain.endswith("." + hostname)
        for domain in email_domains
    )
    visible_email_match = any(
        value.lower().strip() in page_lower
        for value in lead_emails if "@" in value
    )
    schema_email_match = any(
        value.lower() in page_lower
        for value in schema_emails if value
    )
    email_match = host_matches_email or visible_email_match or schema_email_match

    location_values = [
        getattr(lead, "city", None),
        getattr(lead, "region", None),
        getattr(lead, "address", None),
    ]
    location_terms = [
        str(value).strip().lower()
        for value in location_values
        if value and len(str(value).strip()) > 2
    ]
    location_match = any(term in page_norm for term in location_terms)

    score = (
        (30 if domain_match else 0)
        + (30 if schema_name_match else 0)
        + (25 if title_name_match else 0)
        + (15 if body_name_match else 0)
        + (25 if phone_match else 0)
        + (20 if email_match else 0)
        + (5 if location_match else 0)
    )
    verified = bool(
        (domain_match and name_match)
        or ((schema_name_match or title_name_match) and (phone_match or email_match))
        or (body_name_match and phone_match)
    )
    return {
        "status": "verified" if verified else "unverified",
        "confidence": min(score, 100),
        "matched_tokens": [
            token for token in company_tokens
            if token in page_norm or token in host_compact
        ],
        "signals": {
            "company_name": name_match,
            "page_title": title_name_match,
            "schema_org_name": schema_name_match,
            "domain_name": domain_match,
            "phone": phone_match,
            "email_domain": email_match,
            "location": location_match,
        },
        "schema_org_names": schema_names[:10],
        "checked_url": final_url,
        "note": (
            "The company name is supported by an aligned domain or an independent contact/structured-data match."
            if verified else
            "The page responded, but the available signals do not reliably link this domain to the listed company."
        ),
    }


@router.post("/{campaign_id}/website-opportunities/check")
def check_website_opportunities(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Check listed homepages without confusing URL failure with company status.

    Missing listings remain verification_pending. Repeated 404/410 responses are
    recorded as listed_url_unavailable until the URL is confirmed as the company's
    official domain. A dead or redirected listing is not proof that a company has
    no website.
    """
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    leads = list(db.scalars(
        select(Lead)
        .where(Lead.campaign_id == campaign_id)
        .order_by(Lead.company_name.asc())
        .limit(limit)
    ).all())

    checked = 0
    counts = {
        "broken_website": 0,  # Retained for API compatibility; never inferred from HTTP 404/410 alone.
        "listed_url_unavailable": 0,
        "has_website": 0,
        "verification_pending": 0,
        "not_checked": 0,
    }
    now = datetime.now(timezone.utc)
    headers = {
        "User-Agent": settings.website_enrichment_user_agent,
        "Accept": "text/html,application/xhtml+xml",
    }
    timeout = httpx.Timeout(settings.website_enrichment_timeout_seconds)

    for lead in leads:
        checked += 1
        existing_evidence = dict(lead.website_evidence or {})
        domain_verification = existing_evidence.get("official_domain_verification", {})
        official_domain_verified = (
            isinstance(domain_verification, dict)
            and domain_verification.get("status") == "verified"
        )
        if not lead.website:
            lead.website_status = "verification_pending"
            lead.website_status_reason = (
                "No website is listed in the available business sources. "
                "An independent official-domain search is still required; "
                "this is not yet a confirmed no-website opportunity."
            )
            lead.website_evidence = {
                "signal": "website_not_listed",
                "confirmed": False,
                "source_names": list(lead.source_names or []),
                "source_urls": list(lead.source_urls or []),
            }
            lead.website_checked_at = now
            counts["verification_pending"] += 1
            continue

        diagnostics = []
        successful = False
        normalized = website_enrichment._normalize_website(lead.website)
        if not normalized or not website_enrichment._is_public_url(normalized):
            lead.website_status = "verification_pending"
            lead.website_status_reason = (
                "The listed URL could not be safely verified as a public website."
            )
            lead.website_evidence = {"signal": "unsafe_or_invalid_url", "confirmed": False}
            lead.website_checked_at = now
            counts["verification_pending"] += 1
            continue

        for _ in range(2):
            failure = {}
            try:
                with httpx.Client(
                    timeout=timeout,
                    headers=headers,
                    follow_redirects=False,
                ) as client:
                    result = website_enrichment._fetch_html_with_final_url(
                        client, normalized, diagnostics=failure
                    )
                if result:
                    successful = True
                    diagnostics.append({
                        "result": "html_received",
                        "final_url": result[1],
                    })
                    break
                diagnostics.append(dict(failure))
            except Exception as exc:
                diagnostics.append({
                    "category": "check_error",
                    "message": type(exc).__name__,
                })

        categories = [item.get("category") for item in diagnostics]
        statuses = [item.get("http_status") for item in diagnostics]
        confirmed_not_found = (
            not successful
            and len(diagnostics) == 2
            and all(category == "website_not_found" for category in categories)
            and all(status in (404, 410) for status in statuses)
        )

        identity_report = None
        if successful:
            html, final_url = result
            identity_report = _verify_company_domain_identity(lead, html, final_url)
            # A new successful page inspection replaces old identity evidence.
            # In particular, a prior weak "verified" result must not stay verified.
            existing_evidence["official_domain_verification"] = identity_report
            official_domain_verified = identity_report.get("status") == "verified"
            lead.website_status = "has_website"
            lead.website_status_reason = (
                "RINGO matched the homepage to this company using its name and corroborating public business signals."
                if official_domain_verified
                else (
                    "The listed URL returned valid HTML, but company ownership is not yet verified. "
                    "RINGO needs stronger matching evidence before treating it as the official company domain."
                )
            )
            counts["has_website"] += 1
        elif confirmed_not_found and official_domain_verified:
            lead.website_status = "broken_website"
            lead.website_status_reason = (
                "The independently verified official company domain returned HTTP 404/410 "
                "on two homepage checks."
            )
            counts["broken_website"] += 1
        elif confirmed_not_found:
            lead.website_status = "listed_url_unavailable"
            lead.website_status_reason = (
                "Two homepage checks returned HTTP 404/410 for this listed URL. "
                "The company's official domain has not been independently verified, "
                "so this is not classified as a broken company website."
            )
            counts["listed_url_unavailable"] += 1
        else:
            lead.website_status = "verification_pending"
            categories_seen = ", ".join(sorted({str(value) for value in categories if value}))
            lead.website_status_reason = (
                "The website could not be conclusively classified. "
                "Access restrictions, server errors, DNS/network failures and inspection limits "
                "are not treated as proof of a broken website."
                + (f" Observed: {categories_seen}." if categories_seen else "")
            )
            counts["verification_pending"] += 1

        lead.website_evidence = {
            **existing_evidence,
            "checked_url": normalized,
            "checks": diagnostics,
            "confirmed": successful or (confirmed_not_found and official_domain_verified),
            "listed_url_unavailable": confirmed_not_found and not official_domain_verified,
            "official_domain_verified": official_domain_verified,
            **({"official_domain_verification": identity_report} if identity_report else {}),
        }
        lead.website_checked_at = now

    db.commit()
    return {
        "campaign_id": campaign_id,
        "checked": checked,
        "counts": counts,
        "note": (
            "No-website status requires independent official-domain discovery; "
            "this check does not infer it from a missing directory URL."
        ),
    }


@router.post("/{campaign_id}/website-opportunities/discover-domains")
def discover_campaign_official_domains(
    campaign_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Discover and verify alternate company domains from public business records.

    Candidate domains are never saved as official until the fetched website passes
    RINGO's company identity verifier. Search-engine scraping and anti-bot bypasses
    are intentionally excluded.
    """
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    leads = list(db.scalars(
        select(Lead)
        .where(Lead.campaign_id == campaign_id)
        .order_by(Lead.score.desc(), Lead.company_name.asc())
        .limit(limit)
    ).all())

    report = discover_official_domains(
        leads,
        verify_identity=_verify_company_domain_identity,
        fallback_location=campaign.location,
    )
    db.commit()
    return {
        "campaign_id": campaign_id,
        **report,
    }


@router.post("/{campaign_id}/website-opportunities/analyze")
def analyze_website_opportunities(
    campaign_id: int,
    limit: int = Query(default=5, ge=1, le=5),
    db: Session = Depends(get_db),
):
    """Add independent uptime and mobile-quality evidence to existing website leads.

    Only public URLs that pass the same SSRF/public-network guard are sent to
    external checkers. These provider results never turn a 403 or other
    inconclusive response into a confirmed broken-site classification.
    """
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    leads = list(db.scalars(
        select(Lead)
        .where(
            Lead.campaign_id == campaign_id,
            Lead.website.is_not(None),
        )
        .order_by(Lead.company_name.asc())
    ).all())
    if not leads:
        return {
            "campaign_id": campaign_id,
            "checked": 0,
            "counts": {"needs_improvement": 0, "no_major_issue_detected": 0, "pending": 0},
            "note": "No prospects with a listed website were available for external analysis.",
        }

    # Analyze never-checked sites first; after the campaign is covered, refresh
    # the oldest checks so repeated runs continue to provide value.
    def has_external_analysis(lead):
        evidence = lead.website_evidence if isinstance(lead.website_evidence, dict) else {}
        return bool(evidence.get("external_verification"))

    unchecked = [lead for lead in leads if not has_external_analysis(lead)]
    selected = (unchecked or leads)[:limit]

    from concurrent.futures import ThreadPoolExecutor, as_completed

    outcomes = {}
    skipped = 0
    for lead in selected:
        normalized = website_enrichment._normalize_website(lead.website or "")
        if not normalized or not website_enrichment._is_public_url(normalized):
            outcomes[lead.id] = {
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "checked_url": None,
                "quality_status": "not_analyzed",
                "providers": {
                    "domainee": {"provider": "Domainee", "status": "skipped", "reason": "invalid_or_non_public_url"},
                    "pagespeed": {"provider": "Google PageSpeed Insights", "status": "skipped", "reason": "invalid_or_non_public_url"},
                },
            }
            skipped += 1
            continue
        outcomes[lead.id] = {"_future_url": normalized}

    pending = {
        lead_id: data["_future_url"]
        for lead_id, data in outcomes.items()
        if "_future_url" in data
    }
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {
            executor.submit(
                analyze_website_external_signals,
                url,
                timeout_seconds=15.0,
                pagespeed_api_key=settings.pagespeed_api_key,
            ): lead_id
            for lead_id, url in pending.items()
        }
        for future in as_completed(futures):
            lead_id = futures[future]
            try:
                outcomes[lead_id] = future.result()
            except Exception as exc:
                outcomes[lead_id] = {
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "quality_status": "not_analyzed",
                    "providers": {},
                    "error": type(exc).__name__,
                }

    counts = {"needs_improvement": 0, "no_major_issue_detected": 0, "pending": 0}
    for lead in selected:
        report = outcomes.get(lead.id, {})
        evidence = lead.website_evidence if isinstance(lead.website_evidence, dict) else {}
        evidence["external_verification"] = report
        lead.website_evidence = evidence

        # Do not score a URL that was just confirmed unavailable. Domain identity
        # still needs a separate search/verification step before qualification.
        if lead.website_status in {"broken_website", "listed_url_unavailable"}:
            counts["pending"] += 1
            continue

        quality_status = report.get("quality_status")
        if quality_status == "needs_improvement":
            lead.website_status = "needs_improvement"
            scores = (
                report.get("providers", {})
                .get("pagespeed", {})
                .get("scores", {})
            )
            low_scores = [
                f"{name.replace('-', ' ').title()} {score}/100"
                for name, score in (scores or {}).items()
                if isinstance(score, int) and score < 60
            ]
            lead.website_status_reason = (
                "Google PageSpeed Insights mobile audit found measurable issues: "
                + ", ".join(low_scores[:4])
                + "."
            )
            counts["needs_improvement"] += 1
        elif quality_status == "no_major_issue_detected":
            if lead.website_status == "needs_improvement":
                lead.website_status = "has_website"
            if lead.website_status in {"has_website", "needs_improvement"}:
                lead.website_status_reason = (
                    "The latest mobile Lighthouse category scores were all 60/100 or higher. "
                    "This does not mean the site has no other issues."
                )
            counts["no_major_issue_detected"] += 1
        else:
            counts["pending"] += 1

    db.commit()
    details = []
    for lead in selected:
        report = outcomes.get(lead.id, {})
        providers = report.get("providers", {}) if isinstance(report, dict) else {}
        details.append({
            "company_name": lead.company_name,
            "website": lead.website,
            "quality_status": report.get("quality_status", "not_analyzed") if isinstance(report, dict) else "not_analyzed",
            "domainee": providers.get("domainee", {}) if isinstance(providers, dict) else {},
            "pagespeed": providers.get("pagespeed", {}) if isinstance(providers, dict) else {},
            "scores": (
                providers.get("pagespeed", {}).get("scores", {})
                if isinstance(providers, dict) and isinstance(providers.get("pagespeed"), dict)
                else {}
            ),
        })
    provider_failures = {
        "domainee_unavailable": sum(
            1 for item in details if item["domainee"].get("status") in {"unavailable", "skipped"}
        ),
        "pagespeed_unavailable": sum(
            1 for item in details if item["pagespeed"].get("status") in {"unavailable", "skipped"}
        ),
    }
    return {
        "campaign_id": campaign_id,
        "checked": len(selected),
        "counts": counts,
        "provider_failures": provider_failures,
        "details": details,
        "note": (
            "Domainee provides an independent HTTP/uptime signal. Google PageSpeed "
            "provides mobile Lighthouse metrics. Provider status, HTTP errors and scores "
            "are returned per company. These checks measure the listed URL; they do not "
            "independently prove that the domain belongs to the business."
        ),
    }


@router.patch("/{campaign_id}/leads/{lead_id}/outreach", response_model=LeadRead)
def update_lead_outreach(
    campaign_id: int,
    lead_id: int,
    payload: LeadOutreachUpdate,
    db: Session = Depends(get_db),
):
    """Move a lead through the outreach pipeline (and optionally save a note)."""

    lead = db.get(Lead, lead_id)
    if lead is None or lead.campaign_id != campaign_id:
        raise HTTPException(404, "Lead not found")

    lead.outreach_stage = payload.stage
    if payload.note is not None:
        lead.outreach_note = payload.note.strip() or None
    lead.outreach_updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(lead)
    return LeadRead.model_validate(lead)


@router.get("/{campaign_id}/insights")
def campaign_insights(
    campaign_id: int,
    days: int = Query(default=30, ge=7, le=180),
    db: Session = Depends(get_db),
):
    """Aggregates for the campaign dashboard: momentum, cities, pipeline, audits."""

    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    rows = db.execute(
        select(
            Lead.created_at, Lead.city, Lead.region, Lead.outreach_stage,
            Lead.website_status, Lead.score, Lead.ai_analyzed_at,
        ).where(Lead.campaign_id == campaign_id)
    ).all()

    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)
    per_day = {start + timedelta(days=offset): 0 for offset in range(days)}
    previous_per_day = {previous_start + timedelta(days=offset): 0 for offset in range(days)}

    cities: dict[str, int] = {}
    stages = {stage: 0 for stage in OUTREACH_STAGES}
    website: dict[str, int] = {}
    ai_analyzed = 0
    added_today = 0

    for created_at, city, region, stage, website_status, score, ai_analyzed_at in rows:
        if created_at is not None:
            created_day = (created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).date()
            if created_day in per_day:
                per_day[created_day] += 1
            elif created_day in previous_per_day:
                previous_per_day[created_day] += 1
            if created_day == today:
                added_today += 1
        if city:
            label = f"{city.strip()}, {region.strip()}" if region else city.strip()
            cities[label] = cities.get(label, 0) + 1
        stage_key = stage if stage in stages else "new"
        stages[stage_key] += 1
        status_key = website_status or "not_checked"
        website[status_key] = website.get(status_key, 0) + 1
        if ai_analyzed_at is not None:
            ai_analyzed += 1

    contacted = stages["contacted"] + stages["replied"] + stages["meeting"] + stages["won"] + stages["lost"]
    replied = stages["replied"] + stages["meeting"] + stages["won"]
    website_issues = sum(
        count for status, count in website.items()
        if status in {"broken_website", "listed_url_unavailable", "no_website_listed", "needs_improvement"}
    )

    return {
        "campaign_id": campaign_id,
        "total": len(rows),
        "added_today": added_today,
        "ai_analyzed": ai_analyzed,
        "momentum": {
            "days": [day.isoformat() for day in per_day],
            "current": list(per_day.values()),
            "previous": list(previous_per_day.values()),
        },
        "top_cities": [
            {"label": label, "count": count}
            for label, count in sorted(cities.items(), key=lambda item: (-item[1], item[0]))[:6]
        ],
        "pipeline": stages,
        "reply_rate": round(replied / contacted * 100, 1) if contacted else None,
        "contacted": contacted,
        "replied": replied,
        "website": website,
        "website_issues": website_issues,
    }


# Imported lead lists carry a call tier at the start of the notes ("Tier 1 - Owner name matches business · …").
TIER_PREFIXES = {
    "1": "Tier 1", "2": "Tier 2", "3": "Tier 3", "3n": "Tier 3 - First name", "3i": "Tier 3 - Owner inbox",
}
LIST_FAST_PATH_MIN_LEADS = 2000  # big (imported) campaigns: page in the database instead of re-scoring everything


def _review_payload(lead: Lead, quality: dict) -> dict:
    payload = LeadRead.model_validate(lead).model_dump()
    payload.update({
        "emails": quality["emails"],
        "phones": quality["phones"],
        "industry_match": quality["industry_match"],
        "score": quality["score"],
        "status": quality["status"],
        "validation_notes": quality["validation_notes"],
    })
    return payload


@router.get("/{campaign_id}/cities")
def list_cities(
    campaign_id: int,
    industry: str | None = Query(default=None, max_length=120),
    db: Session = Depends(get_db),
):
    """Cities in a campaign with their lead counts (biggest first) for the city filter.

    Pass ``industry`` to count only that industry (e.g. Roofing leads per city)."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    filters = [Lead.campaign_id == campaign_id, Lead.city.is_not(None), Lead.city != ""]
    if industry and industry.strip():
        filters.append(func.lower(Lead.industry) == industry.strip().lower())
    rows = db.execute(
        select(Lead.city, Lead.region, func.count(Lead.id))
        .where(*filters)
        .group_by(Lead.city, Lead.region)
        .order_by(func.count(Lead.id).desc(), Lead.city.asc())
        .limit(2000)
    ).all()
    merged: dict[str, dict] = {}
    for city, region, count in rows:
        key = city.strip().lower()
        item = merged.setdefault(key, {"city": city.strip(), "region": region, "count": 0})
        item["count"] += int(count)
    return sorted(merged.values(), key=lambda item: (-item["count"], item["city"].casefold()))


@router.get("/{campaign_id}/industries")
def list_industries(
    campaign_id: int,
    city: str | None = Query(default=None, max_length=120),
    db: Session = Depends(get_db),
):
    """Industries in a campaign (Roofing, HVAC, Plumbing…) with lead counts, biggest first.

    Pass ``city`` to count only leads in that city."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found")
    filters = [Lead.campaign_id == campaign_id, Lead.industry.is_not(None), Lead.industry != ""]
    if city and city.strip():
        filters.append(func.lower(Lead.city) == city.strip().lower())
    rows = db.execute(
        select(Lead.industry, func.count(Lead.id))
        .where(*filters)
        .group_by(Lead.industry)
        .order_by(func.count(Lead.id).desc())
        .limit(500)
    ).all()
    merged: dict[str, dict] = {}
    for industry, count in rows:
        key = industry.strip().lower()
        item = merged.setdefault(key, {"industry": industry.strip(), "count": 0})
        item["count"] += int(count)
    return sorted(merged.values(), key=lambda item: (-item["count"], item["industry"].casefold()))


@router.get("/{campaign_id}/leads", response_model=list[LeadRead])
def list_leads(
    campaign_id: int,
    search: str | None = None,
    status: str | None = None,
    min_score: int = Query(default=0, ge=0, le=100),
    has_email: bool | None = None,
    has_phone: bool | None = None,
    in_crm: bool | None = None,
    tier: str | None = Query(default=None, pattern="^(1|2|3|3n|3i)$"),
    city: str | None = Query(default=None, max_length=120),
    industry: str | None = Query(default=None, max_length=120),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    query = select(Lead).where(Lead.campaign_id == campaign_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(
            Lead.company_name.ilike(term), Lead.city.ilike(term), Lead.region.ilike(term),
            Lead.industry.ilike(term), Lead.outreach_note.ilike(term),
            cast(Lead.decision_makers, String).ilike(term),
        ))
    if tier:
        query = query.where(Lead.outreach_note.like(f"{TIER_PREFIXES[tier]}%"))
    if city and city.strip():
        query = query.where(func.lower(Lead.city) == city.strip().lower())
    if industry and industry.strip():
        query = query.where(func.lower(Lead.industry) == industry.strip().lower())
    if in_crm is not None:
        sent = select(CrmLink.lead_id).where(CrmLink.crm_deleted.is_(False))
        query = query.where(Lead.id.in_(sent) if in_crm else Lead.id.not_in(sent))

    quality_filters = bool(status or min_score or has_email is not None or has_phone is not None)
    if not quality_filters:
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        if total >= LIST_FAST_PATH_MIN_LEADS:
            page = db.scalars(
                query.order_by(Lead.score.desc(), Lead.company_name.asc(), Lead.id.asc()).offset(offset).limit(limit)
            ).all()
            reviewed = [_review_payload(lead, review_lead_quality(lead, campaign)) for lead in page]
            reviewed.sort(key=lambda item: (-item["score"], item["company_name"].casefold()))
            return reviewed

    records = list(db.scalars(
        query.order_by(Lead.company_name.asc())
    ).all())

    reviewed = []
    for lead in records:
        quality = review_lead_quality(lead, campaign)

        if quality["score"] < min_score:
            continue
        if status and quality["status"] != status:
            continue
        if has_email is not None and bool(quality["emails"]) != has_email:
            continue
        if has_phone is not None and bool(quality["phones"]) != has_phone:
            continue

        reviewed.append(_review_payload(lead, quality))

    reviewed.sort(key=lambda item: (-item["score"], item["company_name"].casefold()))
    return reviewed[offset:offset + limit]


@router.get("/{campaign_id}/export.csv")
def export_leads(campaign_id: int, db: Session = Depends(get_db)):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found")

    leads = db.scalars(
        select(Lead).where(Lead.campaign_id == campaign_id)
    ).all()
    reviewed = [
        (lead, review_lead_quality(lead, campaign))
        for lead in leads
    ]
    reviewed.sort(
        key=lambda item: (-item[1]["score"], item[0].company_name.casefold())
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Company", "Website", "Industry", "Address", "City", "Region", "Country", "Employee Count", "Employee Range", "Annual Revenue", "Founded Year", "Company Type", "Headquarters", "Firmographic Source", "Phones", "Emails", "LinkedIn", "Decision Makers", "Score", "Status", "Sources", "AI Industry Match", "AI Confidence", "AI Summary", "AI Fit Reason", "AI Icebreaker"])
    for lead, quality in reviewed:
        writer.writerow([
            lead.company_name, lead.website or "", lead.industry or "", lead.address or "", lead.city or "", lead.region or "", lead.country or "",
            lead.employee_count if lead.employee_count is not None else "",
            lead.employee_range or "", lead.annual_revenue or "",
            lead.founded_year if lead.founded_year is not None else "",
            lead.company_type or "", lead.headquarters or "", lead.firmographic_source or "",
            " | ".join(quality["phones"]), " | ".join(quality["emails"]), lead.linkedin_url or "", " | ".join((p.get("name", "") + (f" ({p.get('title','')})" if p.get("title") else "")) for p in (lead.decision_makers or []) if isinstance(p, dict)),
            quality["score"], quality["status"], " | ".join(lead.source_names or []),
            "" if lead.ai_industry_match is None else ("yes" if lead.ai_industry_match else "no"),
            "" if lead.ai_confidence is None else f"{lead.ai_confidence:.2f}",
            lead.ai_summary or "", lead.ai_fit_reason or "", lead.ai_icebreaker or "",
        ])
    filename = f"ringo-campaign-{campaign_id}-leads.csv"
    return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})