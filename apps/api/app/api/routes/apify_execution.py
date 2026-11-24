from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import (
    Campaign,
    CampaignApifyActor,
    CampaignApifyDatasetItem,
    CampaignApifyExecutionPolicy,
    CampaignApifyRunRequest,
    ApifyWorkerHeartbeat,
    User,
)
from app.services.apify_execution import import_run_dataset
from app.services.auth import get_current_user, require_owner
from app.services.providers.apify import ApifyProvider, ApifyProviderError

router = APIRouter(
    prefix="/campaigns",
    tags=["apify-execution"],
    dependencies=[Depends(get_current_user)],
)


class ApifyExecutionToggle(BaseModel):
    enabled: bool
    confirmation: str = Field(min_length=1, max_length=80)
    note: str = Field(min_length=8, max_length=500)

    @field_validator("confirmation", "note")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()


@router.get("/{campaign_id}/apify-execution")
def get_apify_execution_status(
    campaign_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found.")
    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ))
    counts = dict(db.execute(
        select(CampaignApifyRunRequest.status, func.count(CampaignApifyRunRequest.id))
        .where(CampaignApifyRunRequest.campaign_id == campaign_id)
        .group_by(CampaignApifyRunRequest.status)
    ).all())
    heartbeat = db.get(ApifyWorkerHeartbeat, 1)
    now = datetime.now(timezone.utc)
    last_seen = heartbeat.last_seen_at if heartbeat else None
    if last_seen is not None and last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    worker_online = bool(last_seen and now - last_seen <= timedelta(seconds=45))
    worker_execution_enabled = bool(heartbeat.execution_enabled) if heartbeat else False
    worker_token_configured = bool(heartbeat.api_token_configured) if heartbeat else False
    gates_open = bool(
        settings.apify_execution_master_switch
        and settings.apify_api_token
        and policy is not None
        and policy.execution_enabled
    )
    worker_dispatch_ready = bool(
        gates_open and worker_online and worker_execution_enabled and worker_token_configured
    )
    return {
        "campaign_id": campaign_id,
        "deployment_master_switch": bool(settings.apify_execution_master_switch),
        "apify_token_configured": bool(settings.apify_api_token),
        "campaign_execution_enabled": bool(policy.execution_enabled) if policy else False,
        "worker_online": worker_online,
        "worker_last_seen_at": last_seen,
        "worker_execution_enabled": worker_execution_enabled,
        "worker_token_configured": worker_token_configured,
        "worker_dispatch_ready": worker_dispatch_ready,
        "worker_dispatch_gates_open": gates_open,
        "worker_health_window_seconds": 45,
        "requires_owner_approval": True,
        "run_requests": {
            "pending_approval": int(counts.get("PENDING_APPROVAL", 0)),
            "approved_staged": int(counts.get("APPROVED_STAGED", 0)),
            "starting": int(counts.get("STARTING", 0)),
            "running": int(counts.get("RUNNING", 0)),
            "succeeded": int(counts.get("SUCCEEDED", 0)),
            "failed": int(counts.get("FAILED", 0)),
            "start_failed": int(counts.get("START_FAILED", 0)),
            "cancelled": int(counts.get("CANCELLED", 0)),
        },
        "warning": (
            "Execution is disabled at the API deployment level. No new Actor can start."
            if not settings.apify_execution_master_switch else
            "The API gate is enabled, but dispatch also requires a live worker heartbeat, worker-side execution switch and an individually owner-approved request."
        ),
    }


@router.post("/{campaign_id}/apify-execution")
def set_apify_execution_status(
    campaign_id: int,
    payload: ApifyExecutionToggle,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    campaign = db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(404, "Campaign not found.")
    required_phrase = (
        "ENABLE RINGO APIFY EXECUTION" if payload.enabled
        else "DISABLE RINGO APIFY EXECUTION"
    )
    if payload.confirmation != required_phrase:
        raise HTTPException(422, f"Type {required_phrase} exactly to confirm this change.")
    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ).with_for_update())
    if policy is None:
        raise HTTPException(409, "Configure campaign Actor safety limits before enabling execution.")

    if payload.enabled:
        if not settings.apify_execution_master_switch:
            raise HTTPException(
                409,
                "The deployment-level safety switch is OFF. An operator must explicitly set APIFY_EXECUTION_MASTER_SWITCH=true before a campaign can be enabled.",
            )
        if not settings.apify_api_token:
            raise HTTPException(409, "The Apify API token is not configured.")
        heartbeat = db.get(ApifyWorkerHeartbeat, 1)
        last_seen = heartbeat.last_seen_at if heartbeat else None
        if last_seen is not None and last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=timezone.utc)
        if last_seen is None or datetime.now(timezone.utc) - last_seen > timedelta(seconds=45):
            raise HTTPException(409, "The dedicated Apify worker has no recent heartbeat. Deploy and start the worker before enabling this campaign.")
        if not heartbeat.execution_enabled or not heartbeat.api_token_configured:
            raise HTTPException(409, "The dedicated Apify worker is online but its own execution switch or API token is not enabled.")
        if not policy.allowed_actor_ids:
            raise HTTPException(409, "Approve at least one shortlisted Actor in the campaign allowlist.")
        if policy.max_cost_usd <= 0 or policy.campaign_budget_usd <= 0:
            raise HTTPException(409, "Set positive per-run and campaign spend ceilings before enabling execution.")
        if policy.max_cost_usd > policy.campaign_budget_usd:
            raise HTTPException(409, "Per-run spend ceiling cannot exceed the campaign budget.")
        # Do not permit a UI toggle to bypass the per-request owner approval queue.
        policy.execution_enabled = True
    else:
        policy.execution_enabled = False

    policy.updated_by_email = owner.email
    policy.updated_at = datetime.now(timezone.utc)
    db.commit()

    aborted = 0
    abort_errors = []
    if not payload.enabled:
        running = list(db.scalars(select(CampaignApifyRunRequest).where(
            CampaignApifyRunRequest.campaign_id == campaign_id,
            CampaignApifyRunRequest.status == "RUNNING",
        )).all())
        provider = ApifyProvider()
        for request_record in running:
            if not request_record.apify_run_id:
                continue
            try:
                provider.abort_actor_run(request_record.apify_run_id)
                aborted += 1
            except ApifyProviderError as exc:
                abort_errors.append({
                    "request_id": request_record.id,
                    "message": str(exc),
                })
    return {
        "campaign_id": campaign_id,
        "campaign_execution_enabled": bool(policy.execution_enabled),
        "deployment_master_switch": bool(settings.apify_execution_master_switch),
        "running_actors_abort_requested": aborted,
        "abort_errors": abort_errors,
        "note": payload.note,
    }


@router.post("/{campaign_id}/apify-run-requests/{request_id}/abort")
def abort_apify_run_request(
    campaign_id: int,
    request_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ))
    if request_record is None:
        raise HTTPException(404, "Actor run request not found.")
    if request_record.status != "RUNNING" or not request_record.apify_run_id:
        raise HTTPException(409, "Only a tracked running Actor can be aborted.")
    try:
        result = ApifyProvider().abort_actor_run(request_record.apify_run_id)
    except ApifyProviderError as exc:
        status = 503 if exc.status_code is None or exc.status_code == 429 else (
            401 if exc.status_code == 401 else 403 if exc.status_code == 403 else 502
        )
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {
        "request_id": request_id,
        "run_id": request_record.apify_run_id,
        "apify_status": result["status"],
        "note": "Abort requested. The worker will confirm terminal status and reconcile actual charges.",
    }


@router.post("/{campaign_id}/apify-run-requests/{request_id}/import-dataset")
def import_apify_run_dataset(
    campaign_id: int,
    request_id: int,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Owner-triggered idempotent retry for importing a successful tracked run dataset."""
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ))
    if request_record is None:
        raise HTTPException(404, "Actor run request not found.")
    if request_record.status != "SUCCEEDED" or not request_record.apify_run_id:
        raise HTTPException(409, "Only a successfully settled Actor run can import its dataset.")
    try:
        run_info = ApifyProvider().actor_run_info(request_record.apify_run_id)
        if run_info["actor_id"] != request_record.actor_id:
            raise HTTPException(409, "The tracked run Actor does not match the approved Actor.")
        if run_info["status"] != "SUCCEEDED" or not run_info.get("dataset_id"):
            raise HTTPException(409, "The successful run has no accessible default dataset.")
        actor = db.scalar(select(CampaignApifyActor).where(
            CampaignApifyActor.campaign_id == campaign_id,
            CampaignApifyActor.actor_id == request_record.actor_id,
        ))
        if actor is None:
            raise HTTPException(409, "The Actor was removed from this campaign; dataset import is blocked.")
        policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
            CampaignApifyExecutionPolicy.campaign_id == campaign_id
        ))
        limit = int(policy.max_result_items if policy else 1000)
        provider = ApifyProvider()
    except ApifyProviderError as exc:
        status = 503 if exc.status_code is None or exc.status_code == 429 else (
            401 if exc.status_code == 401 else 403 if exc.status_code == 403 else 502
        )
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    imported = import_run_dataset(db, request_record, actor, provider, run_info["dataset_id"], limit)
    return {
        "request_id": request_id,
        "dataset_id": run_info["dataset_id"],
        "result": imported,
        "note": "Rows are imported or merged as unqualified leads with source attribution. No lead is automatically marked qualified.",
    }


@router.get("/{campaign_id}/apify-run-requests/{request_id}/dataset-items")
def list_apify_dataset_imports(
    campaign_id: int,
    request_id: int,
    limit: int = 100,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    if not 1 <= int(limit) <= 250:
        raise HTTPException(422, "Limit must be between 1 and 250.")
    request_record = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.id == request_id,
        CampaignApifyRunRequest.campaign_id == campaign_id,
    ))
    if request_record is None:
        raise HTTPException(404, "Actor run request not found.")
    records = list(db.scalars(
        select(CampaignApifyDatasetItem)
        .where(CampaignApifyDatasetItem.run_request_id == request_id)
        .order_by(CampaignApifyDatasetItem.created_at.desc())
        .limit(limit)
    ).all())
    return [{
        "id": item.id,
        "item_key": item.item_key,
        "normalized_dedupe_key": item.normalized_dedupe_key,
        "imported_lead_id": item.imported_lead_id,
        "import_status": item.import_status,
        "import_note": item.import_note,
        "payload": item.payload,
        "created_at": item.created_at,
    } for item in records]
