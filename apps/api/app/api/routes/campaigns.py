from __future__ import annotations

import csv
import io
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.db.session import get_db, SessionLocal
from app.models import Campaign, DiscoveryJob, Lead
from app.schemas.entities import CampaignCreate, CampaignRead, DiscoveryRequest, JobRead, LeadRead
from app.services.discovery import run_discovery_job
from app.services.auth import get_current_user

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
        query = query.where(Lead.emails != [])
    if has_phone is True:
        query = query.where(Lead.phones != [])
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
