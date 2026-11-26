"""RINGO Autopilot API: missions, approvals, replies, decisions, meetings, calendars and the Cal.com webhook."""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models import (
    AutopilotDecision,
    AutopilotMeeting,
    AutopilotMission,
    AutopilotReply,
    CalendarConnection,
    User,
)
from app.services import autopilot as svc
from app.services import calendars as cal
from app.services import mail_providers as mp
from app.services.ai import ai_available
from app.services.auth import get_current_user

router = APIRouter(prefix="/autopilot", tags=["autopilot"])


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


def _mission(db: Session, mission_id: int) -> AutopilotMission:
    mission = db.get(AutopilotMission, mission_id)
    if mission is None:
        raise HTTPException(404, "Mission not found")
    return mission


# ------------------------------------------------------------------ status / planning

@router.get("/status")
def status(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    from app.services import crm_sync

    boxes = svc.active_mailboxes(db)
    return {
        "enabled": settings.autopilot_enabled, "ai_available": ai_available(),
        "mailboxes": [{"id": b.id, "email": b.email, "daily_limit": b.daily_limit, "provider": b.provider}
                      for b in boxes],
        "crm_configured": crm_sync.configured(), "calendars": cal.status(db),
    }


class PlanIn(BaseModel):
    goal: str = Field(min_length=3, max_length=600)


@router.post("/plan")
def plan(payload: PlanIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.plan_from_goal(db, payload.goal)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


class MathIn(BaseModel):
    plan: dict = Field(default_factory=dict)
    target_meetings: int = Field(default=10, ge=1, le=200)
    deadline: str | None = None


@router.post("/math")
def math(payload: MathIn, _user: User = Depends(get_current_user)):
    return svc.compute_math(payload.plan, payload.target_meetings, payload.deadline)


# ------------------------------------------------------------------ missions

class MissionIn(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    goal_text: str | None = Field(default=None, max_length=1000)
    target_meetings: int | None = Field(default=None, ge=1, le=200)
    deadline: str | None = None
    plan: dict | None = None
    launch: bool = False


@router.get("/missions")
def missions(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    rows = db.scalars(select(AutopilotMission).order_by(AutopilotMission.id.desc())).all()
    return [svc.mission_dict(db, m) for m in rows]


@router.post("/missions", status_code=201)
def create(payload: MissionIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        mission = svc.create_mission(db, payload.model_dump(), user_email=getattr(user, "email", None))
        if payload.launch:
            svc.launch(db, mission)
        db.refresh(mission)
        return svc.mission_dict(db, mission, full=True)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


@router.get("/missions/{mission_id}")
def get_mission(mission_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    mission = _mission(db, mission_id)
    out = svc.mission_dict(db, mission, full=True)
    out["running_now"] = svc.is_running(mission.id)
    return out


@router.put("/missions/{mission_id}")
def update(mission_id: int, payload: MissionIn, db: Session = Depends(get_db),
           _user: User = Depends(get_current_user)):
    mission = _mission(db, mission_id)
    try:
        svc.update_mission(db, mission, payload.model_dump(exclude_unset=True, exclude={"launch"}))
        return svc.mission_dict(db, mission, full=True)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


@router.delete("/missions/{mission_id}", status_code=204)
def delete(mission_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    mission = _mission(db, mission_id)
    if mission.status in ("running", "paused"):
        raise HTTPException(422, "Stop the mission before deleting it.")
    db.delete(mission)
    db.commit()


class AngleIn(BaseModel):
    paused: bool


@router.post("/missions/{mission_id}/angles/{key}")
def angle(mission_id: int, key: str, payload: AngleIn, db: Session = Depends(get_db),
          _user: User = Depends(get_current_user)):
    try:
        return svc.mission_dict(db, svc.set_angle_paused(db, _mission(db, mission_id), key, payload.paused), full=True)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


# ------------------------------------------------------------------ approvals

@router.get("/missions/{mission_id}/approvals")
def approvals(mission_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return svc.approvals(db, _mission(db, mission_id))


class IdsIn(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=500)


@router.post("/missions/{mission_id}/approve")
def approve(mission_id: int, payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.approve(db, _mission(db, mission_id), payload.ids)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


@router.post("/missions/{mission_id}/reject")
def reject(mission_id: int, payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return svc.reject_batch(db, _mission(db, mission_id), payload.ids or None)


# ------------------------------------------------------------------ replies

class ReplyIn(BaseModel):
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=6000)


def _reply(db: Session, reply_id: int) -> AutopilotReply:
    reply = db.get(AutopilotReply, reply_id)
    if reply is None:
        raise HTTPException(404, "Reply not found")
    return reply


@router.post("/replies/{reply_id}/send")
def send_reply(reply_id: int, payload: ReplyIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.send_reply(db, _reply(db, reply_id), payload.subject, payload.body)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


@router.post("/replies/{reply_id}/dismiss")
def dismiss_reply(reply_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    svc.dismiss_reply(db, _reply(db, reply_id))
    return {"ok": True}


class MeetingIn(BaseModel):
    start: str
    duration: int | None = Field(default=None, ge=10, le=120)


@router.post("/replies/{reply_id}/meeting")
def book_from_reply(reply_id: int, payload: MeetingIn, db: Session = Depends(get_db),
                    _user: User = Depends(get_current_user)):
    when = cal._parse_dt(payload.start)
    if when is None:
        raise HTTPException(422, "Pick a valid date and time.")
    try:
        result = svc.confirm_meeting(db, _reply(db, reply_id), when, duration=payload.duration)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc
    for decision in db.scalars(select(AutopilotDecision).where(AutopilotDecision.kind == "confirm_meeting",
                                                               AutopilotDecision.status == "pending")).all():
        if int((decision.payload or {}).get("reply_id") or 0) == reply_id:
            decision.status = "accepted"
    db.commit()
    return result


@router.get("/slots")
def slots(tz: str = "America/New_York", duration: int = 30, db: Session = Depends(get_db),
          _user: User = Depends(get_current_user)):
    found, sources = cal.free_slots(db, tz=tz, count=3, duration=max(10, min(duration, 120)))
    return {"slots": [{"start": s.isoformat(), "label": cal.format_slot(s, tz)} for s in found], "sources": sources}


# ------------------------------------------------------------------ decisions

class DecisionIn(BaseModel):
    accept: bool
    start: str | None = None


@router.post("/decisions/{decision_id}")
def decide(decision_id: int, payload: DecisionIn, db: Session = Depends(get_db),
           _user: User = Depends(get_current_user)):
    decision = db.get(AutopilotDecision, decision_id)
    if decision is None:
        raise HTTPException(404, "Decision not found")
    try:
        return svc.resolve_decision(db, decision, payload.accept, start=payload.start)
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


# ------------------------------------------------------------------ meetings

@router.get("/meetings")
def meetings(mission_id: int | None = None, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    query = select(AutopilotMeeting).order_by(AutopilotMeeting.start_at.desc().nullslast(), AutopilotMeeting.id.desc())
    if mission_id:
        query = query.where(AutopilotMeeting.mission_id == mission_id)
    return [svc.meeting_dict(m) for m in db.scalars(query.limit(200)).all()]


class MeetingStatusIn(BaseModel):
    status: str


@router.post("/meetings/{meeting_id}")
def meeting_status(meeting_id: int, payload: MeetingStatusIn, db: Session = Depends(get_db),
                   _user: User = Depends(get_current_user)):
    meeting = db.get(AutopilotMeeting, meeting_id)
    if meeting is None:
        raise HTTPException(404, "Meeting not found")
    try:
        return svc.meeting_dict(svc.set_meeting_status(db, meeting, payload.status))
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc


# ------------------------------------------------------------------ calendars

@router.get("/calendar/status")
def calendar_status(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return cal.status(db)


@router.post("/calendar/{provider}/start")
def calendar_start(provider: str, user: User = Depends(get_current_user)):
    if provider not in cal.PROVIDERS:
        raise HTTPException(404, "Unknown calendar")
    try:
        if not mp.secret_ready():
            raise cal.CalendarError("Add RINGO_SECRET_KEY (any long random text) in Railway → ringo-api → Variables first.")
        return {"url": cal.oauth_url(provider, mp.make_state(f"cal-{provider}", int(user.id)))}
    except cal.CalendarError as exc:
        raise _fail(exc) from exc


@router.get("/calendar/{provider}/callback")
def calendar_callback(provider: str, request: Request, db: Session = Depends(get_db)):
    base = mp.public_url()
    params = dict(request.query_params)
    if provider not in cal.PROVIDERS:
        raise HTTPException(404, "Unknown calendar")
    if params.get("error"):
        reason = params.get("error_description") or params.get("error")
        return RedirectResponse(f"{base}/?view=autopilot&calendar_error={quote(str(reason)[:200])}", status_code=302)
    try:
        mp.read_state(params.get("state", ""), f"cal-{provider}")
        email, creds, extra = cal.exchange_code(provider, params.get("code", ""), params)
        cal.save_connection(db, provider, email, creds, extra)
    except (cal.CalendarError, mp.MailboxError) as exc:
        return RedirectResponse(f"{base}/?view=autopilot&calendar_error={quote(str(exc)[:240])}", status_code=302)
    return RedirectResponse(f"{base}/?view=autopilot&calendar_connected={quote(cal.LABELS[provider])}", status_code=302)


@router.delete("/calendar/{provider}", status_code=204)
def calendar_disconnect(provider: str, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    conn = db.scalar(select(CalendarConnection).where(CalendarConnection.provider == provider))
    if conn:
        db.delete(conn)
        db.commit()


# ------------------------------------------------------------------ Cal.com webhook (no login: signed)

@router.post("/calcom/webhook")
async def calcom_webhook(request: Request, db: Session = Depends(get_db)) -> Any:
    secret = settings.calcom_webhook_secret
    if not secret:
        raise HTTPException(503, "Add CALCOM_WEBHOOK_SECRET in Railway first.")
    raw = await request.body()
    signature = request.headers.get("x-cal-signature-256", "")
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(signature.lower().removeprefix("sha256="), expected):
        raise HTTPException(401, "Bad signature")
    try:
        payload = json.loads(raw.decode() or "{}")
    except ValueError as exc:
        raise HTTPException(400, "Invalid JSON") from exc
    return svc.calcom_booking(db, payload if isinstance(payload, dict) else {})


# Registered last so /approve and /reject above win the route match.
@router.post("/missions/{mission_id}/{action}")
def action(mission_id: int, action: str, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    mission = _mission(db, mission_id)
    try:
        if action == "launch":
            svc.launch(db, mission)
        elif action in ("pause", "resume", "stop"):
            svc.set_status(db, mission, {"pause": "paused", "resume": "running", "stop": "stopped"}[action])
        elif action == "run":
            if mission.status != "running":
                raise svc.AutopilotError("Resume the mission first.")
            if not svc.start_day_run(mission.id, force=True):
                raise svc.AutopilotError("Autopilot is already working on this mission.")
        else:
            raise HTTPException(404, "Unknown action")
    except svc.AutopilotError as exc:
        raise _fail(exc) from exc
    db.refresh(mission)
    out = svc.mission_dict(db, mission, full=True)
    out["running_now"] = svc.is_running(mission.id)
    return out
