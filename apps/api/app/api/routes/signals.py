"""Signals: client profiles + buying signals found on the live web."""
from __future__ import annotations

from typing import Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import SessionLocal, get_db
from app.models import Campaign, ClientProfile, Signal, User
from app.services import signals as svc
from app.services.ai import AIUnavailableError
from app.services.auth import get_current_user
from app.services.web_search import WebSearchError, search_web, web_search_status

router = APIRouter(prefix="/signals", tags=["signals"])


class ClientIn(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    website: str | None = Field(default=None, max_length=500)
    offer: str | None = Field(default=None, max_length=3000)
    icp: str | None = Field(default=None, max_length=3000)
    signal_types: list[str] | str | None = None
    keywords: list[str] | str | None = None
    locations: list[str] | str | None = None
    notes: str | None = Field(default=None, max_length=3000)


class DraftIn(BaseModel):
    website: str = Field(min_length=3, max_length=500)


class HuntIn(BaseModel):
    client_id: int | None = None
    signal_types: list[str] | None = None
    location: str | None = Field(default=None, max_length=120)
    focus: str | None = Field(default=None, max_length=200)
    days: int = Field(default=30, ge=1, le=365)
    limit: int = Field(default=15, ge=1, le=30)


class CheckIn(BaseModel):
    company: str | None = Field(default=None, max_length=200)
    website: str | None = Field(default=None, max_length=500)
    client_id: int | None = None
    save: bool = True


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=380)
    news: bool = False
    days: int | None = Field(default=None, ge=1, le=365)


class StatusIn(BaseModel):
    status: Literal["new", "saved", "dismissed", "added"]


class AddToCampaignIn(BaseModel):
    signal_ids: list[int] = Field(min_length=1, max_length=100)
    campaign_id: int


class ScanIn(BaseModel):
    campaign_id: int
    limit: int = Field(default=15, ge=1, le=40)
    client_id: int | None = None
    include_news: bool = False


def _client_or_404(db: Session, client_id: int) -> ClientProfile:
    client = db.get(ClientProfile, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


@router.get("/meta")
def signals_meta(_user: User = Depends(get_current_user)):
    return {
        "types": [{"id": key, **meta} for key, meta in svc.SIGNAL_TYPES.items()],
        "hunt_types": svc.HUNT_TYPES,
        "web_search": web_search_status(),
    }


@router.get("/clients")
def get_clients(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    counts = svc.signal_counts(db)
    return [svc.client_dict(client, counts) for client in svc.list_clients(db)]


@router.post("/clients", status_code=201)
def post_client(payload: ClientIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        client = svc.create_client(db, payload.model_dump())
    except svc.SignalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return svc.client_dict(client)


@router.put("/clients/{client_id}")
def put_client(client_id: int, payload: ClientIn, db: Session = Depends(get_db),
               _user: User = Depends(get_current_user)):
    client = _client_or_404(db, client_id)
    try:
        svc.apply_client_fields(client, payload.model_dump(exclude_unset=True))
    except svc.SignalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    db.refresh(client)
    return svc.client_dict(client, svc.signal_counts(db))


@router.delete("/clients/{client_id}", status_code=204)
def delete_client(client_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    client = _client_or_404(db, client_id)
    if client.is_self:
        raise HTTPException(status_code=422, detail="Your own company profile can be edited but not deleted")
    db.query(Signal).filter(Signal.client_id == client.id).delete(synchronize_session=False)
    db.delete(client)
    db.commit()


@router.post("/clients/draft")
def draft_client(payload: DraftIn, _user: User = Depends(get_current_user)):
    try:
        return svc.draft_client_from_website(payload.website)
    except svc.SignalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AIUnavailableError as exc:
        raise HTTPException(status_code=503, detail=f"Free AI is busy: {str(exc)[:200]}") from exc


@router.post("/hunt")
def hunt(payload: HuntIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    client = _client_or_404(db, payload.client_id) if payload.client_id else svc.ensure_self_profile(db)
    try:
        return svc.hunt_signals(db, client, signal_types=payload.signal_types, location=payload.location,
                                focus=payload.focus, days=payload.days, limit=payload.limit)
    except svc.SignalError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except AIUnavailableError as exc:
        raise HTTPException(status_code=503, detail=f"Free AI is busy: {str(exc)[:200]}") from exc


@router.post("/check-company")
def check(payload: CheckIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        result = svc.check_company(payload.company, payload.website)
    except svc.SignalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    client = _client_or_404(db, payload.client_id) if payload.client_id else svc.ensure_self_profile(db)
    saved = svc.save_signals(db, client.id, result["signals"], found_by="company_check") if payload.save else []
    names = {client.id: client.name}
    return {**result, "saved": [svc.signal_dict(s, names) for s in saved]}


@router.post("/search")
def raw_search(payload: SearchIn, _user: User = Depends(get_current_user)):
    try:
        return search_web(payload.query, news=payload.news, days=payload.days, max_results=10)
    except (WebSearchError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("")
def get_signals(client_id: int | None = None, status: str | None = None, signal_type: str | None = None,
                campaign_id: int | None = None, limit: int = 150, db: Session = Depends(get_db),
                _user: User = Depends(get_current_user)):
    rows = svc.list_signals(db, client_id=client_id, status=status, signal_type=signal_type,
                            campaign_id=campaign_id, limit=limit)
    names = {c.id: c.name for c in db.query(ClientProfile).all()}
    return [svc.signal_dict(s, names) for s in rows]


@router.patch("/{signal_id}")
def patch_signal(signal_id: int, payload: StatusIn, db: Session = Depends(get_db),
                 _user: User = Depends(get_current_user)):
    signal = db.get(Signal, signal_id)
    if not signal:
        raise HTTPException(status_code=404, detail="Signal not found")
    signal.status = payload.status
    db.commit()
    return svc.signal_dict(signal)


@router.post("/add-to-campaign")
def add_to_campaign(payload: AddToCampaignIn, db: Session = Depends(get_db),
                    _user: User = Depends(get_current_user)):
    campaign = db.get(Campaign, payload.campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return svc.add_signals_to_campaign(db, payload.signal_ids, campaign)


@router.post("/scan-campaign", status_code=202)
def scan_campaign(payload: ScanIn, background: BackgroundTasks, db: Session = Depends(get_db),
                  _user: User = Depends(get_current_user)):
    if not db.get(Campaign, payload.campaign_id):
        raise HTTPException(status_code=404, detail="Campaign not found")
    client_id = payload.client_id or svc.ensure_self_profile(db).id
    background.add_task(svc.scan_campaign_leads, SessionLocal, payload.campaign_id, payload.limit, client_id,
                        payload.include_news)
    return {"started": True, "campaign_id": payload.campaign_id, "limit": payload.limit}
