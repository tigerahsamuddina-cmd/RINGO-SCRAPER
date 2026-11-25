"""RINGO CRM sync API — manual buttons only ("Send to CRM", "Sync from CRM")."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import CrmLink, Lead, User
from app.services import crm_sync as svc
from app.services.auth import get_current_user

router = APIRouter(prefix="/crm", tags=["crm"])


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(422, str(exc))


class PushIn(BaseModel):
    client_id: str = Field(min_length=1, max_length=64)
    client_name: str | None = Field(default=None, max_length=200)
    assigned_to: str | None = Field(default=None, max_length=64)
    lead_ids: list[int] | None = None
    campaign_id: int | None = None


class PushReplyIn(BaseModel):
    message_id: int
    client_id: str | None = Field(default=None, max_length=64)
    client_name: str | None = Field(default=None, max_length=200)
    assigned_to: str | None = Field(default=None, max_length=64)


@router.get("/status")
def status(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return svc.overview(db)


@router.get("/options")
def options(_user: User = Depends(get_current_user)):
    try:
        return svc.options()
    except svc.CrmError as exc:
        raise _fail(exc)


@router.post("/push")
def push(payload: PushIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    if not payload.lead_ids and payload.campaign_id is None:
        raise HTTPException(422, "Choose leads or a campaign to send")
    try:
        return svc.push(db, client_id=payload.client_id, client_name=payload.client_name,
                        assigned_to=payload.assigned_to, lead_ids=payload.lead_ids, campaign_id=payload.campaign_id)
    except svc.CrmError as exc:
        raise _fail(exc)


@router.post("/push-reply")
def push_reply(payload: PushReplyIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.push_reply(db, message_id=payload.message_id, client_id=payload.client_id,
                              client_name=payload.client_name, assigned_to=payload.assigned_to)
    except svc.CrmError as exc:
        raise _fail(exc)


@router.post("/pull")
def pull(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.pull(db)
    except svc.CrmError as exc:
        raise _fail(exc)


@router.get("/links")
def links(campaign_id: int | None = None, lead_id: int | None = None, db: Session = Depends(get_db),
          _user: User = Depends(get_current_user)):
    query = select(CrmLink)
    if lead_id is not None:
        query = query.where(CrmLink.lead_id == lead_id)
    elif campaign_id is not None:
        query = query.join(Lead, Lead.id == CrmLink.lead_id).where(Lead.campaign_id == campaign_id)
    return [svc.link_dict(link) for link in db.scalars(query.order_by(CrmLink.id).limit(5000)).all()]
