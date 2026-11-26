"""RINGO Autopilot: one goal sentence in, meetings out.

"Book 10 meetings with roofing companies in Miami for BrightPath by Dec 31" becomes a mission that every morning:

1. keeps the lead pipeline topped up (free discovery, AI analysis, signal scan, free owner finder),
2. writes the next batch of personal first emails across 3 angles (A/B test),
3. waits for a person to approve the batch (nothing is ever sent without approval),
4. sorts every reply with AI and drafts an answer with real free times from the connected calendar,
5. books meetings (Google Calendar + Meet / Zoom / Zoho, or Cal.com bookings) and logs them to the CRM,
6. asks before changing anything (angle mix, new areas): decisions are Yes/No cards.

Sending, reply checks and follow-up drafting reuse the outreach engine; this module only orchestrates.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import (
    AutopilotBatch,
    AutopilotDecision,
    AutopilotEvent,
    AutopilotMeeting,
    AutopilotMission,
    AutopilotReply,
    Campaign,
    ClientProfile,
    DiscoveryJob,
    Lead,
    Mailbox,
    OutreachMessage,
    OutreachSequence,
    Signal,
)
from app.services import calendars as cal
from app.services import mail_providers as mp
from app.services import outreach as ob
from app.services.ai import AIUnavailableError, ai_available, complete_json

log = logging.getLogger(__name__)

ANGLE_KEYS = ("A", "B", "C")
DEFAULT_RATES = {"qualify": 0.6, "owner": 0.75, "verify": 0.85, "reply": 0.05, "meeting": 0.02}
DEFAULT_TITLES = ["Owner", "Founder", "President", "CEO", "General Manager"]
TOPUP_DAYS = 4  # keep this many days of sending in the pipeline
SEND_WINDOW = (8, 11)  # prospect local time
POSITIVE = ("interested", "question", "meeting_time", "referral")


class AutopilotError(ValueError):
    """User-fixable Autopilot problem."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "America/New_York")
    except Exception:
        return ZoneInfo("America/New_York")


def _local_today(mission: AutopilotMission) -> date:
    return utcnow().astimezone(_zone((mission.plan or {}).get("prospect_tz"))).date()


def _event(db: Session, mission: AutopilotMission, kind: str, title: str, detail: str | None = None,
           data: dict | None = None) -> None:
    db.add(AutopilotEvent(mission_id=mission.id, kind=kind, title=title[:300], detail=(detail or None),
                          data=data or {}))
    db.commit()


# ============================================================== planning

PLAN_PROMPT = """You turn a sales goal into a campaign plan for RINGO, an outbound agency tool. RINGO finds local and
small/medium companies on public maps, finds owners' emails and sends short personal cold emails from the agency's inboxes.
Return JSON only:
{"name":"short mission name, e.g. Miami roofers","meetings":10,"industry":"Roofing contractors",
 "location":"Miami, FL","cities":["Miami"],"states":["FL"],"country":"United States",
 "keywords":["roofing","roofer"],"decision_maker_titles":["Owner","Founder","President","General Manager"],
 "client_name":"BrightPath Agency or null","deadline":"YYYY-MM-DD or null","prospect_timezone":"America/New_York",
 "offer":"one sentence of what the client sells, only if stated or obvious, else null",
 "angles":[{"name":"2-3 words","pitch":"one sentence: the hook idea for the first email"}]}
Rules:
- Exactly 3 angles, clearly different. They may ONLY rely on things RINGO can really know about a prospect:
  website speed / mobile problems or no website, hiring (job posts) and news signals, their city, industry, season,
  company size and common problems of that role. Never review counts, ratings, revenue or any invented fact.
- Resolve relative deadlines ("this month", "in 6 weeks", "Dec 31") from today's date. No year given = next such date.
- If no number of meetings is given use 10. Keep keywords to 2-5 search words for the business type."""

ANGLE_FALLBACK = [
    {"name": "Website gap", "pitch": "Point to a concrete website speed or mobile problem and what it costs them in calls."},
    {"name": "Growth signal", "pitch": "Tie the email to a hiring or news signal: more work needs a steadier flow of leads."},
    {"name": "Local market", "pitch": "Open with a common challenge for this business type in their city or season."},
]


def _clean_list(value: Any, limit: int, chars: int = 60) -> list[str]:
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        text = " ".join(str(item or "").split())[:chars]
        if text and text.casefold() not in {o.casefold() for o in out}:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _parse_deadline(value: Any, today: date) -> str | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return parsed.isoformat() if parsed > today else None


def _guess(goal: str) -> dict:
    """Rough plan when AI is unavailable. The user edits it anyway."""
    meetings = re.search(r"(\d{1,3})\s*(?:meetings?|calls?|appointments?|demos?)", goal, re.I)
    where = re.search(r"\bin\s+([A-Z][\w .'-]+?)(?:\s+for\s|\s+by\s|\s+this\s|\s+within\s|[.,]|$)", goal)
    who = re.search(r"\bwith\s+(.+?)\s+(?:in|near|around)\s", goal, re.I)
    client = re.search(r"\bfor\s+([A-Z][\w&.' -]+?)(?:\s+by\s|\s+this\s|\s+within\s|[.,]|$)", goal)
    industry = (who.group(1) if who else "").strip()
    industry = re.sub(r"^(?:the\s+)?(?:local\s+)?", "", industry, flags=re.I)
    location = (where.group(1).strip() if where else "United States")
    return {
        "name": f"{location.split(',')[0]} {industry}".strip() or "New mission",
        "meetings": int(meetings.group(1)) if meetings else 10,
        "industry": industry[:60].capitalize() if industry else "",
        "location": location[:120], "cities": [location.split(",")[0]] if where else [], "states": [],
        "country": "United States", "keywords": [industry.lower()[:40]] if industry else [],
        "decision_maker_titles": DEFAULT_TITLES[:4], "client_name": client.group(1).strip() if client else None,
        "deadline": None, "prospect_timezone": "America/New_York", "offer": None, "angles": ANGLE_FALLBACK,
    }


def _match_client(db: Session, name: str | None) -> ClientProfile | None:
    if name:
        wanted = name.strip().lower()
        clients = db.scalars(select(ClientProfile)).all()
        for client in clients:
            if client.name.strip().lower() == wanted:
                return client
        for client in clients:
            low = client.name.strip().lower()
            if wanted in low or low in wanted:
                return client
    return None


def active_mailboxes(db: Session) -> list[Mailbox]:
    return list(db.scalars(select(Mailbox).where(Mailbox.status == "active").order_by(Mailbox.id)).all())


def compute_math(plan: dict, target: int, deadline: str | None, today: date | None = None) -> dict:
    rates = {**DEFAULT_RATES, **(plan.get("rates") or {})}
    today = today or utcnow().date()
    contacts = math.ceil(target / max(rates["meeting"], 0.001))
    verified = contacts
    owners = math.ceil(verified / max(rates["verify"], 0.01))
    qualified = math.ceil(owners / max(rates["owner"], 0.01))
    found = math.ceil(qualified / max(rates["qualify"], 0.01))
    replies = round(contacts * rates["reply"])
    daily = max(1, int(plan.get("daily_cap") or 0) or 1)
    send_days = math.ceil(contacts / daily)
    finish = today
    left = send_days
    while left > 0:
        finish += timedelta(days=1)
        if finish.weekday() < 5:
            left -= 1
    follow_up_buffer = 8
    realistic = None
    buffer_days = None
    if deadline:
        try:
            end = date.fromisoformat(deadline)
            buffer_days = (end - finish).days
            realistic = buffer_days >= follow_up_buffer
        except ValueError:
            pass
    return {"found": found, "qualified": qualified, "owners": owners, "contacts": contacts, "replies": replies,
            "meetings": target, "daily_cap": daily, "send_days": send_days, "contacted_by": finish.isoformat(),
            "buffer_days": buffer_days, "realistic": realistic, "rates": rates}


def plan_from_goal(db: Session, goal: str) -> dict:
    goal = " ".join((goal or "").split())[:500]
    if len(goal) < 8:
        raise AutopilotError("Describe the goal in one sentence, e.g. 'Book 10 meetings with roofers in Miami'.")
    today = utcnow().date()
    data: dict = {}
    model = None
    warnings: list[str] = []
    if ai_available():
        try:
            raw, model = complete_json(PLAN_PROMPT, json.dumps({"today": today.isoformat(), "goal": goal}),
                                       max_tokens=1200)
            data = raw if isinstance(raw, dict) else {}
        except AIUnavailableError as exc:
            warnings.append(f"AI planner unavailable ({exc}); filled a rough plan you can edit.")
    else:
        warnings.append("Free AI isn't configured, so this is a rough plan. Edit it before launching.")
    guess = _guess(goal)
    if not data.get("industry"):
        data = {**guess, **{k: v for k, v in data.items() if v}}
    target = data.get("meetings")
    target = int(target) if isinstance(target, (int, float)) or str(target or "").isdigit() else guess["meetings"]
    target = max(1, min(200, target))
    angles = []
    for i, angle in enumerate((data.get("angles") if isinstance(data.get("angles"), list) else [])[:3]):
        if isinstance(angle, dict) and angle.get("name"):
            angles.append({"key": ANGLE_KEYS[i], "name": str(angle["name"])[:40],
                           "pitch": str(angle.get("pitch") or "")[:240]})
    while len(angles) < 3:
        fallback = ANGLE_FALLBACK[len(angles)]
        angles.append({"key": ANGLE_KEYS[len(angles)], **fallback})
    client = _match_client(db, data.get("client_name"))
    if data.get("client_name") and client is None:
        warnings.append(f"No client profile called '{data['client_name']}' yet. Pick one, or add it under Signals → Clients "
                        "so emails pitch the right offer.")
    boxes = active_mailboxes(db)
    if not boxes:
        warnings.append("No active mailboxes yet. Connect at least one in Outreach before launching.")
    offer = (client.offer if client and client.offer else None) or (str(data.get("offer") or "").strip() or None)
    tz = str(data.get("prospect_timezone") or "America/New_York")
    try:
        ZoneInfo(tz)
    except Exception:
        tz = "America/New_York"
    connected = {p["provider"] for p in cal.status(db)["providers"]
                 if p["connection"] and p["connection"]["status"] == "active"}
    calendar_default, video_default = "none", "none"
    if "google" in connected:
        calendar_default, video_default = "google", "meet"
    elif "zoho" in connected:
        calendar_default = "zoho"
    if "zoom" in connected and video_default == "none":
        video_default = "zoom"
    plan = {
        "industry": " ".join(str(data.get("industry") or "").split())[:60],
        "location": " ".join(str(data.get("location") or "").split())[:120] or "United States",
        "cities": _clean_list(data.get("cities"), 20), "states": _clean_list(data.get("states"), 10, 40),
        "country": str(data.get("country") or "United States")[:60],
        "keywords": _clean_list(data.get("keywords"), 6, 40),
        "titles": _clean_list(data.get("decision_maker_titles"), 8, 40) or DEFAULT_TITLES[:4],
        "require_website": True,
        "client_id": client.id if client else None, "client_name": client.name if client else data.get("client_name"),
        "offer": offer,
        "mailbox_ids": [b.id for b in boxes], "daily_cap": sum(b.daily_limit for b in boxes) or 30,
        "prospect_tz": tz, "send_window": list(SEND_WINDOW),
        "steps": [dict(s) for s in ob.DEFAULT_STEPS],
        "angles": angles,
        "meetings": {"calendar": calendar_default, "video": video_default, "booking_url": "", "duration": 30},
        "crm": {"client_id": None, "client_name": None, "assigned_to": None},
        "rates": dict(DEFAULT_RATES),
    }
    deadline = _parse_deadline(data.get("deadline"), today)
    name = " ".join(str(data.get("name") or "").split())[:60] or f"{plan['location'].split(',')[0]} {plan['industry']}"
    return {"name": f"{name} → {target} meetings", "goal_text": goal, "target_meetings": target,
            "deadline": deadline, "plan": plan, "math": compute_math(plan, target, deadline, today),
            "warnings": warnings, "model": model}


def _clean_plan(db: Session, plan: dict) -> dict:
    plan = dict(plan or {})
    plan["industry"] = " ".join(str(plan.get("industry") or "").split())[:60]
    plan["location"] = " ".join(str(plan.get("location") or "").split())[:120]
    if len(plan["industry"]) < 2 or len(plan["location"]) < 2:
        raise AutopilotError("The plan needs a business type and a location.")
    for key, limit in (("cities", 20), ("states", 10), ("keywords", 6), ("titles", 8)):
        plan[key] = _clean_list(plan.get(key), limit)
    boxes = {b.id: b for b in active_mailboxes(db)}
    plan["mailbox_ids"] = [int(m) for m in plan.get("mailbox_ids") or [] if int(m) in boxes]
    if not plan["mailbox_ids"]:
        raise AutopilotError("Pick at least one active mailbox to send from.")
    cap = int(plan.get("daily_cap") or 0)
    max_cap = sum(boxes[m].daily_limit for m in plan["mailbox_ids"])
    plan["daily_cap"] = max(1, min(cap or max_cap, max_cap))
    try:
        ZoneInfo(str(plan.get("prospect_tz") or ""))
    except Exception:
        plan["prospect_tz"] = "America/New_York"
    window = plan.get("send_window") or list(SEND_WINDOW)
    try:
        start, end = int(window[0]), int(window[1])
        plan["send_window"] = [max(5, min(start, 20)), max(min(end, 22), max(5, min(start, 20)) + 1)]
    except (TypeError, ValueError, IndexError):
        plan["send_window"] = list(SEND_WINDOW)
    angles = []
    for i, angle in enumerate((plan.get("angles") or [])[:3]):
        if isinstance(angle, dict) and str(angle.get("name") or "").strip():
            angles.append({"key": ANGLE_KEYS[i], "name": str(angle["name"]).strip()[:40],
                           "pitch": str(angle.get("pitch") or "").strip()[:240]})
    if not angles:
        raise AutopilotError("Add at least one angle.")
    plan["angles"] = angles
    steps = []
    for step in (plan.get("steps") or ob.DEFAULT_STEPS)[:4]:
        try:
            steps.append({"wait_days": max(0, min(int(step.get("wait_days", 0)), 30)),
                          "goal": str(step.get("goal") or "")[:300]})
        except (AttributeError, TypeError, ValueError):
            continue
    plan["steps"] = steps or [dict(s) for s in ob.DEFAULT_STEPS]
    plan["steps"][0]["wait_days"] = 0
    meetings = plan.get("meetings") or {}
    calendar = meetings.get("calendar") if meetings.get("calendar") in ("google", "zoho", "none") else "none"
    video = meetings.get("video") if meetings.get("video") in ("meet", "zoom", "none") else "none"
    booking = str(meetings.get("booking_url") or "").strip()[:300]
    if booking and not booking.startswith("https://"):
        booking = "https://" + booking.removeprefix("http://")
    try:
        duration = int(meetings.get("duration") or 30)
    except (TypeError, ValueError):
        duration = 30
    plan["meetings"] = {"calendar": calendar, "video": video, "booking_url": booking,
                        "duration": 15 if duration <= 15 else (45 if duration >= 45 else 30)}
    crm = plan.get("crm") or {}
    plan["crm"] = {k: (str(crm.get(k)).strip()[:200] if crm.get(k) else None)
                   for k in ("client_id", "client_name", "assigned_to")}
    if plan.get("client_id"):
        client = db.get(ClientProfile, int(plan["client_id"]))
        plan["client_id"] = client.id if client else None
        if client:
            plan["client_name"] = client.name
            plan["offer"] = plan.get("offer") or client.offer
    plan["offer"] = (str(plan.get("offer") or "").strip()[:500]) or None
    plan["rates"] = {**DEFAULT_RATES, **{k: float(v) for k, v in (plan.get("rates") or {}).items()
                                          if k in DEFAULT_RATES and isinstance(v, (int, float)) and 0 < v < 1}}
    plan["require_website"] = bool(plan.get("require_website", True))
    return plan


# ============================================================== missions

def _brief(plan: dict, angle: dict) -> str:
    parts = [f"Angle {angle['key']} – {angle['name']}: {angle['pitch']}".strip()]
    parts.append("Use this angle only when the prospect's data supports it; otherwise write about a common challenge "
                 "for their role and industry in their city. Goal: a short intro call.")
    if plan.get("offer"):
        parts.append(f"What we offer: {plan['offer']}")
    return "\n".join(parts)[:2000]


def create_mission(db: Session, data: dict, *, user_email: str | None = None) -> AutopilotMission:
    plan = _clean_plan(db, data.get("plan") or {})
    target = max(1, min(200, int(data.get("target_meetings") or 10)))
    deadline = _parse_deadline(data.get("deadline"), utcnow().date() - timedelta(days=1))
    name = " ".join(str(data.get("name") or "").split())[:160] or f"{plan['location']} {plan['industry']}"
    mission = AutopilotMission(name=name, goal_text=str(data.get("goal_text") or name)[:1000], status="draft",
                               target_meetings=target, deadline=deadline, plan=plan,
                               client_id=plan.get("client_id"), created_by_email=user_email, state={})
    db.add(mission)
    db.commit()
    db.refresh(mission)
    return mission


def update_mission(db: Session, mission: AutopilotMission, data: dict) -> AutopilotMission:
    if mission.status in ("done", "stopped"):
        raise AutopilotError("This mission has finished. Start a new one instead.")
    if "plan" in data:
        plan = _clean_plan(db, data["plan"])
        old_angles = {a["key"]: a for a in mission.angles or []}
        mission.plan = plan
        mission.client_id = plan.get("client_id")
        if mission.campaign_id:
            _sync_campaign(db, mission)
            angles = []
            for angle in plan["angles"]:
                current = old_angles.get(angle["key"], {})
                seq = db.get(OutreachSequence, current.get("sequence_id")) if current.get("sequence_id") else None
                if seq is None:
                    seq = _new_sequence(db, mission, angle)
                _sync_sequence(seq, mission, angle)
                angles.append({**angle, "sequence_id": seq.id, "weight": current.get("weight", 1.0),
                               "paused": current.get("paused", False)})
            for key, old in old_angles.items():  # removed angles stop drafting
                if key not in {a["key"] for a in angles} and old.get("sequence_id"):
                    seq = db.get(OutreachSequence, old["sequence_id"])
                    if seq:
                        seq.status = "paused"
            mission.angles = _normalize_weights(angles)
    if "name" in data and str(data["name"] or "").strip():
        mission.name = " ".join(str(data["name"]).split())[:160]
    if "target_meetings" in data:
        mission.target_meetings = max(1, min(200, int(data["target_meetings"] or mission.target_meetings)))
    if "deadline" in data:
        mission.deadline = _parse_deadline(data["deadline"], utcnow().date() - timedelta(days=1))
    db.commit()
    db.refresh(mission)
    return mission


def set_angle_paused(db: Session, mission: AutopilotMission, key: str, paused: bool) -> AutopilotMission:
    angles = [dict(a) for a in mission.angles or []]
    target = next((a for a in angles if a["key"] == key), None)
    if target is None:
        raise AutopilotError("Angle not found.")
    if paused and sum(1 for a in angles if not a.get("paused")) <= 1:
        raise AutopilotError("Keep at least one angle running.")
    live = [a for a in angles if not a.get("paused") and a is not target]
    target["paused"] = paused
    if not paused:
        target["weight"] = round(1 / (len(live) + 1), 3)
    seq = db.get(OutreachSequence, target.get("sequence_id")) if target.get("sequence_id") else None
    if seq is not None and mission.status == "running":
        seq.status = "paused" if paused else "active"
    mission.angles = _normalize_weights(angles)
    _event(db, mission, "changed", f"Angle {key} {'paused' if paused else 'back on'}",
           f"{target['name']}: {'no new emails use it' if paused else 'gets a share of new emails again'}.")
    db.commit()
    db.refresh(mission)
    return mission


def _targeting(plan: dict) -> dict:
    return {"country": plan.get("country") or None, "states": plan.get("states") or [],
            "cities": plan.get("cities") or [], "keywords": plan.get("keywords") or [],
            "industries": [plan["industry"]], "decision_maker_titles": plan.get("titles") or [],
            "require_website": bool(plan.get("require_website", True)), "max_decision_makers_per_company": 3}


def _sync_campaign(db: Session, mission: AutopilotMission) -> Campaign:
    plan = mission.plan or {}
    campaign = db.get(Campaign, mission.campaign_id) if mission.campaign_id else None
    if campaign is None:
        campaign = Campaign(name=f"Autopilot · {mission.name}"[:160], industry=plan["industry"][:100],
                            location=plan["location"][:180], targeting={})
        db.add(campaign)
    campaign.industry = plan["industry"][:100]
    campaign.location = plan["location"][:180]
    campaign.description = f"Autopilot mission: {mission.goal_text}"[:3000]
    extra = (mission.state or {}).get("extra_cities") or []
    targeting = _targeting(plan)
    targeting["cities"] = list(dict.fromkeys(targeting["cities"] + extra))[:100]
    campaign.targeting = targeting
    db.commit()
    db.refresh(campaign)
    mission.campaign_id = campaign.id
    return campaign


def _new_sequence(db: Session, mission: AutopilotMission, angle: dict) -> OutreachSequence:
    seq = OutreachSequence(name=f"{mission.name} · {angle['key']}"[:160], campaign_id=mission.campaign_id, status="active")
    db.add(seq)
    db.flush()
    return seq


def _sync_sequence(seq: OutreachSequence, mission: AutopilotMission, angle: dict) -> None:
    plan = mission.plan or {}
    seq.name = f"Autopilot · {mission.name} · {angle['key']} {angle['name']}"[:160]
    seq.campaign_id = mission.campaign_id
    seq.client_id = plan.get("client_id")
    seq.brief = _brief(plan, angle)
    seq.title_keywords = list(plan.get("titles") or [])
    seq.use_company_emails = True  # "main line" when no owner is found
    seq.mailbox_ids = list(plan.get("mailbox_ids") or [])
    seq.steps = list(plan.get("steps") or ob.DEFAULT_STEPS)
    if mission.status in ("running",) and seq.status != "archived":
        seq.status = "active"


def _normalize_weights(angles: list[dict]) -> list[dict]:
    live = [a for a in angles if not a.get("paused")]
    total = sum(float(a.get("weight") or 0) for a in live) or 1.0
    out = []
    for a in angles:
        weight = 0.0 if a.get("paused") else round(float(a.get("weight") or 0) / total, 3)
        out.append({**a, "weight": weight})
    if live and all(a["weight"] == 0 for a in out if not a.get("paused")):
        share = round(1 / len(live), 3)
        out = [{**a, "weight": 0.0 if a.get("paused") else share} for a in out]
    return out


def launch(db: Session, mission: AutopilotMission, *, run_now: bool = True) -> AutopilotMission:
    if mission.status != "draft":
        raise AutopilotError("This mission is already launched.")
    plan = _clean_plan(db, mission.plan)
    mission.plan = plan
    _sync_campaign(db, mission)
    angles = []
    for angle in plan["angles"]:
        seq = _new_sequence(db, mission, angle)
        mission.status = "running"
        _sync_sequence(seq, mission, angle)
        angles.append({**angle, "sequence_id": seq.id, "weight": 1.0, "paused": False})
    mission.angles = _normalize_weights(angles)
    mission.status = "running"
    mission.launched_at = utcnow()
    db.commit()
    _event(db, mission, "launched", "Mission launched",
           f"Goal: {mission.target_meetings} meetings"
           + (f" by {mission.deadline}" if mission.deadline else "")
           + f". Sending up to {plan['daily_cap']} emails a day from {len(plan['mailbox_ids'])} mailbox(es).")
    if run_now:
        start_day_run(mission.id, force=True)
    return mission


def set_status(db: Session, mission: AutopilotMission, status: str) -> AutopilotMission:
    if status == "paused" and mission.status == "running":
        mission.status = "paused"
        _event(db, mission, "paused", "Mission paused", "Scheduled emails still go out; nothing new is drafted. "
               "Pause the mailboxes in Outreach to stop sending too.")
    elif status == "running" and mission.status == "paused":
        mission.status = "running"
        _event(db, mission, "resumed", "Mission resumed")
    elif status == "stopped" and mission.status in ("running", "paused", "draft"):
        mission.status = "stopped"
        mission.finished_at = utcnow()
        for seq_id in _sequence_ids(mission):
            seq = db.get(OutreachSequence, seq_id)
            if seq:
                seq.status = "paused"
        for message in _drafts(db, mission):
            message.status, message.error = "skipped", "Mission stopped"
        _event(db, mission, "stopped", "Mission stopped", "Drafts were skipped and its sequences paused.")
    else:
        raise AutopilotError(f"Can't change a {mission.status} mission to {status}.")
    db.commit()
    db.refresh(mission)
    return mission


def _sequence_ids(mission: AutopilotMission) -> list[int]:
    return [int(a["sequence_id"]) for a in mission.angles or [] if a.get("sequence_id")]


def _angle_by_seq(mission: AutopilotMission) -> dict[int, dict]:
    return {int(a["sequence_id"]): a for a in mission.angles or [] if a.get("sequence_id")}


def _drafts(db: Session, mission: AutopilotMission) -> list[OutreachMessage]:
    ids = _sequence_ids(mission)
    if not ids:
        return []
    return list(db.scalars(select(OutreachMessage).where(
        OutreachMessage.sequence_id.in_(ids), OutreachMessage.status == "draft").order_by(
        OutreachMessage.step.desc(), OutreachMessage.id)).all())


# ============================================================== pipeline numbers

def stats(db: Session, mission: AutopilotMission) -> dict:
    seq_ids = _sequence_ids(mission)
    angle_of = _angle_by_seq(mission)
    found = qualified = owners = 0
    if mission.campaign_id:
        leads = db.scalars(select(Lead).where(Lead.campaign_id == mission.campaign_id)).all()
        found = len(leads)
        qualified = sum(1 for lead in leads if lead.status in ("qualified", "needs_review") and lead.score >= 40)
        owners = sum(1 for lead in leads if any(isinstance(p, dict) and p.get("email")
                                                 for p in lead.decision_makers or []) or lead.emails)
    rows = db.execute(select(OutreachMessage.sequence_id, OutreachMessage.step, OutreachMessage.status,
                             OutreachMessage.verification, OutreachMessage.to_email, OutreachMessage.sent_at,
                             OutreachMessage.replied_at)
                      .where(OutreachMessage.sequence_id.in_(seq_ids or [-1]))).all()
    verified = sum(1 for r in rows if r.step == 1 and r.status != "skipped")
    emailed_set = {r.to_email for r in rows if r.step == 1 and r.status in ("sent", "replied", "bounced")}
    replied_set = {r.to_email for r in rows if r.status == "replied"}
    bounced = sum(1 for r in rows if r.status == "bounced")
    today_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    sent_today = sum(1 for r in rows if r.sent_at and _aware(r.sent_at) >= today_start)
    replies = db.scalars(select(AutopilotReply).where(AutopilotReply.mission_id == mission.id)).all()
    interested = sum(1 for r in replies if r.category in POSITIVE)
    meetings = db.scalar(select(func.count()).select_from(AutopilotMeeting).where(
        AutopilotMeeting.mission_id == mission.id, AutopilotMeeting.status.in_(("booked", "done")))) or 0
    per_angle = []
    for seq_id, angle in angle_of.items():
        sent = {r.to_email for r in rows if r.sequence_id == seq_id and r.step == 1
                and r.status in ("sent", "replied", "bounced")}
        rep = {r.to_email for r in rows if r.sequence_id == seq_id and r.status == "replied"}
        mtg = db.scalar(select(func.count()).select_from(AutopilotMeeting).join(
            OutreachMessage, OutreachMessage.id == AutopilotMeeting.message_id).where(
            AutopilotMeeting.mission_id == mission.id, OutreachMessage.sequence_id == seq_id,
            AutopilotMeeting.status.in_(("booked", "done")))) or 0
        per_angle.append({"key": angle["key"], "name": angle["name"], "pitch": angle.get("pitch"),
                          "weight": angle.get("weight", 0), "paused": bool(angle.get("paused")),
                          "sent": len(sent), "replies": len(rep),
                          "reply_rate": round(100 * len(rep) / len(sent), 1) if sent else None, "meetings": mtg})
    per_angle.sort(key=lambda a: a["key"])
    emailed = len(emailed_set)
    # Pace: straight line from launch to deadline.
    pace = None
    forecast = None
    launched = _aware(mission.launched_at)
    if launched:
        elapsed = max((utcnow() - launched).total_seconds() / 86400, 0.01)
        if mission.deadline:
            total = max((datetime.fromisoformat(mission.deadline).replace(tzinfo=timezone.utc) - launched)
                        .total_seconds() / 86400, 1)
            expected = mission.target_meetings * min(elapsed / total, 1)
            pace = round(meetings - expected, 1)
        if meetings:
            per_day = meetings / elapsed
            remaining = max(mission.target_meetings - meetings, 0)
            forecast = (utcnow() + timedelta(days=remaining / per_day)).date().isoformat() if remaining else utcnow().date().isoformat()
    remaining = 0
    plan = mission.plan or {}
    if seq_ids and mission.status in ("running", "paused"):
        seq = db.get(OutreachSequence, seq_ids[0])
        try:
            remaining = len(ob.candidate_recipients(db, seq)) if seq else 0
        except ob.OutreachError:
            remaining = 0
    cap = int(plan.get("daily_cap") or 1)
    boxes = []
    for box_id in plan.get("mailbox_ids") or []:
        box = db.get(Mailbox, int(box_id))
        if box:
            boxes.append({"id": box.id, "email": box.email, "status": box.status, "daily_limit": box.daily_limit,
                          "sent_today": box.sent_today if box.sent_day == ob._today() else 0})
    bounce_by_box = dict(db.execute(select(OutreachMessage.mailbox_id, func.count()).where(
        OutreachMessage.sequence_id.in_(seq_ids or [-1]), OutreachMessage.status == "bounced")
        .group_by(OutreachMessage.mailbox_id)).all())
    sent_by_box = dict(db.execute(select(OutreachMessage.mailbox_id, func.count()).where(
        OutreachMessage.sequence_id.in_(seq_ids or [-1]),
        OutreachMessage.status.in_(("sent", "replied", "bounced"))).group_by(OutreachMessage.mailbox_id)).all())
    for box in boxes:
        sent = sent_by_box.get(box["id"], 0)
        box["sent_total"] = sent
        box["bounce_rate"] = round(100 * bounce_by_box.get(box["id"], 0) / sent, 1) if sent else None
    days = []
    span = 14
    if launched:
        span = max(7, min(14, (utcnow().date() - launched.date()).days + 1))
    for back in range(span - 1, -1, -1):
        day = (utcnow() - timedelta(days=back)).date()
        day_sent = sum(1 for r in rows if r.sent_at and _aware(r.sent_at).date() == day)
        day_replies = sum(1 for r in rows if r.replied_at and r.step == 1 and _aware(r.replied_at).date() == day)
        days.append({"day": day.isoformat(), "sent": day_sent, "replies": day_replies})
    return {
        "funnel": {"found": found, "qualified": qualified, "owners": owners, "verified": verified,
                   "emailed": emailed, "replied": len(replied_set), "interested": interested, "meetings": meetings},
        "reply_rate": round(100 * len(replied_set) / emailed, 1) if emailed else None,
        "bounce_rate": round(100 * bounced / emailed, 1) if emailed else None,
        "sent_today": sent_today, "daily_cap": cap, "pipeline_days": round(remaining / cap, 1) if cap else None,
        "pipeline_left": remaining, "angles": per_angle, "pace": pace, "forecast": forecast,
        "mailboxes": boxes, "days": days,
        "math": compute_math(plan, mission.target_meetings, mission.deadline) if plan.get("industry") else None,
    }


def needs(db: Session, mission: AutopilotMission) -> dict:
    drafts = _drafts(db, mission)
    batch = db.scalar(select(AutopilotBatch).where(AutopilotBatch.mission_id == mission.id,
                                                   AutopilotBatch.status == "pending")
                      .order_by(AutopilotBatch.id.desc()))
    replies = db.scalar(select(func.count()).select_from(AutopilotReply).where(
        AutopilotReply.mission_id == mission.id, AutopilotReply.status == "pending")) or 0
    decisions = db.scalar(select(func.count()).select_from(AutopilotDecision).where(
        AutopilotDecision.mission_id == mission.id, AutopilotDecision.status == "pending")) or 0
    return {"drafts": len(drafts), "first_emails": sum(1 for m in drafts if m.step == 1),
            "follow_ups": sum(1 for m in drafts if m.step > 1), "batch_number": batch.number if batch else None,
            "replies": replies, "decisions": decisions}


def mission_dict(db: Session, mission: AutopilotMission, *, full: bool = False) -> dict:
    out = {
        "id": mission.id, "name": mission.name, "goal_text": mission.goal_text, "status": mission.status,
        "target_meetings": mission.target_meetings, "deadline": mission.deadline, "plan": mission.plan,
        "campaign_id": mission.campaign_id, "angles": mission.angles, "busy": mission.busy,
        "last_daily_run": mission.last_daily_run,
        "launched_at": mission.launched_at.isoformat() if mission.launched_at else None,
        "created_at": mission.created_at.isoformat() if mission.created_at else None,
        "needs": needs(db, mission),
    }
    launched = _aware(mission.launched_at)
    if launched:
        out["day"] = (utcnow().date() - launched.date()).days + 1
        if mission.deadline:
            out["total_days"] = (date.fromisoformat(mission.deadline) - launched.date()).days + 1
    meetings = db.scalar(select(func.count()).select_from(AutopilotMeeting).where(
        AutopilotMeeting.mission_id == mission.id, AutopilotMeeting.status.in_(("booked", "done")))) or 0
    out["meetings_booked"] = meetings
    if full:
        out["stats"] = stats(db, mission)
        out["events"] = [event_dict(e) for e in db.scalars(select(AutopilotEvent).where(
            AutopilotEvent.mission_id == mission.id).order_by(AutopilotEvent.id.desc()).limit(40)).all()]
        out["learned"] = (mission.state or {}).get("learned")
    return out


def event_dict(event: AutopilotEvent) -> dict:
    return {"id": event.id, "kind": event.kind, "title": event.title, "detail": event.detail, "data": event.data,
            "created_at": event.created_at.isoformat() if event.created_at else None}


# ============================================================== the daily run

_running: set[int] = set()
_run_lock = threading.Lock()


def start_day_run(mission_id: int, *, force: bool = False) -> bool:
    """Run one Autopilot day in a background thread. Returns False if it's already running."""
    with _run_lock:
        if mission_id in _running:
            return False
        _running.add(mission_id)

    def work():
        try:
            run_day(mission_id, force=force)
        except Exception:  # never crash the worker
            log.exception("autopilot day run failed for mission %s", mission_id)
            with SessionLocal() as db:
                mission = db.get(AutopilotMission, mission_id)
                if mission:
                    mission.busy = None
                    db.commit()
                    _event(db, mission, "error", "Today's run hit an error", "It will try again tomorrow. "
                           "You can also press Run now.")
        finally:
            with _run_lock:
                _running.discard(mission_id)

    if settings.outreach_worker_enabled:
        threading.Thread(target=work, name=f"autopilot-{mission_id}", daemon=True).start()
    else:  # tests / no worker: run inline
        work()
    return True


def is_running(mission_id: int) -> bool:
    return mission_id in _running


def _busy(db: Session, mission: AutopilotMission, text: str | None) -> None:
    mission.busy = text
    db.commit()


def available_providers() -> list[str]:
    providers = ["OpenStreetMap / Overpass", "Overture Maps"]
    if settings.geoapify_api_key:
        providers.insert(0, "Geoapify")
    if settings.foursquare_api_key:
        providers.insert(1, "Foursquare Places")
    return providers[:4]


def _remaining(db: Session, mission: AutopilotMission) -> int:
    ids = _sequence_ids(mission)
    if not ids:
        return 0
    seq = db.get(OutreachSequence, ids[0])
    try:
        return len(ob.candidate_recipients(db, seq)) if seq else 0
    except ob.OutreachError:
        return 0


def _find_people(db: Session, mission: AutopilotMission, limit: int = 30) -> dict:
    from app.services import people_finder

    state = dict(mission.state or {})
    done = set(state.get("people_done") or [])
    leads = [lead for lead in db.scalars(select(Lead).where(Lead.campaign_id == mission.campaign_id)
                                         .order_by(Lead.score.desc(), Lead.id)).all()
             if lead.id not in done and lead.domain
             and not any(isinstance(p, dict) and p.get("email") for p in lead.decision_makers or [])][:limit]
    totals = {"companies": 0, "emails_found": 0}
    for start in range(0, len(leads), 10):
        chunk = leads[start:start + 10]
        try:
            report = people_finder.find_people(db, chunk, reoon_budget=5, search=True)
            totals["emails_found"] += int(report.get("emails_found") or 0)
        except Exception as exc:  # free search limits etc.
            log.warning("autopilot people finder failed: %s", exc)
        totals["companies"] += len(chunk)
        done.update(lead.id for lead in chunk)
    state["people_done"] = sorted(done)[-5000:]
    mission.state = state
    db.commit()
    return totals


def _discover(db: Session, mission: AutopilotMission) -> int:
    from app.services.discovery import run_discovery_job

    limit = max(20, min(150, settings.discovery_max_limit))
    job = DiscoveryJob(campaign_id=mission.campaign_id, requested_limit=limit)
    db.add(job)
    db.commit()
    job_id = job.id
    try:
        run_discovery_job(job_id, SessionLocal, None, available_providers())
    except Exception as exc:
        log.warning("autopilot discovery failed: %s", exc)
    db.expire_all()
    job = db.get(DiscoveryJob, job_id)
    return int(job.inserted_count or 0) if job else 0


def _enrich_new(db: Session, mission: AutopilotMission) -> None:
    campaign = db.get(Campaign, mission.campaign_id)
    if campaign is None:
        return
    if ai_available():
        try:
            from app.services.ai import analyze_campaign_leads

            analyze_campaign_leads(db, campaign, limit=40)
        except Exception as exc:
            log.warning("autopilot ai analyze failed: %s", exc)
    try:
        from app.api.routes.campaigns import analyze_website_opportunities, check_website_opportunities

        check_website_opportunities(campaign_id=campaign.id, limit=60, db=db)
        for _ in range(2):  # PageSpeed facts for the "slow website" angle (5 sites per call)
            analyze_website_opportunities(campaign_id=campaign.id, limit=5, db=db)
    except Exception as exc:
        log.warning("autopilot website checks failed: %s", exc)
    try:
        from app.services import signals as sig

        client_id = (mission.plan or {}).get("client_id") or sig.ensure_self_profile(db).id
        sig.scan_campaign_leads(SessionLocal, campaign.id, 15, client_id, False)
    except Exception as exc:
        log.warning("autopilot signal scan failed: %s", exc)


def _split(total: int, angles: list[dict]) -> dict[str, int]:
    live = [a for a in angles if not a.get("paused") and float(a.get("weight") or 0) > 0]
    if not live or total <= 0:
        return {}
    raw = {a["key"]: total * float(a["weight"]) for a in live}
    out = {k: int(v) for k, v in raw.items()}
    for key in sorted(raw, key=lambda k: raw[k] - out[k], reverse=True)[: total - sum(out.values())]:
        out[key] += 1
    return out


def run_day(mission_id: int, *, force: bool = False) -> dict:
    report: dict[str, Any] = {"mission_id": mission_id}
    with SessionLocal() as db:
        mission = db.get(AutopilotMission, mission_id)
        if mission is None or mission.status != "running":
            return {**report, "skipped": "not running"}
        today = _local_today(mission)
        if not force and mission.last_daily_run == today.isoformat():
            return {**report, "skipped": "already ran today"}
        plan = mission.plan or {}
        if _meetings(db, mission) >= mission.target_meetings:
            _finish(db, mission)
            return {**report, "done": True}
        cap = int(plan.get("daily_cap") or 30)
        need = cap * TOPUP_DAYS
        remaining = _remaining(db, mission)
        report["remaining_before"] = remaining
        if remaining < need:
            _busy(db, mission, "Finding owners for companies already found")
            people = _find_people(db, mission)
            remaining = _remaining(db, mission)
            if people["companies"]:
                _event(db, mission, "people", f"Looked for owners at {people['companies']} companies",
                       f"{people['emails_found']} new owner emails found and checked.")
            if remaining < need:
                _busy(db, mission, "Finding new companies")
                inserted = _discover(db, mission)
                report["discovered"] = inserted
                if inserted:
                    _busy(db, mission, "Checking websites, signals and fit")
                    _enrich_new(db, mission)
                    _busy(db, mission, "Finding owners for new companies")
                    people = _find_people(db, mission)
                    _event(db, mission, "found", f"Found {inserted} new companies",
                           f"Pipeline was down to {round(remaining / cap, 1) if cap else 0} days, so it topped up by "
                           f"itself. Owners found for {people['emails_found']}.")
                else:
                    _suggest_expansion(db, mission)
                remaining = _remaining(db, mission)
        report["remaining_after"] = remaining
        # Draft the next batch (only when the previous one has been handled).
        pending = db.scalar(select(AutopilotBatch).where(AutopilotBatch.mission_id == mission.id,
                                                         AutopilotBatch.status == "pending"))
        if pending and any(m.status == "draft" for m in _batch_messages(db, pending)):
            _event(db, mission, "waiting", f"Batch #{pending.number} is still waiting for your approval",
                   "No new batch was written so emails don't pile up.")
        elif remaining <= 0:
            _event(db, mission, "empty", "No new people to email today",
                   "Every company found so far has been contacted. Approve the area decision or edit the plan.")
        else:
            if pending:
                pending.status = "approved" if pending.approved_count else "rejected"
                pending.resolved_at = pending.resolved_at or utcnow()
            queued = db.scalar(select(func.count()).select_from(OutreachMessage).where(
                OutreachMessage.sequence_id.in_(_sequence_ids(mission) or [-1]),
                OutreachMessage.status == "approved", OutreachMessage.step == 1)) or 0
            size = max(0, min(cap, cap * 2 - queued, remaining))
            if size:
                _busy(db, mission, f"Writing {size} personal emails")
                report["batch"] = _draft_batch(db, mission, size)
        _learn(db, mission)
        mission.busy = None
        mission.last_daily_run = today.isoformat()
        db.commit()
    return report


def _batch_messages(db: Session, batch: AutopilotBatch) -> list[OutreachMessage]:
    ids = [int(i) for i in batch.message_ids or []]
    if not ids:
        return []
    return list(db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(ids))).all())


def _draft_batch(db: Session, mission: AutopilotMission, size: int) -> dict:
    split = _split(size, mission.angles or [])
    seq_for = {a["key"]: a["sequence_id"] for a in mission.angles or []}
    created: list[int] = []
    counts: dict[str, int] = {}
    errors: list[str] = []
    invalid = 0
    for key, n in split.items():
        if n <= 0:
            continue
        seq = db.get(OutreachSequence, seq_for.get(key))
        if seq is None:
            continue
        try:
            result = ob.draft_first_emails(db, seq, limit=n)
        except ob.OutreachError as exc:
            errors.append(str(exc))
            continue
        ids = [m["id"] for m in result["messages"] if m["status"] == "draft"]
        invalid += int(result.get("skipped_invalid") or 0)
        created += ids
        counts[key] = len(ids)
        errors += result.get("errors") or []
    if not created:
        if errors:
            _event(db, mission, "error", "Couldn't write today's emails", "; ".join(errors[:3]))
        return {"created": 0, "errors": errors[:5]}
    number = (db.scalar(select(func.max(AutopilotBatch.number)).where(AutopilotBatch.mission_id == mission.id)) or 0) + 1
    db.add(AutopilotBatch(mission_id=mission.id, number=number, message_ids=created))
    db.commit()
    mix = " · ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    _event(db, mission, "wrote", f"Wrote batch #{number}: {len(created)} personal emails ({mix})",
           "Each uses that company's own website, signal or industry facts. Waiting for your approval."
           + (f" {invalid} addresses failed verification and were left out." if invalid else ""),
           {"batch": number, "count": len(created)})
    return {"created": len(created), "number": number, "counts": counts}


def _meetings(db: Session, mission: AutopilotMission) -> int:
    return db.scalar(select(func.count()).select_from(AutopilotMeeting).where(
        AutopilotMeeting.mission_id == mission.id, AutopilotMeeting.status.in_(("booked", "done")))) or 0


def _finish(db: Session, mission: AutopilotMission) -> None:
    if mission.status in ("done", "stopped"):
        return
    mission.status = "done"
    mission.finished_at = utcnow()
    mission.busy = None
    for message in _drafts(db, mission):
        if message.step == 1:
            message.status, message.error = "skipped", "Goal reached"
    db.commit()
    _event(db, mission, "goal", f"Goal reached: {mission.target_meetings} meetings booked",
           "Autopilot stopped writing new first emails. Follow-ups to people who already got an email still wait for "
           "your approval in Outreach.")


# ============================================================== learning -> decisions (always asks first)

def _pending_decision(db: Session, mission: AutopilotMission, kind: str) -> AutopilotDecision | None:
    return db.scalar(select(AutopilotDecision).where(AutopilotDecision.mission_id == mission.id,
                                                     AutopilotDecision.kind == kind,
                                                     AutopilotDecision.status == "pending"))


def _learn(db: Session, mission: AutopilotMission) -> None:
    angle_stats = stats(db, mission)["angles"]
    ready = [a for a in angle_stats if not a["paused"] and a["sent"] >= 30]
    state = dict(mission.state or {})
    if len(ready) >= 2 and not _pending_decision(db, mission, "angle_shift"):
        ranked = sorted(ready, key=lambda a: (a["replies"] / a["sent"]), reverse=True)
        best, second = ranked[0], ranked[1]
        best_rate, second_rate = best["replies"] / best["sent"], second["replies"] / second["sent"]
        if best["replies"] >= 3 and best_rate >= 1.5 * max(second_rate, 0.001) and best["weight"] < 0.65:
            last = state.get("last_shift_sent") or 0
            total_sent = sum(a["sent"] for a in angle_stats)
            if total_sent - last >= 40:
                others = [a["key"] for a in angle_stats if a["key"] != best["key"] and not a["paused"]]
                weights = {best["key"]: 0.7, **{k: round(0.3 / len(others), 3) for k in others}} if others else {best["key"]: 1.0}
                db.add(AutopilotDecision(
                    mission_id=mission.id, kind="angle_shift",
                    title=f"Move 70% of sends to angle {best['key']} ({best['name']})?",
                    detail=(f"Angle {best['key']} gets {round(100 * best_rate, 1)}% replies vs "
                            f"{round(100 * second_rate, 1)}% for {second['key']} after {best['sent']}+ emails each."),
                    payload={"weights": weights, "sent_at_decision": total_sent}))
                state["learned"] = (f"Angle {best['key']} ({best['name']}) replies {round(best_rate / max(second_rate, 0.001), 1)}× "
                                    f"more than angle {second['key']}.")
                _event(db, mission, "learned", f"Learned: angle {best['key']} is winning",
                       state["learned"] + " Asking you before changing the mix.")
    mission.state = state
    db.commit()


EXPAND_PROMPT = """Suggest nearby areas for a local B2B prospecting campaign whose current area has no new companies left.
Return JSON only: {"cities":["City, ST", ...]} with 4 real nearby cities/suburbs in the same country, not already listed."""


def _suggest_expansion(db: Session, mission: AutopilotMission) -> None:
    if _pending_decision(db, mission, "expand_area"):
        return
    plan = mission.plan or {}
    current = list(dict.fromkeys((plan.get("cities") or []) + ((mission.state or {}).get("extra_cities") or [])))
    cities: list[str] = []
    if ai_available():
        try:
            data, _ = complete_json(EXPAND_PROMPT, json.dumps({"business_type": plan.get("industry"),
                                                                "area": plan.get("location"), "already": current}),
                                    max_tokens=300)
            cities = [c for c in _clean_list((data or {}).get("cities"), 4, 60) if c not in current]
        except AIUnavailableError:
            pass
    if not cities:
        _event(db, mission, "empty", "No new companies found in this area",
               "Edit the plan to add more cities or a wider business type.")
        return
    db.add(AutopilotDecision(mission_id=mission.id, kind="expand_area",
                             title=f"Expand to {', '.join(c.split(',')[0] for c in cities[:3])}?",
                             detail=f"{plan.get('location')} has no new {plan.get('industry', 'companies').lower()} left "
                                    f"to find. Add these nearby areas: {', '.join(cities)}.",
                             payload={"cities": cities}))
    db.commit()
    _event(db, mission, "learned", "Current area is used up", "Asked you whether to add nearby areas.")


# ============================================================== approvals

def _why(db: Session, message: OutreachMessage, lead: Lead | None) -> list[str]:
    chips: list[str] = []
    if message.to_title:
        chips.append(f"{message.to_title}")
    elif not message.to_name:
        chips.append("Main line · no owner found")
    if lead is not None:
        if lead.employee_count or lead.employee_range:
            chips.append(f"{lead.employee_count or lead.employee_range} staff")
        speed = ob._site_speed_fact(lead)
        if speed:
            chips.append("Slow site measured" if "takes" in speed else "Website issue")
        elif lead.website_status in ("broken_website", "listed_url_unavailable", "no_website_listed"):
            chips.append(lead.website_status.replace("_", " ").capitalize())
        count = db.scalar(select(func.count()).select_from(Signal).where(
            or_(Signal.lead_id == lead.id, Signal.domain == lead.domain) if lead.domain else Signal.lead_id == lead.id))
        if count:
            chips.append(f"{count} buying signal{'s' if count > 1 else ''}")
        if lead.score:
            chips.append(f"Fit score {lead.score}")
    if message.verification == "valid":
        chips.append("Email verified")
    return chips[:5]


def approvals(db: Session, mission: AutopilotMission) -> dict:
    angle_of = _angle_by_seq(mission)
    drafts = _drafts(db, mission)
    batch = db.scalar(select(AutopilotBatch).where(AutopilotBatch.mission_id == mission.id)
                      .order_by(AutopilotBatch.id.desc()))
    items = []
    for message in drafts:
        lead = db.get(Lead, message.lead_id) if message.lead_id else None
        angle = angle_of.get(message.sequence_id, {})
        risky = message.verification in ("risky", "unknown") and not message.to_name
        items.append({**ob.message_dict(message), "angle": angle.get("key"), "angle_name": angle.get("name"),
                      "city": ", ".join(p for p in ((lead.city if lead else None), (lead.region if lead else None)) if p) or None,
                      "why": _why(db, message, lead), "risky": bool(risky or message.verification == "risky"),
                      "lead_score": lead.score if lead else None})
    replies = [reply_dict(db, r) for r in db.scalars(select(AutopilotReply).where(
        AutopilotReply.mission_id == mission.id, AutopilotReply.status.in_(("pending", "failed")))
        .order_by(AutopilotReply.id.desc())).all()]
    decisions = [decision_dict(d) for d in db.scalars(select(AutopilotDecision).where(
        AutopilotDecision.mission_id == mission.id, AutopilotDecision.status == "pending")
        .order_by(AutopilotDecision.id.desc())).all()]
    plan = mission.plan or {}
    window = plan.get("send_window") or list(SEND_WINDOW)
    return {"drafts": items, "batch": {"number": batch.number, "status": batch.status} if batch else None,
            "replies": replies, "decisions": decisions,
            "send_window": window, "prospect_tz": plan.get("prospect_tz"),
            "next_window": next_window(mission)[0].isoformat()}


def next_window(mission: AutopilotMission, now: datetime | None = None) -> tuple[datetime, datetime]:
    plan = mission.plan or {}
    zone = _zone(plan.get("prospect_tz"))
    start_h, end_h = (plan.get("send_window") or list(SEND_WINDOW))[:2]
    local = (now or utcnow()).astimezone(zone)
    day = local.date()
    for _ in range(8):
        start = datetime.combine(day, datetime.min.time(), zone).replace(hour=int(start_h))
        end = datetime.combine(day, datetime.min.time(), zone).replace(hour=int(end_h))
        if day.weekday() < 5 and local < end - timedelta(minutes=20):
            return max(start, local + timedelta(minutes=2)), end
        day += timedelta(days=1)
    return local + timedelta(minutes=5), local + timedelta(hours=3)


def approve(db: Session, mission: AutopilotMission, ids: list[int]) -> dict:
    allowed = {m.id for m in _drafts(db, mission)}
    ids = [i for i in dict.fromkeys(int(x) for x in ids) if i in allowed]
    if not ids:
        raise AutopilotError("Nothing to approve: pick at least one draft from this mission.")
    result = ob.approve_messages(db, ids)
    approved = list(db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(ids),
                                                             OutreachMessage.status == "approved")).all())
    start, end = next_window(mission)
    span = max((end - start).total_seconds(), 60)
    for i, message in enumerate(sorted(approved, key=lambda m: (m.step, m.id))):
        message.scheduled_at = (start + timedelta(seconds=span * i / max(len(approved), 1))).astimezone(timezone.utc)
    batch = db.scalar(select(AutopilotBatch).where(AutopilotBatch.mission_id == mission.id,
                                                   AutopilotBatch.status == "pending")
                      .order_by(AutopilotBatch.id.desc()))
    if batch:
        in_batch = {int(i) for i in batch.message_ids or []}
        batch.approved_count += sum(1 for m in approved if m.id in in_batch)
        if not any(m.status == "draft" for m in _batch_messages(db, batch)):
            batch.status, batch.resolved_at = "approved", utcnow()
    db.commit()
    when = start.strftime("%a %d %b, %H:%M")
    _event(db, mission, "approved", f"You approved {len(approved)} emails",
           f"They go out from {when} ({(mission.plan or {}).get('prospect_tz')}) within mailbox limits.")
    return {**result, "scheduled_from": start.isoformat(), "scheduled_until": end.isoformat()}


def reject_batch(db: Session, mission: AutopilotMission, ids: list[int] | None = None) -> dict:
    drafts = {m.id: m for m in _drafts(db, mission)}
    targets = [drafts[i] for i in (ids or list(drafts)) if i in drafts]
    for message in targets:
        message.status, message.error = "skipped", "Rejected by you"
    batch = db.scalar(select(AutopilotBatch).where(AutopilotBatch.mission_id == mission.id,
                                                   AutopilotBatch.status == "pending")
                      .order_by(AutopilotBatch.id.desc()))
    if batch and not any(m.status == "draft" for m in _batch_messages(db, batch)):
        batch.status = "approved" if batch.approved_count else "rejected"
        batch.resolved_at = utcnow()
    db.commit()
    if targets:
        _event(db, mission, "rejected", f"You skipped {len(targets)} drafts")
    return {"skipped": len(targets)}


# ============================================================== replies

REPLY_PROMPT = """You help an outbound agency handle replies to cold emails. For each reply, sort it and (when useful)
write the answer the SDR will send.
Categories: interested (wants to talk / positive), question (asks price/how/what before deciding),
meeting_time (agrees to or proposes a specific day/time), not_now (timing, maybe later), not_interested, out_of_office,
referral (points to someone else), unsubscribe (asks to stop), other.
Reply-writing rules: plain text, 40-110 words, warm and direct, sound like the human who sent the first email.
- interested / question: answer briefly and honestly using only the offer text given (never invent prices, results or
  clients; if the price isn't given say it depends and is covered on the call), then offer the free times given
  (write them exactly as given) and, if a booking link is given, add it on its own line as an alternative.
- meeting_time: confirm the time they proposed in their own words, say an invite is coming, no other times.
- referral: thank them and ask for the right person's email or offer to reach out to them.
- not_now: thank them, ask when to check back. not_interested / out_of_office / unsubscribe / other: no body ("").
- Never add a signature (added automatically). Subject: "Re: <original subject>".
"agreed_time": for meeting_time only, the ISO 8601 date-time with offset they agreed to (use the prospect timezone and
today's date to resolve "Thursday at 11"), else null. "summary": max 12 words.
Return JSON only: {"replies":[{"key":"r1","category":"...","summary":"...","agreed_time":null,"subject":"...","body":"..."}]}"""

CATEGORIES = ("interested", "question", "meeting_time", "not_now", "not_interested", "out_of_office", "referral",
              "unsubscribe", "other")


def _reply_text(message: OutreachMessage) -> str:
    snippet = message.reply_snippet or ""
    return snippet.split(": ", 1)[1] if ": " in snippet[:200] else snippet


def _slots_text(db: Session, mission: AutopilotMission) -> tuple[list[datetime], list[str]]:
    plan = mission.plan or {}
    duration = int((plan.get("meetings") or {}).get("duration") or 30)
    try:
        slots, _ = cal.free_slots(db, tz=plan.get("prospect_tz"), count=3, duration=duration)
    except Exception as exc:
        log.warning("free slots failed: %s", exc)
        slots = []
    return slots, [cal.format_slot(s, plan.get("prospect_tz")) for s in slots]


def process_replies(db: Session, *, limit: int = 8) -> int:
    """Sort new replies of running missions and draft answers."""
    handled = 0
    for mission in db.scalars(select(AutopilotMission).where(AutopilotMission.status.in_(("running", "paused", "done")))).all():
        seq_ids = _sequence_ids(mission)
        if not seq_ids:
            continue
        seen = select(AutopilotReply.message_id)
        new = list(db.scalars(select(OutreachMessage).where(
            OutreachMessage.sequence_id.in_(seq_ids), OutreachMessage.status == "replied",
            OutreachMessage.id.not_in(seen)).order_by(OutreachMessage.replied_at).limit(limit)).all())
        if not new:
            continue
        handled += _sort_replies(db, mission, new)
    return handled


def _sort_replies(db: Session, mission: AutopilotMission, messages: list[OutreachMessage]) -> int:
    plan = mission.plan or {}
    meet = plan.get("meetings") or {}
    slots, slot_text = _slots_text(db, mission)
    tz = plan.get("prospect_tz") or "America/New_York"
    results: dict[str, dict] = {}
    if ai_available():
        payload = {
            "today": utcnow().astimezone(_zone(tz)).strftime("%A %d %B %Y %H:%M"), "prospect_timezone": tz,
            "offer": plan.get("offer") or "", "we_are": plan.get("client_name") or "",
            "free_times": slot_text, "booking_link": meet.get("booking_url") or None,
            "call_length_minutes": int(meet.get("duration") or 30),
            "video": {"meet": "Google Meet", "zoom": "Zoom"}.get(meet.get("video"), "a video call"),
            "replies": [{"key": f"r{i}", "prospect": m.to_name or "there", "company": m.company,
                         "our_subject": m.subject, "our_email": (m.body or "")[:900],
                         "their_reply": _reply_text(m)[:1500]} for i, m in enumerate(messages)],
        }
        try:
            data, _ = complete_json(REPLY_PROMPT, json.dumps(payload, ensure_ascii=False), max_tokens=2400)
            for item in (data.get("replies") if isinstance(data, dict) else data) or []:
                if isinstance(item, dict) and item.get("key"):
                    results[str(item["key"])] = item
        except AIUnavailableError as exc:
            log.warning("reply sorting unavailable: %s", exc)
    count = 0
    for i, message in enumerate(messages):
        item = results.get(f"r{i}") or {}
        category = str(item.get("category") or "other").strip().lower()
        if category not in CATEGORIES:
            category = "other"
        if ob.STOP_WORDS.search(_reply_text(message)) and category not in POSITIVE:
            category = "unsubscribe" if re.search(r"unsubscribe|remove|stop|don'?t|do not", _reply_text(message), re.I) \
                else "not_interested"
        body = str(item.get("body") or "").strip()
        subject = str(item.get("subject") or "").strip()[:250] or (
            message.subject if message.subject.lower().startswith("re:") else f"Re: {message.subject}")
        agreed = cal._parse_dt(item.get("agreed_time")) if category == "meeting_time" else None
        needs_answer = category in ("interested", "question", "meeting_time", "referral", "not_now", "other")
        reply = AutopilotReply(
            mission_id=mission.id, message_id=message.id, category=category,
            summary=(str(item.get("summary") or "").strip()[:400] or None),
            proposed_time=agreed.isoformat() if agreed else None,
            slots=[s.isoformat() for s in slots] if category in ("interested", "question") else [],
            subject=subject, body=body or None,
            status="pending" if needs_answer else "info",
        )
        db.add(reply)
        db.flush()
        if category == "unsubscribe":
            ob.suppress(db, message.to_email, "asked_to_stop", _reply_text(message)[:200])
        if category == "meeting_time" and agreed:
            db.add(AutopilotDecision(
                mission_id=mission.id, kind="confirm_meeting",
                title=f"Book the meeting with {message.to_name or message.to_email}?",
                detail=f"{message.company or ''}: they agreed to {cal.format_slot(agreed, tz)}.".strip(": "),
                payload={"reply_id": reply.id, "start": agreed.isoformat()}))
        db.commit()
        label = category.replace("_", " ")
        _event(db, mission, "reply", f"Reply from {message.to_name or message.to_email}"
               + (f" ({message.company})" if message.company else "") + f": sorted as {label}",
               (f"“{_reply_text(message)[:160]}”" + (" → drafted an answer, waiting for you" if body else "")),
               {"reply_id": reply.id, "category": category})
        count += 1
    return count


def reply_dict(db: Session, reply: AutopilotReply) -> dict:
    message = db.get(OutreachMessage, reply.message_id)
    return {
        "id": reply.id, "mission_id": reply.mission_id, "message_id": reply.message_id, "category": reply.category,
        "summary": reply.summary, "proposed_time": reply.proposed_time, "slots": reply.slots,
        "subject": reply.subject, "body": reply.body, "status": reply.status, "error": reply.error,
        "to_email": message.to_email if message else None, "to_name": message.to_name if message else None,
        "company": message.company if message else None, "their_reply": _reply_text(message) if message else None,
        "our_subject": message.subject if message else None, "lead_id": message.lead_id if message else None,
        "created_at": reply.created_at.isoformat() if reply.created_at else None,
    }


def send_reply(db: Session, reply: AutopilotReply, subject: str | None, body: str | None) -> dict:
    if reply.status not in ("pending", "failed"):
        raise AutopilotError("This reply was already handled.")
    message = db.get(OutreachMessage, reply.message_id)
    mission = db.get(AutopilotMission, reply.mission_id)
    if message is None or mission is None:
        raise AutopilotError("Original email not found.")
    text = (body if body is not None else reply.body or "").strip()
    subject = (subject or reply.subject or f"Re: {message.subject}").strip()[:250]
    if len(text) < 5:
        raise AutopilotError("Write the reply first.")
    box = db.get(Mailbox, message.mailbox_id) if message.mailbox_id else None
    if box is None or box.status != "active":
        raise AutopilotError("The mailbox that sent the first email isn't active. Reconnect it in Outreach.")
    seq = db.get(OutreachSequence, message.sequence_id)
    sign = (box.signature or (seq.sender_name if seq else None) or box.display_name or "").strip()
    outgoing = mp.Outgoing(
        from_email=box.email, from_name=(seq.sender_name if seq else None) or box.display_name,
        to_email=message.to_email, to_name=message.to_name, subject=subject,
        body=text + (f"\n\n{sign}" if sign else ""), unsubscribe_url=None,
        in_reply_to=message.rfc_message_id, thread_id=message.thread_id,
        reply_to_provider_id=message.provider_message_id if box.provider == "outlook" else None)
    try:
        creds = ob._creds(box)
        _, changed = mp.send(box.provider, box.email, creds, box.settings or {}, outgoing)
        ob._save_creds(db, box, creds, changed)
    except mp.MailboxError as exc:
        reply.status, reply.error = "failed", str(exc)[:500]
        db.commit()
        raise AutopilotError(f"Couldn't send: {exc}") from exc
    reply.subject, reply.body = subject, text
    reply.status, reply.error, reply.handled_at = "sent", None, utcnow()
    db.commit()
    _event(db, mission, "answered", f"Answered {message.to_name or message.to_email}",
           f"Sent from {box.email} in the same thread.")
    crm = _crm_log_reply(db, mission, message) if reply.category in POSITIVE else None
    return {"sent": True, "crm": crm}


def dismiss_reply(db: Session, reply: AutopilotReply) -> None:
    reply.status, reply.handled_at = "dismissed", utcnow()
    db.commit()


# ============================================================== meetings

def _crm_log_reply(db: Session, mission: AutopilotMission, message: OutreachMessage) -> dict | None:
    from app.services import crm_sync

    crm = (mission.plan or {}).get("crm") or {}
    if not crm_sync.configured():
        return None
    try:
        return crm_sync.push_reply(db, message_id=message.id, client_id=crm.get("client_id"),
                                   client_name=crm.get("client_name"), assigned_to=crm.get("assigned_to"))
    except Exception as exc:  # CRM problems never block the SDR
        log.warning("crm log reply failed: %s", exc)
        return {"error": str(exc)[:200]}


def _crm_log_meeting(db: Session, mission: AutopilotMission | None, meeting: AutopilotMeeting) -> None:
    from app.models import CrmLink
    from app.services import crm_sync

    if mission is None or not crm_sync.configured() or meeting.lead_id is None:
        return
    crm = (mission.plan or {}).get("crm") or {}
    try:
        link = db.scalar(select(CrmLink).where(CrmLink.lead_id == meeting.lead_id,
                                               CrmLink.email == meeting.email.lower()))
        if link is None and crm.get("client_id"):
            crm_sync.push(db, client_id=crm["client_id"], client_name=crm.get("client_name"),
                          assigned_to=crm.get("assigned_to"), lead_ids=[meeting.lead_id], only_email=meeting.email.lower())
            link = db.scalar(select(CrmLink).where(CrmLink.lead_id == meeting.lead_id,
                                                   CrmLink.email == meeting.email.lower()))
        if link is None:
            return
        when = meeting.start_at.strftime("%a %d %b %Y %H:%M UTC") if meeting.start_at else "time to confirm"
        crm_sync._rpc("ringo_log_reply", {"p_lead_id": link.crm_lead_id, "p_details": {
            "subject": f"Meeting booked: {when}", "snippet": (
                f"Meeting booked by RINGO Autopilot for {when}."
                + (f" Join: {meeting.join_url}" if meeting.join_url else "")
                + (f" ({meeting.source})" if meeting.source else "")),
            "from": meeting.email, "replied_at": utcnow().isoformat(), "company": meeting.company}})
        meeting.crm_logged = True
        db.commit()
    except Exception as exc:
        log.warning("crm meeting log failed: %s", exc)


def _record_meeting(db: Session, mission: AutopilotMission | None, *, email: str, name: str | None,
                    company: str | None, lead_id: int | None, message_id: int | None, start: datetime | None,
                    end: datetime | None, source: str, booked: dict | None = None,
                    external_id: str | None = None, join_url: str | None = None) -> AutopilotMeeting:
    booked = booked or {}
    meeting = AutopilotMeeting(
        mission_id=mission.id if mission else None, lead_id=lead_id, message_id=message_id, email=email.lower(),
        name=name, company=company, start_at=start, end_at=end, source=source,
        calendar_provider=booked.get("calendar_provider") or ("calcom" if source == "calcom" else None),
        video_provider=booked.get("video_provider") or ("calcom" if source == "calcom" and join_url else None),
        event_id=booked.get("event_id"), join_url=booked.get("join_url") or join_url, external_id=external_id,
        note="; ".join(booked.get("warnings") or []) or None)
    db.add(meeting)
    if lead_id:
        lead = db.get(Lead, lead_id)
        if lead and (lead.outreach_stage or "new") in ("new", "contacted", "replied"):
            lead.outreach_stage, lead.outreach_updated_at = "meeting", utcnow()
    db.commit()
    db.refresh(meeting)
    if mission:
        when = cal.format_slot(start, (mission.plan or {}).get("prospect_tz")) if start else "time to confirm"
        _event(db, mission, "meeting", f"Meeting booked: {name or email}" + (f", {company}" if company else "")
               + f" · {when}",
               ("Calendar invite sent" if booked.get("invite_sent") else ("Booked through Cal.com" if source == "calcom"
                                                                          else "Logged"))
               + (f" · {meeting.join_url}" if meeting.join_url else "")
               + (f" · {meeting.note}" if meeting.note else ""), {"meeting_id": meeting.id})
        _crm_log_meeting(db, mission, meeting)
        if _meetings(db, mission) >= mission.target_meetings:
            _finish(db, mission)
    return meeting


def confirm_meeting(db: Session, reply: AutopilotReply, start: datetime, *, duration: int | None = None) -> dict:
    mission = db.get(AutopilotMission, reply.mission_id)
    message = db.get(OutreachMessage, reply.message_id)
    if mission is None or message is None:
        raise AutopilotError("Reply not found.")
    if db.scalar(select(AutopilotMeeting).where(AutopilotMeeting.message_id == message.id,
                                                AutopilotMeeting.status == "booked")):
        raise AutopilotError("A meeting is already booked for this reply.")
    plan = mission.plan or {}
    meet = plan.get("meetings") or {}
    duration = int(duration or meet.get("duration") or 30)
    start = start if start.tzinfo else start.replace(tzinfo=_zone(plan.get("prospect_tz")))
    if start < utcnow() - timedelta(minutes=5):
        raise AutopilotError("That time is in the past.")
    title = f"{plan.get('client_name') or 'Intro call'} × {message.company or message.to_name or message.to_email}"
    description = (f"Intro call booked from your email conversation.\n{plan.get('offer') or ''}").strip()
    booked: dict = {"warnings": []}
    try:
        booked = cal.book(db, start=start, duration=duration, title=title, description=description,
                          attendee={"email": message.to_email, "name": message.to_name},
                          calendar=meet.get("calendar") or "none", video=meet.get("video") or "none")
    except cal.CalendarError as exc:
        booked = {"warnings": [f"Calendar/video not created: {exc}"]}
    meeting = _record_meeting(db, mission, email=message.to_email, name=message.to_name, company=message.company,
                              lead_id=message.lead_id, message_id=message.id, start=start,
                              end=start + timedelta(minutes=duration), source="reply", booked=booked)
    # Put the join link into the pending confirmation reply when no calendar invite carries it.
    if meeting.join_url and reply.status == "pending" and reply.body and meeting.join_url not in reply.body \
            and not booked.get("invite_sent"):
        reply.body = reply.body.rstrip() + f"\n\nJoin link: {meeting.join_url}"
        db.commit()
    return {"meeting": meeting_dict(meeting), "warnings": booked.get("warnings") or []}


def meeting_dict(meeting: AutopilotMeeting) -> dict:
    return {"id": meeting.id, "mission_id": meeting.mission_id, "lead_id": meeting.lead_id, "email": meeting.email,
            "name": meeting.name, "company": meeting.company,
            "start_at": meeting.start_at.isoformat() if meeting.start_at else None,
            "end_at": meeting.end_at.isoformat() if meeting.end_at else None, "source": meeting.source,
            "calendar_provider": meeting.calendar_provider, "video_provider": meeting.video_provider,
            "join_url": meeting.join_url, "status": meeting.status, "note": meeting.note,
            "crm_logged": meeting.crm_logged,
            "created_at": meeting.created_at.isoformat() if meeting.created_at else None}


def set_meeting_status(db: Session, meeting: AutopilotMeeting, status: str) -> AutopilotMeeting:
    if status not in ("booked", "cancelled", "done", "no_show"):
        raise AutopilotError("Unknown meeting status.")
    meeting.status = status
    db.commit()
    mission = db.get(AutopilotMission, meeting.mission_id) if meeting.mission_id else None
    if mission:
        _event(db, mission, "meeting", f"Meeting with {meeting.name or meeting.email} marked {status.replace('_', ' ')}")
    return meeting


def _find_message_for(db: Session, email: str) -> tuple[AutopilotMission | None, OutreachMessage | None]:
    email = (email or "").strip().lower()
    if not email:
        return None, None
    missions = db.scalars(select(AutopilotMission).where(AutopilotMission.status != "draft")
                          .order_by(AutopilotMission.id.desc())).all()
    for mission in missions:
        ids = _sequence_ids(mission)
        if not ids:
            continue
        message = db.scalar(select(OutreachMessage).where(
            OutreachMessage.sequence_id.in_(ids), func.lower(OutreachMessage.to_email) == email,
            OutreachMessage.status.in_(("sent", "replied"))).order_by(OutreachMessage.id.desc()))
        if message:
            return mission, message
    return None, None


def calcom_booking(db: Session, payload: dict) -> dict:
    """Handle a Cal.com webhook (BOOKING_CREATED / RESCHEDULED / CANCELLED)."""
    trigger = str(payload.get("triggerEvent") or "").upper()
    data = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    uid = str(data.get("uid") or data.get("bookingId") or "")[:200] or None
    if trigger == "PING":
        return {"ok": True, "ping": True}
    if trigger == "BOOKING_CANCELLED":
        meeting = db.scalar(select(AutopilotMeeting).where(AutopilotMeeting.external_id == uid)) if uid else None
        if meeting:
            set_meeting_status(db, meeting, "cancelled")
        return {"ok": True, "cancelled": bool(meeting)}
    if trigger not in ("BOOKING_CREATED", "BOOKING_RESCHEDULED"):
        return {"ok": True, "ignored": trigger}
    attendees = [a for a in data.get("attendees") or [] if isinstance(a, dict) and a.get("email")]
    start, end = cal._parse_dt(data.get("startTime")), cal._parse_dt(data.get("endTime"))
    join = (data.get("metadata") or {}).get("videoCallUrl") if isinstance(data.get("metadata"), dict) else None
    location = str(data.get("location") or "")
    if not join and location.startswith("http"):
        join = location
    previous = None
    if trigger == "BOOKING_RESCHEDULED":
        old_uid = str(data.get("rescheduleUid") or data.get("fromReschedule") or "")
        previous = db.scalar(select(AutopilotMeeting).where(AutopilotMeeting.external_id.in_([u for u in (old_uid, uid) if u])))
        if previous:
            previous.start_at, previous.end_at, previous.external_id = start, end, uid or previous.external_id
            previous.join_url = join or previous.join_url
            previous.status = "booked"
            db.commit()
            mission = db.get(AutopilotMission, previous.mission_id) if previous.mission_id else None
            if mission:
                _event(db, mission, "meeting", f"Meeting moved: {previous.name or previous.email}",
                       cal.format_slot(start, (mission.plan or {}).get("prospect_tz")) if start else None)
            return {"ok": True, "rescheduled": previous.id}
    if uid and db.scalar(select(AutopilotMeeting).where(AutopilotMeeting.external_id == uid)):
        return {"ok": True, "duplicate": True}
    for attendee in attendees:
        mission, message = _find_message_for(db, attendee["email"])
        if message is None:
            continue
        meeting = _record_meeting(db, mission, email=attendee["email"], name=attendee.get("name") or message.to_name,
                                  company=message.company, lead_id=message.lead_id, message_id=message.id,
                                  start=start, end=end, source="calcom", external_id=uid, join_url=join)
        return {"ok": True, "meeting_id": meeting.id, "mission_id": mission.id if mission else None}
    return {"ok": True, "matched": False}


# ============================================================== decisions

def decision_dict(decision: AutopilotDecision) -> dict:
    return {"id": decision.id, "mission_id": decision.mission_id, "kind": decision.kind, "title": decision.title,
            "detail": decision.detail, "payload": decision.payload, "status": decision.status,
            "created_at": decision.created_at.isoformat() if decision.created_at else None}


def resolve_decision(db: Session, decision: AutopilotDecision, accept: bool, *, start: str | None = None) -> dict:
    if decision.status != "pending":
        raise AutopilotError("Already decided.")
    mission = db.get(AutopilotMission, decision.mission_id)
    if mission is None:
        raise AutopilotError("Mission not found.")
    out: dict[str, Any] = {}
    if accept:
        if decision.kind == "angle_shift":
            weights = decision.payload.get("weights") or {}
            mission.angles = _normalize_weights([{**a, "weight": float(weights.get(a["key"], 0))}
                                                 for a in mission.angles or []])
            state = dict(mission.state or {})
            state["last_shift_sent"] = decision.payload.get("sent_at_decision") or 0
            mission.state = state
            _event(db, mission, "changed", "Angle mix changed",
                   " · ".join(f"{a['key']} {round(100 * a['weight'])}%" for a in mission.angles))
        elif decision.kind == "expand_area":
            state = dict(mission.state or {})
            state["extra_cities"] = list(dict.fromkeys((state.get("extra_cities") or [])
                                                       + (decision.payload.get("cities") or [])))[:60]
            mission.state = state
            db.commit()
            _sync_campaign(db, mission)
            _event(db, mission, "changed", "Added new areas", ", ".join(decision.payload.get("cities") or []))
        elif decision.kind == "confirm_meeting":
            reply = db.get(AutopilotReply, int(decision.payload.get("reply_id") or 0))
            when = cal._parse_dt(start or decision.payload.get("start"))
            if reply is None or when is None:
                raise AutopilotError("Pick the meeting time first.")
            out = confirm_meeting(db, reply, when)
    decision.status = "accepted" if accept else "rejected"
    decision.resolved_at = utcnow()
    db.commit()
    return {"decision": decision_dict(decision), **out}


# ============================================================== worker hook

_last_replies = 0.0
_cleared = False


def tick() -> dict:
    """Called from the outreach worker every ~20 s."""
    global _last_replies, _cleared
    if not settings.autopilot_enabled:
        return {}
    result: dict[str, Any] = {}
    with SessionLocal() as db:
        if not _cleared:  # a restart interrupts runs: clear stale "busy" labels
            for mission in db.scalars(select(AutopilotMission).where(AutopilotMission.busy.is_not(None))).all():
                if not is_running(mission.id):
                    mission.busy = None
            db.commit()
            _cleared = True
        if time.time() - _last_replies > 60:
            _last_replies = time.time()
            result["replies"] = process_replies(db)
        started = []
        for mission in db.scalars(select(AutopilotMission).where(AutopilotMission.status == "running")).all():
            local = utcnow().astimezone(_zone((mission.plan or {}).get("prospect_tz")))
            if local.hour >= 6 and mission.last_daily_run != local.date().isoformat() and not is_running(mission.id):
                if start_day_run(mission.id):
                    started.append(mission.id)
        result["started"] = started
    return result
