from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models import Campaign, DiscoveryJob, Lead
from app.schemas.entities import DashboardSummary, JobRead
from app.services.auth import get_current_user
from app.services.enrichment import filter_business_emails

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
    email_rows = db.scalars(select(Lead.emails)).all()
    with_email = sum(1 for emails in email_rows if filter_business_emails(emails or []))
    with_phone = db.scalar(select(func.count()).select_from(Lead).where(func.json_array_length(Lead.phones) > 0)) or 0
    recent_jobs = db.scalars(select(DiscoveryJob).order_by(DiscoveryJob.created_at.desc()).limit(8)).all()
    return DashboardSummary(
        campaigns=campaigns, leads=leads, qualified=qualified,
        needs_review=needs_review, with_email=with_email, with_phone=with_phone,
        recent_jobs=[JobRead.model_validate(job) for job in recent_jobs],
    )
