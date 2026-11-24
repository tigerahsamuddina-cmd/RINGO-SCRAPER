from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CampaignApifyActor,
    CampaignApifyExecutionPolicy,
    CampaignApifyRunRequest,
    CampaignApifySpendLedger,
)

MONEY_QUANTUM = Decimal("0.000001")


class ApifyAccountingError(RuntimeError):
    pass


def _money(value: object) -> Decimal:
    if isinstance(value, bool):
        raise ApifyAccountingError("Invalid monetary amount.")
    try:
        amount = Decimal(str(value)).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        raise ApifyAccountingError("Invalid monetary amount.")
    if not amount.is_finite() or amount < 0 or amount > Decimal("99999999.999999"):
        raise ApifyAccountingError("Monetary amount is outside the supported range.")
    return amount


def mark_apify_run_started(
    db: Session,
    request_id: int,
    apify_run_id: str,
) -> CampaignApifyRunRequest:
    """Link the provider run to a durable approval claim without losing charge traceability."""
    if not apify_run_id or len(apify_run_id) > 120:
        raise ApifyAccountingError("Invalid Apify run ID.")

    request = db.scalar(
        select(CampaignApifyRunRequest)
        .where(CampaignApifyRunRequest.id == request_id)
        .with_for_update()
    )
    if request is None:
        raise ApifyAccountingError("Run approval request not found.")

    if request.status == "RUNNING" and request.apify_run_id == apify_run_id:
        return request
    if request.status not in {"APPROVED_STAGED", "STARTING"}:
        raise ApifyAccountingError("Only an approved or durably claimed request can start.")
    if request.apify_run_id is not None:
        raise ApifyAccountingError("This approval is already linked to an Apify run.")

    policy = db.scalar(
        select(CampaignApifyExecutionPolicy)
        .where(CampaignApifyExecutionPolicy.campaign_id == request.campaign_id)
        .with_for_update()
    )
    if policy is None:
        raise ApifyAccountingError("Campaign execution policy not found.")
    # STARTING means Apify may already have accepted the HTTP request. Always
    # persist the returned run ID even if an owner disables execution or edits
    # the allowlist while that network request is in flight. The monitor will
    # immediately abort a run whose campaign/global switch is now disabled.
    if request.status != "STARTING":
        if not policy.execution_enabled:
            raise ApifyAccountingError("Apify execution is globally disabled for this campaign.")
        if request.actor_id not in (policy.allowed_actor_ids or []):
            raise ApifyAccountingError("The Actor is no longer allowlisted.")
        if request.pricing_model not in (policy.allowed_pricing_models or []):
            raise ApifyAccountingError("The Actor pricing model is no longer allowed.")
        if policy.free_only and request.pricing_model != "FREE":
            raise ApifyAccountingError("Free-only mode blocks this paid Actor.")
        actor = db.scalar(select(CampaignApifyActor).where(
            CampaignApifyActor.campaign_id == request.campaign_id,
            CampaignApifyActor.actor_id == request.actor_id,
        ))
        if actor is None or str(actor.pricing_model or "UNKNOWN").upper() != request.pricing_model:
            raise ApifyAccountingError("The Actor is no longer shortlisted or its pricing changed.")
    if request.status != "STARTING":
        if policy.max_cost_usd <= 0 or policy.campaign_budget_usd <= 0:
            raise ApifyAccountingError(
                "A positive total run-cost cap and campaign budget are required for every Actor, including FREE Actors."
            )
        if policy.spent_to_date_usd + policy.reserved_spend_usd > policy.campaign_budget_usd:
            raise ApifyAccountingError("Campaign budget is already exhausted or over-reserved.")
        if request.requested_cost_cap_usd <= 0 or request.requested_cost_cap_usd > policy.max_cost_usd:
            raise ApifyAccountingError("The approved total run-cost cap is no longer permitted by campaign policy.")

    if int(policy.reserved_run_count or 0) < 1:
        raise ApifyAccountingError("This approval no longer holds a concurrency reservation.")
    approved_cap = _money(request.requested_cost_cap_usd)
    request_reservation = _money(request.reserved_cost_usd or 0)
    if request_reservation <= 0 or request_reservation != approved_cap:
        raise ApifyAccountingError("This approval does not hold its complete total-cost reservation.")
    if _money(policy.reserved_spend_usd or 0) < request_reservation:
        raise ApifyAccountingError("This approval no longer holds its budget reservation.")

    request.status = "RUNNING"
    request.apify_run_id = apify_run_id
    request.started_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(request)
    return request


def settle_apify_run(
    db: Session,
    request_id: int,
    apify_run_id: str,
    actual_cost_usd: object,
    final_status: str,
    actor_email: str,
    finished_at: datetime | None = None,
) -> CampaignApifyRunRequest:
    """Reconcile the reserved amount against actual Apify cost exactly once."""
    if final_status not in {"SUCCEEDED", "FAILED"}:
        raise ApifyAccountingError("Unsupported terminal Actor run status.")
    actual = _money(actual_cost_usd)
    if not apify_run_id or len(apify_run_id) > 120:
        raise ApifyAccountingError("Invalid Apify run ID.")

    request = db.scalar(
        select(CampaignApifyRunRequest)
        .where(CampaignApifyRunRequest.id == request_id)
        .with_for_update()
    )
    if request is None:
        raise ApifyAccountingError("Run approval request not found.")

    charge_key = f"run:{request.id}:actual:{apify_run_id}"
    prior_charge = db.scalar(
        select(CampaignApifySpendLedger).where(
            CampaignApifySpendLedger.idempotency_key == charge_key
        )
    )
    if prior_charge is not None:
        if (
            request.apify_run_id == apify_run_id
            and Decimal(str(prior_charge.amount_usd)) == actual
            and request.status == final_status
        ):
            return request
        raise ApifyAccountingError("A different settlement already exists for this Actor run.")

    if request.status != "RUNNING" or request.apify_run_id != apify_run_id:
        raise ApifyAccountingError("Only the matching active Apify run can be settled.")

    policy = db.scalar(
        select(CampaignApifyExecutionPolicy)
        .where(CampaignApifyExecutionPolicy.campaign_id == request.campaign_id)
        .with_for_update()
    )
    if policy is None:
        raise ApifyAccountingError("Campaign execution policy not found.")

    reserved = _money(request.reserved_cost_usd or 0)
    current_reserved = _money(policy.reserved_spend_usd or 0)
    current_spent = _money(policy.spent_to_date_usd or 0)
    budget = _money(policy.campaign_budget_usd or 0)
    new_spent = current_spent + actual

    # The real charge is recorded even if Apify reports more than the estimate.
    # The overrun is surfaced instead of hiding or discarding provider-reported spend.
    policy.reserved_spend_usd = float(max(Decimal("0"), current_reserved - reserved))
    policy.reserved_run_count = max(0, int(policy.reserved_run_count or 0) - 1)
    policy.spent_to_date_usd = float(new_spent)

    db.add(CampaignApifySpendLedger(
        campaign_id=request.campaign_id,
        run_request_id=request.id,
        actor_id=request.actor_id,
        entry_type="RELEASE",
        amount_usd=reserved,
        idempotency_key=f"run:{request.id}:release:{apify_run_id}",
        apify_run_id=apify_run_id,
        note="Release of the approved reservation after provider run settlement.",
        created_by_email=actor_email,
    ))
    db.add(CampaignApifySpendLedger(
        campaign_id=request.campaign_id,
        run_request_id=request.id,
        actor_id=request.actor_id,
        entry_type="ACTUAL_CHARGE",
        amount_usd=actual,
        idempotency_key=charge_key,
        apify_run_id=apify_run_id,
        note="Actual cost reported by Apify for this run.",
        created_by_email=actor_email,
    ))

    request.actual_cost_usd = actual
    request.reserved_cost_usd = Decimal("0")
    request.status = final_status
    request.budget_overrun = (
        actual > _money(request.requested_cost_cap_usd or 0)
        or new_spent + _money(policy.reserved_spend_usd) > budget
    )
    request.finished_at = finished_at or datetime.now(timezone.utc)
    db.commit()
    db.refresh(request)
    return request
