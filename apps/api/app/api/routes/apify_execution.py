from __future__ import annotations

from typing import Literal

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import (
    Campaign,
    CampaignApifyActor,
    CampaignApifyDatasetItem,
    CampaignApifyExecutionPolicy,
    CampaignApifyRunRequest,
    CampaignApifySpendLedger,
    ApifyWorkerHeartbeat,
    User,
)
from app.schemas.entities import ApifyRunRequestRead
from app.services.apify_execution import import_run_dataset, wake_embedded_worker
from app.services.auth import get_current_user, require_owner
from app.services.providers.apify import ApifyProvider, ApifyProviderError, apify_http_status

SUPPORTED_PRICING = {"FREE", "PRICE_PER_DATASET_ITEM", "PAY_PER_EVENT"}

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
            "Actor runs are switched off for this deployment. Set APIFY_EXECUTION_MASTER_SWITCH=true on the API service and redeploy."
            if not settings.apify_execution_master_switch else
            "Ready. Press Run now on a saved Actor; Apify stops at the spend cap you set."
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
            raise HTTPException(409, "The Apify worker is not running yet. Redeploy the API service; it starts automatically with the server.")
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
        status = apify_http_status(exc)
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
    if request_record.status not in {"SUCCEEDED", "FAILED"} or not request_record.apify_run_id:
        raise HTTPException(409, "Only a finished Actor run can import its dataset.")
    try:
        run_info = ApifyProvider().actor_run_info(request_record.apify_run_id)
        if run_info["actor_id"] != request_record.actor_id:
            raise HTTPException(409, "The tracked run Actor does not match the approved Actor.")
        if run_info["status"] not in {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"} or not run_info.get("dataset_id"):
            raise HTTPException(409, "This run has no finished, accessible dataset yet.")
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
        status = apify_http_status(exc)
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


class ApifyQuickRun(BaseModel):
    """One owner action = save inputs + approve + reserve + queue. Budgets and caps still apply."""

    input_config: dict = Field(default_factory=dict)
    max_cost_usd: float = Field(gt=0, le=250)
    max_result_items: int = Field(default=100, ge=1, le=10000)
    max_runtime_seconds: int = Field(default=600, ge=60, le=3600)
    # Most browser-based scrapers (Google Maps etc.) are built for 4 GB; 1 GB starves them.
    memory_mb: Literal[1024, 2048, 4096, 8192] = 4096
    campaign_budget_usd: float | None = Field(default=None, gt=0, le=10000)
    idempotency_key: str = Field(min_length=16, max_length=100)


def _worker_ready(db: Session) -> str | None:
    """Return a plain-English blocker, or None when a worker can dispatch right now."""
    if not settings.apify_api_token:
        return "Apify is not connected. Add APIFY_API_TOKEN to the API service on Railway, then redeploy."
    if not settings.apify_execution_master_switch:
        return "Actor runs are switched off. Set APIFY_EXECUTION_MASTER_SWITCH=true on the API service on Railway, then redeploy."
    heartbeat = db.get(ApifyWorkerHeartbeat, 1)
    last_seen = heartbeat.last_seen_at if heartbeat else None
    if last_seen is not None and last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    if last_seen is None or datetime.now(timezone.utc) - last_seen > timedelta(seconds=45):
        return "The Apify worker is not running yet. Redeploy the API service; it starts automatically with the server."
    if not heartbeat.execution_enabled or not heartbeat.api_token_configured:
        return "The Apify worker is online but its own switch or token is missing."
    return None


@router.post(
    "/{campaign_id}/apify-actors/{actor_id}/run",
    response_model=ApifyRunRequestRead,
    status_code=201,
)
def quick_run_apify_actor(
    campaign_id: int,
    actor_id: str,
    payload: ApifyQuickRun,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
):
    """Owner 'Run now': validates inputs, reserves the spend cap and queues the run for the worker.

    The worker starts it within seconds, sends Apify the cost/item/time limits, aborts it if
    it overruns, then imports the dataset into campaign leads and records the real charge.
    """
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found.")
    existing = db.scalar(select(CampaignApifyRunRequest).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.idempotency_key == payload.idempotency_key,
    ))
    if existing is not None:
        if existing.actor_id == actor_id:
            return existing
        raise HTTPException(409, "This run key was already used for another Actor.")

    blocker = _worker_ready(db)
    if blocker:
        raise HTTPException(409, blocker)

    actor = db.scalar(select(CampaignApifyActor).where(
        CampaignApifyActor.campaign_id == campaign_id,
        CampaignApifyActor.actor_id == actor_id,
    ))
    if actor is None:
        raise HTTPException(404, "Save this Actor to the campaign first.")
    pricing_model = str(actor.pricing_model or "UNKNOWN").upper()
    if pricing_model not in SUPPORTED_PRICING:
        raise HTTPException(
            422,
            "RINGO can only run Actors priced as free, per result or per event. Monthly-rental Actors must be rented in Apify first.",
        )

    try:
        serialized = json.dumps(payload.input_config, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "Actor input must be valid JSON.") from exc
    if len(serialized.encode("utf-8")) > 65_536:
        raise HTTPException(413, "Actor input cannot exceed 64 KB.")

    if actor.input_schema_fetched_at is None:
        try:
            actor.input_schema = ApifyProvider().actor_input_schema(actor_id)
            actor.input_schema_fetched_at = datetime.now(timezone.utc).isoformat()
        except ApifyProviderError:
            pass
    if isinstance(actor.input_schema, dict):
        from app.api.routes.campaigns import _actor_config_errors

        errors = _actor_config_errors(payload.input_config, actor.input_schema)
        if errors:
            raise HTTPException(422, "Some Actor inputs need fixing: " + "; ".join(str(e) for e in errors[:5]))

    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ).with_for_update())
    if policy is None:
        policy = CampaignApifyExecutionPolicy(
            campaign_id=campaign_id,
            updated_by_email=owner.email,
            free_only=True,
            max_cost_usd=0.0,
            campaign_budget_usd=0.0,
            spent_to_date_usd=0.0,
            reserved_spend_usd=0.0,
            reserved_run_count=0,
            max_concurrent_runs=1,
            max_runtime_seconds=300,
            max_memory_mb=1024,
            max_result_items=1000,
            allowed_actor_ids=[],
            allowed_pricing_models=["FREE"],
            execution_enabled=False,
        )
        db.add(policy)
        db.flush()

    cost = round(float(payload.max_cost_usd), 4)
    committed = float(policy.spent_to_date_usd or 0) + float(policy.reserved_spend_usd or 0)
    if payload.campaign_budget_usd is not None:
        if payload.campaign_budget_usd < committed + cost:
            raise HTTPException(
                422,
                f"Campaign Apify budget must be at least ${committed + cost:.2f} (already spent or reserved ${committed:.2f} + this run ${cost:.2f}).",
            )
        policy.campaign_budget_usd = float(payload.campaign_budget_usd)
    elif float(policy.campaign_budget_usd or 0) < committed + cost:
        left = max(0.0, float(policy.campaign_budget_usd or 0) - committed)
        raise HTTPException(
            409,
            f"Only ${left:.2f} of this campaign's Apify budget is left. Raise the campaign budget or lower the max spend.",
        )
    if int(policy.reserved_run_count or 0) >= int(policy.max_concurrent_runs or 1):
        raise HTTPException(409, "Another Actor run is still active in this campaign. Wait for it to finish, then run again.")

    active = int(db.scalar(select(func.count(CampaignApifyRunRequest.id)).where(
        CampaignApifyRunRequest.campaign_id == campaign_id,
        CampaignApifyRunRequest.status.in_(["APPROVED_STAGED", "STARTING", "RUNNING"]),
    )) or 0)
    # Policy limits are read by the worker at start time; never shrink them under an active run.
    if active:
        policy.max_runtime_seconds = max(int(policy.max_runtime_seconds or 0), payload.max_runtime_seconds)
        policy.max_result_items = max(int(policy.max_result_items or 0), payload.max_result_items)
        policy.max_memory_mb = max(int(policy.max_memory_mb or 0), payload.memory_mb)
    else:
        policy.max_runtime_seconds = payload.max_runtime_seconds
        policy.max_result_items = payload.max_result_items
        policy.max_memory_mb = payload.memory_mb
    policy.max_cost_usd = max(float(policy.max_cost_usd or 0), cost)
    if policy.max_cost_usd > policy.campaign_budget_usd:
        policy.max_cost_usd = cost
    policy.allowed_actor_ids = sorted(set(policy.allowed_actor_ids or []) | {actor_id})
    policy.allowed_pricing_models = sorted(set(policy.allowed_pricing_models or []) | {pricing_model})
    if pricing_model != "FREE":
        policy.free_only = False
    policy.execution_enabled = True
    policy.reserved_spend_usd = float(policy.reserved_spend_usd or 0) + cost
    policy.reserved_run_count = int(policy.reserved_run_count or 0) + 1
    policy.updated_by_email = owner.email
    policy.updated_at = datetime.now(timezone.utc)

    actor.input_config = payload.input_config
    actor.updated_at = datetime.now(timezone.utc)
    now = datetime.now(timezone.utc)
    request_record = CampaignApifyRunRequest(
        campaign_id=campaign_id,
        actor_id=actor.actor_id,
        actor_title=actor.title,
        pricing_model=pricing_model,
        input_config=payload.input_config,
        request_note=f"Run now: up to {payload.max_result_items} results, ${cost:.2f} max spend.",
        idempotency_key=payload.idempotency_key,
        status="APPROVED_STAGED",
        requested_cost_cap_usd=cost,
        reserved_cost_usd=cost,
        requested_by_email=owner.email,
        approved_by_email=owner.email,
        reviewed_by_email=owner.email,
        approval_note="Owner pressed Run now.",
        approved_at=now,
    )
    db.add(request_record)
    db.flush()
    db.add(CampaignApifySpendLedger(
        campaign_id=campaign_id,
        run_request_id=request_record.id,
        actor_id=actor.actor_id,
        entry_type="RESERVE",
        amount_usd=cost,
        idempotency_key=f"run:{request_record.id}:reserve",
        note="Run now reservation (released or settled to the real charge when the run ends).",
        created_by_email=owner.email,
    ))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Could not queue this run safely. Please try again.") from exc
    db.refresh(request_record)
    wake_embedded_worker()
    return request_record


@router.get("/{campaign_id}/apify-ready")
def apify_run_readiness(campaign_id: int, db: Session = Depends(get_db)):
    """Tiny status for the Run button: can a run start right now, and how much budget is left."""
    if db.get(Campaign, campaign_id) is None:
        raise HTTPException(404, "Campaign not found.")
    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == campaign_id
    ))
    budget = float(policy.campaign_budget_usd or 0) if policy else 0.0
    committed = (float(policy.spent_to_date_usd or 0) + float(policy.reserved_spend_usd or 0)) if policy else 0.0
    blocker = _worker_ready(db)
    return {
        "ready": blocker is None,
        "blocker": blocker,
        "campaign_budget_usd": budget,
        "spent_usd": float(policy.spent_to_date_usd or 0) if policy else 0.0,
        "reserved_usd": float(policy.reserved_spend_usd or 0) if policy else 0.0,
        "budget_left_usd": max(0.0, budget - committed),
        "active_runs": int(policy.reserved_run_count or 0) if policy else 0,
        "max_concurrent_runs": int(policy.max_concurrent_runs or 1) if policy else 1,
    }
