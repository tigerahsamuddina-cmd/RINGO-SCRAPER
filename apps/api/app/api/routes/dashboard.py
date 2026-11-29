from __future__ import annotations

from time import monotonic

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models import Campaign, DiscoveryJob, Lead
from app.schemas.entities import DashboardSummary, JobRead
from app.services.auth import get_current_user
from app.services.enrichment import filter_business_emails

_EMAIL_CACHE: dict[str, float | int] = {"leads": -1, "value": 0, "at": 0.0}
_EMAIL_CACHE_SECONDS = 120


def _with_email(db: Session, leads: int) -> int:
    """Counting usable emails means reading every lead; reuse the answer while the lead count is unchanged."""
    now = monotonic()
    if _EMAIL_CACHE["leads"] == leads and now - float(_EMAIL_CACHE["at"]) < _EMAIL_CACHE_SECONDS:
        return int(_EMAIL_CACHE["value"])
    email_rows = db.scalars(select(Lead.emails)).all()
    value = sum(1 for emails in email_rows if filter_business_emails(emails or []))
    _EMAIL_CACHE.update({"leads": leads, "value": value, "at": now})
    return value


router = APIRouter(
    prefix="/dashboard",
    tags=["dashboard"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/summary", response_model=DashboardSummary)
def get_summary(db: Session = Depends(get_db)):
    campaigns = db.scalar(select(func.count()).select_from(Campaign)) or 0
    leads = db.scalar(select(func.count()).select_from(Lead)) or 0
    qualified = db.scalar(select(func.count()).select_from(Lead).where(Lead.status == "qualified")) or 0
    needs_review = db.scalar(select(func.count()).select_from(Lead).where(Lead.status == "needs_review")) or 0
    with_email = _with_email(db, leads)
    with_phone = db.scalar(select(func.count()).select_from(Lead).where(func.json_array_length(Lead.phones) > 0)) or 0
    recent_jobs = db.scalars(select(DiscoveryJob).order_by(DiscoveryJob.created_at.desc()).limit(8)).all()
    return DashboardSummary(
        campaigns=campaigns, leads=leads, qualified=qualified,
        needs_review=needs_review, with_email=with_email, with_phone=with_phone,
        recent_jobs=[JobRead.model_validate(job) for job in recent_jobs],
    )
