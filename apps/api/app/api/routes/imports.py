"""Lead import: preview a CSV / Excel / pasted / Google Sheets source, then commit into a campaign."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import User
from app.services.auth import get_current_user
from app.services.lead_import import ImportError_, commit_import, parse_source

router = APIRouter(prefix="/imports", tags=["imports"])


class PreviewIn(BaseModel):
    kind: str = Field(..., description="file | paste | gsheet")
    text: str | None = None
    content_base64: str | None = None
    filename: str | None = None
    url: str | None = None


class NewCampaignIn(BaseModel):
    name: str
    industry: str | None = None
    location: str | None = None


class CommitIn(BaseModel):
    campaign_id: int | None = None
    new_campaign: NewCampaignIn | None = None
    headers: list[str]
    rows: list[list[str]]
    mapping: dict[str, str]
    source_label: str = "Import"


@router.post("/preview")
def preview(payload: PreviewIn, _user: User = Depends(get_current_user)):
    try:
        return parse_source(kind=payload.kind, text=payload.text, content_base64=payload.content_base64,
                            filename=payload.filename, url=payload.url)
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/commit")
def commit(payload: CommitIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return commit_import(
            db, campaign_id=payload.campaign_id,
            new_campaign=payload.new_campaign.model_dump() if payload.new_campaign else None,
            headers=payload.headers, rows=payload.rows, mapping=payload.mapping, source_label=payload.source_label,
        )
    except ImportError_ as exc:
        raise HTTPException(422, str(exc)) from exc
