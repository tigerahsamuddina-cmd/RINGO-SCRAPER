"""RINGO AI assistant: a chat agent that can look things up and manage campaigns.

How it works
------------
* The model is asked for JSON ``{"reply": str, "calls": [{"tool", "args"}]}``.
* **Read tools** (search leads, campaign stats, ...) run immediately on the
  server and their results are fed back to the model (up to ``MAX_STEPS``).
* **Write tools** (create a campaign, start discovery, move leads, ...) are
  never executed by the model. They are returned as *proposed actions*; the
  user approves them in the UI, which then calls :func:`execute_actions`.
* **Client tools** (open a page, open a lead, export CSV) are returned to the
  browser and run there.

Everything goes through :func:`app.services.ai.complete_json`, so it uses the
same free Groq -> Gemini fallback chain and daily usage tracking as the rest of
RINGO AI. Nothing is deleted by the assistant.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

import httpx

from app.models import Campaign, ClientProfile, DiscoveryJob, Lead
from app.services import signals as signal_svc
from app.services.web_search import WebSearchError, search_web
from app.schemas.entities import OUTREACH_STAGES
from app.services.ai import AIUnavailableError, ai_status, complete_json

MAX_STEPS = 4
MAX_CALLS_PER_STEP = 6
MAX_HISTORY_MESSAGES = 14
MAX_MESSAGE_CHARS = 1800
MAX_TOOL_RESULT_CHARS = 5000
ASSISTANT_DISCOVERY_MAX = 200

STAGE_LABELS = {
    "new": "New", "contacted": "Contacted", "replied": "Replied",
    "meeting": "Meeting booked", "won": "Won", "lost": "Lost",
}
WEBSITE_FILTERS = {
    "none": {"no_website_listed"},
    "broken": {"broken_website", "listed_url_unavailable"},
    "weak": {"needs_improvement"},
    "issues": {"broken_website", "listed_url_unavailable", "no_website_listed", "needs_improvement"},
    "working": {"has_website"},
    "unchecked": {"not_checked", "verification_pending"},
}
FREE_DISCOVERY_PROVIDERS = ["OpenStreetMap / Overpass", "Overture Maps"]
ALL_DISCOVERY_PROVIDERS = FREE_DISCOVERY_PROVIDERS + ["Geoapify", "Foursquare Places"]
VIEWS = {"overview", "campaigns", "leads", "pipeline", "audits", "activity", "providers", "settings", "signals", "outreach", "autopilot"}


class AssistantError(RuntimeError):
    """A tool could not run (bad arguments, missing record...)."""


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _int(value: Any, field: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise AssistantError(f"{field} must be a number") from None


def _str_list(value: Any, limit: int = 20, item_chars: int = 80) -> list[str]:
    if isinstance(value, str):
        value = [part for part in re.split(r"[,\n;]", value)]
    if not isinstance(value, list):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        text = _clip(item, item_chars)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _campaign(db: Session, campaign_id: Any) -> Campaign:
    campaign = db.get(Campaign, _int(campaign_id, "campaign_id"))
    if campaign is None:
        raise AssistantError(f"Campaign {campaign_id} does not exist")
    return campaign


def _lead_brief(lead: Lead, campaign_names: dict[int, str] | None = None) -> dict:
    people = []
    for person in (lead.decision_makers or [])[:2]:
        if isinstance(person, dict) and person.get("name"):
            title = person.get("title") or ""
            people.append(f"{person['name']}{' · ' + title if title else ''}")
    brief = {
        "id": lead.id,
        "campaign_id": lead.campaign_id,
        "company": lead.company_name,
        "city": ", ".join(part for part in [lead.city, lead.region] if part) or None,
        "score": lead.score,
        "stage": lead.outreach_stage or "new",
        "website": lead.website or None,
        "website_status": lead.website_status,
        "emails": (lead.emails or [])[:2],
        "phones": (lead.phones or [])[:1],
        "people": people,
    }
    if lead.ai_confidence is not None:
        brief["ai_fit"] = round(float(lead.ai_confidence) * 100)
    if campaign_names is not None:
        brief["campaign"] = campaign_names.get(lead.campaign_id)
    return {key: value for key, value in brief.items() if value not in (None, [], "")}


def _normalize_campaign_arg(db: Session, args: dict, context_campaign_id: int | None) -> dict:
    """Accept "this"/"current" or a campaign name where a campaign id is expected."""

    value = args.get("campaign_id")
    if not isinstance(value, str):
        return args
    text = value.strip()
    lowered = text.lower().strip("“”\"' ")
    if not text or text.isdigit() or lowered in {"new", "$new", "created", "all"}:
        return args
    resolved: int | None = None
    if lowered in {"this", "current", "active", "this campaign", "current campaign", "open", "selected"}:
        resolved = context_campaign_id
    else:
        match = db.scalars(select(Campaign.id).where(func.lower(Campaign.name) == lowered)).first()
        if match is None:
            match = db.scalars(select(Campaign.id).where(Campaign.name.ilike(f"%{text}%")).order_by(Campaign.id.desc())).first()
        resolved = match
    if resolved is None:
        # Placeholders such as "PLACEHOLDER" or "<id>": use the open campaign.
        resolved = context_campaign_id
    if resolved is not None:
        return {**args, "campaign_id": resolved}
    return args


def _campaign_names(db: Session) -> dict[int, str]:
    return dict(db.execute(select(Campaign.id, Campaign.name)).all())


# --------------------------------------------------------------------------- #
# Read tools (run automatically)
# --------------------------------------------------------------------------- #

def tool_workspace_overview(db: Session, args: dict) -> dict:
    total_leads = db.scalar(select(func.count(Lead.id))) or 0
    stage_rows = db.execute(select(Lead.outreach_stage, func.count(Lead.id)).group_by(Lead.outreach_stage)).all()
    running = db.scalars(select(DiscoveryJob).where(DiscoveryJob.status.in_(["queued", "running"]))).all()
    names = _campaign_names(db)
    usage = ai_status().get("usage_today", [])
    return {
        "campaigns": len(names),
        "total_leads": total_leads,
        "pipeline": {STAGE_LABELS.get(stage or "new", stage): count for stage, count in stage_rows},
        "running_jobs": [{"job_id": job.id, "campaign": names.get(job.campaign_id), "status": job.status} for job in running],
        "ai_usage_today": [
            {"provider": item.get("provider"), "requests": item.get("requests"), "free_daily_limit": item.get("daily_limit")}
            for item in usage
        ],
    }


def tool_list_campaigns(db: Session, args: dict) -> dict:
    counts = dict(db.execute(select(Lead.campaign_id, func.count(Lead.id)).group_by(Lead.campaign_id)).all())
    campaigns = db.scalars(select(Campaign).order_by(Campaign.created_at.desc())).all()
    return {"campaigns": [
        {
            "id": c.id, "name": c.name, "industry": c.industry, "location": c.location,
            "status": c.status, "leads": int(counts.get(c.id, 0)),
        }
        for c in campaigns
    ]}


def tool_campaign_details(db: Session, args: dict) -> dict:
    from app.api.routes.campaigns import campaign_insights  # local import avoids a cycle

    campaign = _campaign(db, args.get("campaign_id"))
    insights = campaign_insights(campaign.id, days=30, db=db)
    jobs = db.scalars(
        select(DiscoveryJob).where(DiscoveryJob.campaign_id == campaign.id).order_by(DiscoveryJob.created_at.desc()).limit(3)
    ).all()
    targeting = {k: v for k, v in (campaign.targeting or {}).items() if v not in (None, [], "", False)}
    return {
        "id": campaign.id,
        "name": campaign.name,
        "industry": campaign.industry,
        "location": campaign.location,
        "description": _clip(campaign.description, 300) or None,
        "status": campaign.status,
        "targeting": targeting,
        "total_leads": insights["total"],
        "added_today": insights["added_today"],
        "ai_analyzed": insights["ai_analyzed"],
        "pipeline": insights["pipeline"],
        "reply_rate_percent": insights["reply_rate"],
        "top_cities": insights["top_cities"],
        "website_status_counts": insights["website"],
        "recent_jobs": [
            {"id": j.id, "status": j.status, "found": j.discovered_count, "new": j.inserted_count,
             "created": j.created_at.isoformat() if j.created_at else None, "error": _clip(j.error_message, 120) or None}
            for j in jobs
        ],
    }


def tool_search_leads(db: Session, args: dict) -> dict:
    query = select(Lead)
    if args.get("campaign_id") not in (None, "", "all"):
        query = query.where(Lead.campaign_id == _campaign(db, args["campaign_id"]).id)
    text = _clip(args.get("text"), 80)
    if text:
        term = f"%{text}%"
        query = query.where(or_(Lead.company_name.ilike(term), Lead.description.ilike(term), Lead.industry.ilike(term), Lead.domain.ilike(term)))
    city = _clip(args.get("city"), 60)
    if city:
        query = query.where(or_(Lead.city.ilike(f"%{city}%"), Lead.region.ilike(f"%{city}%")))
    stage = str(args.get("stage") or "").strip().lower()
    if stage:
        if stage not in OUTREACH_STAGES:
            raise AssistantError(f"stage must be one of {', '.join(OUTREACH_STAGES)}")
        query = query.where(Lead.outreach_stage == stage)
    if args.get("min_score") not in (None, ""):
        query = query.where(Lead.score >= _int(args.get("min_score"), "min_score"))
    website = str(args.get("website") or "").strip().lower()
    if website:
        if website not in WEBSITE_FILTERS:
            raise AssistantError(f"website must be one of {', '.join(WEBSITE_FILTERS)}")
        query = query.where(Lead.website_status.in_(WEBSITE_FILTERS[website]))
    if args.get("ai_fit") is True:
        query = query.where(Lead.ai_industry_match.is_(True))

    sort = str(args.get("sort") or "score").lower()
    order = Lead.created_at.desc() if sort == "newest" else Lead.score.desc()
    limit = max(1, min(_int(args.get("limit") or 10, "limit"), 25))
    candidates = db.scalars(query.order_by(order, Lead.company_name.asc()).limit(400)).all()

    has_email = args.get("has_email")
    has_phone = args.get("has_phone")
    has_person = args.get("has_decision_maker")
    filtered = [
        lead for lead in candidates
        if (has_email is None or bool(lead.emails) == bool(has_email))
        and (has_phone is None or bool(lead.phones) == bool(has_phone))
        and (has_person is None or bool(lead.decision_makers) == bool(has_person))
    ]
    names = _campaign_names(db)
    return {
        "matches": len(filtered),
        "showing": min(limit, len(filtered)),
        "leads": [_lead_brief(lead, names) for lead in filtered[:limit]],
    }


def tool_lead_details(db: Session, args: dict) -> dict:
    lead = db.get(Lead, _int(args.get("lead_id"), "lead_id"))
    if lead is None:
        raise AssistantError(f"Lead {args.get('lead_id')} does not exist")
    detail = _lead_brief(lead, _campaign_names(db))
    detail.update({
        "address": lead.address,
        "industry": lead.industry,
        "description": _clip(lead.description, 400) or None,
        "website_note": _clip(lead.website_status_reason, 200) or None,
        "employees": lead.employee_range or lead.employee_count,
        "decision_makers": [
            {k: p.get(k) for k in ("name", "title", "email", "linkedin_url") if p.get(k)}
            for p in (lead.decision_makers or [])[:5] if isinstance(p, dict)
        ],
        "ai_summary": lead.ai_summary,
        "ai_fit_reason": lead.ai_fit_reason,
        "ai_icebreaker": lead.ai_icebreaker,
        "outreach_note": lead.outreach_note,
    })
    return {key: value for key, value in detail.items() if value not in (None, [], "")}


def tool_recent_jobs(db: Session, args: dict) -> dict:
    query = select(DiscoveryJob).order_by(DiscoveryJob.created_at.desc()).limit(8)
    if args.get("campaign_id") not in (None, ""):
        query = query.where(DiscoveryJob.campaign_id == _campaign(db, args["campaign_id"]).id)
    names = _campaign_names(db)
    return {"jobs": [
        {"id": j.id, "campaign_id": j.campaign_id, "campaign": names.get(j.campaign_id), "status": j.status,
         "requested": j.requested_limit, "found": j.discovered_count, "new": j.inserted_count,
         "providers": j.providers_used, "created": j.created_at.isoformat() if j.created_at else None,
         "error": _clip(j.error_message, 160) or None}
        for j in db.scalars(query).all()
    ]}


def tool_data_providers(db: Session, args: dict) -> dict:
    from app.api.routes.system import _provider_catalog

    return {"providers": [
        {"name": p["name"], "category": p["category"], "ready": p["status"] == "ready", "pricing": _clip(p.get("pricing"), 110)}
        for p in _provider_catalog() if p.get("implemented")
    ]}


# --------------------------------------------------------------------------- #
# Write tools (need the user's approval)
# --------------------------------------------------------------------------- #

def _targeting(raw: Any, base: dict | None = None) -> dict:
    from app.schemas.entities import CampaignTargeting

    targeting = dict(base or {})
    raw = raw if isinstance(raw, dict) else {}
    for key in ("states", "cities", "keywords", "excluded_keywords", "decision_maker_titles", "industries", "sub_industries", "zip_codes"):
        if key in raw:
            targeting[key] = _str_list(raw.get(key), 50, 80)
    if "states" in targeting:
        targeting["states"] = [s.upper() if len(s) <= 3 else s for s in targeting["states"]]
    if raw.get("country"):
        targeting["country"] = _clip(raw["country"], 120)
    if "require_website" in raw:
        targeting["require_website"] = bool(raw["require_website"])
    if raw.get("radius_miles"):
        targeting["radius_miles"] = max(1, min(_int(raw["radius_miles"], "radius_miles"), 100))
    return CampaignTargeting.model_validate(targeting).model_dump()


def _campaign_payload(args: dict, base: Campaign | None = None):
    from app.schemas.entities import CampaignCreate

    values = {
        "name": _clip(args.get("name") or (base.name if base else ""), 160),
        "industry": _clip(args.get("industry") or (base.industry if base else ""), 100),
        "location": _clip(args.get("location") or (base.location if base else ""), 180),
        "description": (_clip(args["description"], 3000) if args.get("description") else (base.description if base else None)),
        "targeting": _targeting(args.get("targeting"), (base.targeting or {}) if base else None),
    }
    if not values["name"] and values["industry"]:
        values["name"] = f"{values['location'].split(',')[0]} {values['industry']}".strip()
    try:
        return CampaignCreate.model_validate(values)
    except Exception as exc:  # pydantic ValidationError -> readable message
        raise AssistantError(f"Campaign details are incomplete: {str(exc).splitlines()[0]}") from exc


def _discovery_providers(requested: Any) -> list[str]:
    from app.api.routes.system import _provider_catalog

    ready = {p["name"] for p in _provider_catalog() if p.get("status") == "ready"}
    available = set(FREE_DISCOVERY_PROVIDERS) | {name for name in ("Geoapify", "Foursquare Places") if name in ready}
    chosen = [name for name in _str_list(requested, 4) if name in ALL_DISCOVERY_PROVIDERS]
    chosen = [name for name in chosen if name in available]
    return chosen or ["OpenStreetMap / Overpass"]


def _resolve_campaign_id(args: dict, created_campaign_id: int | None) -> int:
    value = args.get("campaign_id")
    if isinstance(value, str) and value.strip().lower() in {"new", "$new", "created"}:
        if created_campaign_id is None:
            raise AssistantError("Create the campaign first, then run this step")
        return created_campaign_id
    return _int(value, "campaign_id")


def run_write_tool(
    db: Session,
    background: BackgroundTasks,
    tool: str,
    args: dict,
    created_campaign_id: int | None = None,
    user: Any = None,
) -> dict:
    """Execute one approved action. Returns ``{message, campaign_id?, open?}``."""

    from app.api.routes import campaigns as routes
    from app.schemas.entities import DiscoveryRequest, LeadOutreachUpdate

    try:
        if tool == "create_campaign":
            created = routes.create_campaign(_campaign_payload(args), db=db)
            return {"message": f"Created campaign “{created.name}”.", "campaign_id": created.id, "created_campaign_id": created.id,
                    "open": {"view": "overview", "campaign_id": created.id}}

        if tool == "update_campaign":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            updated = routes.update_campaign(campaign.id, _campaign_payload(args, base=campaign), db=db)
            return {"message": f"Updated “{updated.name}”.", "campaign_id": updated.id}

        if tool == "set_campaign_status":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            status = str(args.get("status") or "").lower()
            if status not in {"active", "paused", "archived"}:
                raise AssistantError("status must be active, paused or archived")
            campaign.status = status
            campaign.updated_at = datetime.now(timezone.utc)
            db.commit()
            return {"message": f"“{campaign.name}” is now {status}.", "campaign_id": campaign.id}

        if tool == "start_discovery":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            busy = db.scalar(select(func.count(DiscoveryJob.id)).where(
                DiscoveryJob.campaign_id == campaign.id, DiscoveryJob.status.in_(["queued", "running", "cancelling"])))
            if busy:
                raise AssistantError(f"“{campaign.name}” already has a discovery job running")
            limit = max(1, min(_int(args.get("limit") or 50, "limit"), ASSISTANT_DISCOVERY_MAX))
            payload = DiscoveryRequest(limit=limit, locations=_str_list(args.get("locations"), 10, 120), providers=_discovery_providers(args.get("providers")))
            job = routes.start_discovery(campaign.id, payload, background, db=db)
            return {"message": f"Started discovery for “{campaign.name}” (up to {limit} companies via {', '.join(payload.providers)}).",
                    "campaign_id": campaign.id, "job_id": job.id, "open": {"view": "activity", "campaign_id": campaign.id}}

        if tool == "ai_analyze":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            limit = max(1, min(_int(args.get("limit") or 40, "limit"), 40))
            report = routes.ai_analyze_campaign(campaign.id, limit=limit, force=bool(args.get("force")), db=db)
            analyzed = int(report.get("analyzed") or 0)
            skipped = int(report.get("skipped_unchanged") or 0)
            extra = f" ({skipped} unchanged lead(s) skipped)" if skipped else ""
            if not analyzed and report.get("errors"):
                raise AssistantError(f"AI analysis failed: {_clip(report['errors'][0], 160)}")
            return {"message": f"AI analysed {analyzed} lead(s) in “{campaign.name}”{extra}.", "campaign_id": campaign.id,
                    "report": {k: v for k, v in report.items() if isinstance(v, (int, float, str))}}

        if tool == "website_check":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            kind = str(args.get("kind") or "check").lower()
            if kind == "check":
                report = routes.check_website_opportunities(campaign.id, limit=100, db=db)
                label = "Checked websites"
            elif kind == "domains":
                report = routes.discover_campaign_official_domains(campaign.id, limit=100, db=db)
                label = "Looked for official domains"
            elif kind == "quality":
                report = routes.analyze_website_opportunities(campaign.id, limit=5, db=db)
                label = "Analysed site quality"
            else:
                raise AssistantError("kind must be check, domains or quality")
            return {"message": f"{label} for “{campaign.name}”.", "campaign_id": campaign.id,
                    "report": {k: v for k, v in report.items() if isinstance(v, (int, float, str))},
                    "open": {"view": "audits", "campaign_id": campaign.id}}

        if tool == "move_leads":
            stage = str(args.get("stage") or "").lower()
            if stage not in OUTREACH_STAGES:
                raise AssistantError(f"stage must be one of {', '.join(OUTREACH_STAGES)}")
            ids = [_int(value, "lead_ids") for value in (args.get("lead_ids") or [])][:100]
            if not ids:
                raise AssistantError("No leads were given")
            leads = db.scalars(select(Lead).where(Lead.id.in_(ids))).all()
            note = _clip(args.get("note"), 2000) or None
            for lead in leads:
                routes.update_lead_outreach(lead.campaign_id, lead.id, LeadOutreachUpdate(stage=stage, note=note), db=db)
            return {"message": f"Moved {len(leads)} lead(s) to {STAGE_LABELS[stage]}.",
                    "campaign_id": leads[0].campaign_id if leads else None}

        if tool == "save_note":
            lead = db.get(Lead, _int(args.get("lead_id"), "lead_id"))
            if lead is None:
                raise AssistantError("That lead does not exist")
            lead.outreach_note = _clip(args.get("note"), 2000) or None
            lead.outreach_updated_at = datetime.now(timezone.utc)
            db.commit()
            return {"message": f"Saved a note on {lead.company_name}.", "campaign_id": lead.campaign_id}

        if tool == "create_client":
            fields = _client_fields(args)
            if not fields.get("name"):
                raise AssistantError("A client needs a name")
            client = signal_svc.create_client(db, fields)
            return {"message": f"Created client profile “{client.name}”.", "client_id": client.id,
                    "open": {"view": "signals"}}

        if tool == "update_client":
            client = _client_arg(db, args)
            fields = _client_fields({k: v for k, v in args.items() if k not in {"client", "client_id"}})
            signal_svc.apply_client_fields(client, fields)
            db.commit()
            return {"message": f"Updated client profile “{client.name}”.", "client_id": client.id}

        if tool == "add_signals_to_campaign":
            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            ids = [_int(value, "signal_ids") for value in (args.get("signal_ids") or [])][:100]
            if not ids:
                raise AssistantError("No signals were given")
            report = signal_svc.add_signals_to_campaign(db, ids, campaign)
            return {"message": f"Added {report['added']} new lead(s) to “{campaign.name}”"
                               + (f" and linked {report['linked']} existing one(s)" if report["linked"] else "") + ".",
                    "campaign_id": campaign.id, "open": {"view": "leads", "campaign_id": campaign.id}}

        if tool == "scan_campaign_signals":
            from app.db.session import SessionLocal

            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            limit = max(1, min(_int(args.get("limit") or 15, "limit"), 40))
            client = _client_arg(db, args)
            background.add_task(signal_svc.scan_campaign_leads, SessionLocal, campaign.id, limit, client.id, False)
            return {"message": f"Scanning the top {limit} leads in “{campaign.name}” for signals. They'll appear in the Signals tab in a minute or two.",
                    "campaign_id": campaign.id, "open": {"view": "signals"}}

        if tool == "create_sequence":
            from app.models import Mailbox
            from app.services import outreach as outreach_svc

            campaign = _campaign(db, _resolve_campaign_id(args, created_campaign_id))
            boxes = [int(m) for m in (args.get("mailbox_ids") or [])] or list(
                db.scalars(select(Mailbox.id).where(Mailbox.status == "active")).all())
            payload = {"name": _clip(args.get("name"), 150) or f"{campaign.name} outreach", "campaign_id": campaign.id,
                       "title_keywords": _str_list(args.get("title_keywords")), "brief": _clip(args.get("brief"), 800),
                       "mailbox_ids": boxes}
            if args.get("client"):
                payload["client_id"] = _client_arg(db, args).id
            if isinstance(args.get("steps"), list):
                payload["steps"] = args["steps"]
            try:
                sequence = outreach_svc.save_sequence(db, payload)
            except outreach_svc.OutreachError as exc:
                raise AssistantError(str(exc)) from exc
            note = "" if boxes else " Connect an inbox in the Outreach tab before sending."
            return {"message": f"Created sequence “{sequence.name}” (#{sequence.id}).{note}", "campaign_id": campaign.id,
                    "sequence_id": sequence.id, "open": {"view": "outreach"}}

        if tool == "draft_emails":
            from app.models import OutreachSequence
            from app.services import outreach as outreach_svc

            sequence = db.get(OutreachSequence, _int(args.get("sequence_id"), "sequence_id"))
            if sequence is None:
                raise AssistantError("That sequence does not exist")
            limit = max(1, min(_int(args.get("limit") or 15, "limit"), 25))
            try:
                report = outreach_svc.draft_first_emails(db, sequence, limit=limit)
            except outreach_svc.OutreachError as exc:
                raise AssistantError(str(exc)) from exc
            extra = f", skipped {report['skipped_invalid']} bad address(es)" if report["skipped_invalid"] else ""
            return {"message": f"Wrote {report['drafted']} email draft(s) for “{sequence.name}”{extra}. Review and approve "
                               "them in the Outreach tab; nothing is sent until you approve.",
                    "open": {"view": "outreach"}}

        if tool == "cancel_job":
            job = db.get(DiscoveryJob, _int(args.get("job_id"), "job_id"))
            if job is None:
                raise AssistantError("That job does not exist")
            if getattr(user, "role", None) != "owner":
                raise AssistantError("Only the RINGO owner can stop discovery jobs")
            routes.cancel_discovery_job(job.campaign_id, job.id, owner=user, db=db)
            return {"message": f"Asked job #{job.id} to stop.", "campaign_id": job.campaign_id}
    except HTTPException as exc:
        raise AssistantError(str(exc.detail)) from exc
    except signal_svc.SignalError as exc:
        raise AssistantError(str(exc)) from exc

    raise AssistantError(f"Unknown action: {tool}")


def describe_action(db: Session, tool: str, args: dict) -> str:
    """Human-readable one-liner for an approval card. Raises on invalid targets."""

    def name_of(value: Any) -> str:
        if isinstance(value, str) and value.strip().lower() in {"new", "$new", "created"}:
            return "the new campaign"
        return f"“{_campaign(db, value).name}”"

    if tool == "create_campaign":
        payload = _campaign_payload(args)
        extra = []
        targeting = payload.targeting
        if targeting.cities:
            extra.append(f"{len(targeting.cities)} cit{'y' if len(targeting.cities) == 1 else 'ies'}")
        if targeting.decision_maker_titles:
            extra.append(", ".join(targeting.decision_maker_titles[:3]))
        return f"Create campaign “{payload.name}” · {payload.industry} · {payload.location}" + (f" · {' · '.join(extra)}" if extra else "")
    if tool == "update_campaign":
        changed = [key for key in ("name", "industry", "location", "description", "targeting") if args.get(key)]
        return f"Update {name_of(args.get('campaign_id'))} ({', '.join(changed) or 'details'})"
    if tool == "set_campaign_status":
        return f"Set {name_of(args.get('campaign_id'))} to {args.get('status')}"
    if tool == "start_discovery":
        limit = max(1, min(_int(args.get("limit") or 50, "limit"), ASSISTANT_DISCOVERY_MAX))
        return f"Find up to {limit} companies for {name_of(args.get('campaign_id'))} via {', '.join(_discovery_providers(args.get('providers')))}"
    if tool == "ai_analyze":
        return f"Run free AI analysis on up to {min(_int(args.get('limit') or 40, 'limit'), 40)} leads in {name_of(args.get('campaign_id'))}"
    if tool == "website_check":
        labels = {"check": "Check websites", "domains": "Find official domains", "quality": "Analyse site quality"}
        return f"{labels.get(str(args.get('kind') or 'check'), 'Check websites')} for {name_of(args.get('campaign_id'))}"
    if tool == "move_leads":
        ids = [_int(value, "lead_ids") for value in (args.get("lead_ids") or [])][:100]
        names = db.scalars(select(Lead.company_name).where(Lead.id.in_(ids))).all() if ids else []
        if not names:
            raise AssistantError("None of those leads exist")
        stage = STAGE_LABELS.get(str(args.get("stage") or "").lower())
        if not stage:
            raise AssistantError("Unknown pipeline stage")
        shown = ", ".join(names[:3]) + (f" +{len(names) - 3} more" if len(names) > 3 else "")
        return f"Move {len(names)} lead(s) to {stage}: {shown}"
    if tool == "save_note":
        lead = db.get(Lead, _int(args.get("lead_id"), "lead_id"))
        if lead is None:
            raise AssistantError("That lead does not exist")
        return f"Save note on {lead.company_name}: “{_clip(args.get('note'), 80)}”"
    if tool == "cancel_job":
        return f"Stop discovery job #{_int(args.get('job_id'), 'job_id')}"
    if tool == "create_client":
        name = _clip(args.get("name"), 80)
        if not name:
            raise AssistantError("A client needs a name")
        types = signal_svc.clean_signal_types(args.get("signal_types"))
        return f"Create client profile “{name}”" + (f" · signals: {', '.join(types[:5])}" if types else "")
    if tool == "update_client":
        client = _client_arg(db, args)
        changed = [k for k in ("name", "website", "offer", "icp", "signal_types", "keywords", "locations") if args.get(k)]
        return f"Update client “{client.name}” ({', '.join(changed) or 'details'})"
    if tool == "add_signals_to_campaign":
        ids = [_int(value, "signal_ids") for value in (args.get("signal_ids") or [])][:100]
        companies = db.scalars(select(signal_svc.Signal.company).where(signal_svc.Signal.id.in_(ids))).all() if ids else []
        if not companies:
            raise AssistantError("None of those signals exist")
        shown = ", ".join(companies[:3]) + (f" +{len(companies) - 3} more" if len(companies) > 3 else "")
        return f"Add {len(companies)} signal compan{'y' if len(companies) == 1 else 'ies'} to {name_of(args.get('campaign_id'))}: {shown}"
    if tool == "scan_campaign_signals":
        limit = max(1, min(_int(args.get("limit") or 15, "limit"), 40))
        return f"Check the top {limit} leads in {name_of(args.get('campaign_id'))} for signals (jobs, email setup, funding)"
    if tool == "create_sequence":
        titles = _str_list(args.get("title_keywords"))
        return (f"Create email sequence “{_clip(args.get('name'), 80) or 'Outreach'}” for {name_of(args.get('campaign_id'))}"
                + (f" · titles: {', '.join(titles[:4])}" if titles else ""))
    if tool == "draft_emails":
        limit = max(1, min(_int(args.get("limit") or 15, "limit"), 25))
        return f"Write up to {limit} personalised email drafts for review (nothing is sent)"
    raise AssistantError(f"Unknown action: {tool}")


# --------------------------------------------------------------------------- #
# Signals + live web tools
# --------------------------------------------------------------------------- #

def _signal_brief(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "company": item.get("company"),
        "domain": item.get("domain"),
        "type": item.get("signal_type"),
        "title": _clip(item.get("title"), 110),
        "why": _clip(item.get("why_relevant") or item.get("summary"), 150),
        "date": item.get("published"),
        "source": item.get("source"),
        "strength": item.get("strength"),
        "status": item.get("status"),
        "lead_id": item.get("lead_id"),
    }


def _client_arg(db: Session, args: dict) -> ClientProfile:
    try:
        return signal_svc.resolve_client(db, args.get("client") if args.get("client") not in (None, "") else args.get("client_id"))
    except signal_svc.SignalError as exc:
        raise AssistantError(str(exc)) from exc


def tool_web_search(db: Session, args: dict) -> dict:
    query = _clip(args.get("query"), 380)
    if not query:
        raise AssistantError("query is required")
    days = args.get("days")
    try:
        result = search_web(query, news=bool(args.get("news")), days=int(days) if str(days or "").isdigit() else None,
                            max_results=8)
    except (WebSearchError, httpx.HTTPError) as exc:
        raise AssistantError(f"web search failed: {_clip(exc, 160)}") from exc
    return {
        "provider": result.get("provider"),
        "results": [
            {"title": _clip(r["title"], 140), "url": r["url"], "date": r.get("published"),
             "source": r.get("source"), "snippet": _clip(r.get("snippet"), 260)}
            for r in result.get("results", [])
        ],
    }


def tool_find_signals(db: Session, args: dict) -> dict:
    client = _client_arg(db, args)
    try:
        result = signal_svc.hunt_signals(
            db, client,
            signal_types=args.get("signal_types") or args.get("types"),
            location=_clip(args.get("location"), 120) or None,
            focus=_clip(args.get("focus"), 200) or None,
            days=_int(args.get("days") or 30, "days"),
            limit=max(1, min(_int(args.get("limit") or 12, "limit"), 30)),
        )
    except signal_svc.SignalError as exc:
        raise AssistantError(str(exc)) from exc
    except AIUnavailableError as exc:
        raise AssistantError(f"free AI is busy: {_clip(exc, 120)}") from exc
    return {
        "client": result["client"],
        "searched": result["queries"],
        "results_read": result["results_read"],
        "new_signals": result["new"],
        "already_known": result["duplicates"],
        "signals": result["signals"],
        "saved_to": "Signals tab",
    }


def tool_check_company(db: Session, args: dict) -> dict:
    client = _client_arg(db, args)
    try:
        result = signal_svc.check_company(_clip(args.get("company"), 200) or None, _clip(args.get("website"), 300) or None)
    except signal_svc.SignalError as exc:
        raise AssistantError(str(exc)) from exc
    saved = signal_svc.save_signals(db, client.id, result["signals"], found_by="company_check")
    names = {client.id: client.name}
    saved_by_key = {(s.signal_type, s.title): signal_svc.signal_dict(s, names) for s in saved}
    signals = [saved_by_key.get((item["signal_type"], item["title"]), item) for item in result["signals"]]
    return {"company": result["company"], "domain": result["domain"], "facts": result["facts"], "signals": signals}


def tool_list_clients(db: Session, args: dict) -> dict:
    counts = signal_svc.signal_counts(db)
    return {"clients": [
        {k: v for k, v in signal_svc.client_dict(c, counts).items()
         if k in {"id", "name", "website", "offer", "icp", "signal_types", "keywords", "locations", "is_self",
                  "signals_total", "signals_new"}}
        for c in signal_svc.list_clients(db)
    ]}


def tool_list_signals(db: Session, args: dict) -> dict:
    client_id = _client_arg(db, args).id if (args.get("client") or args.get("client_id")) else None
    status = str(args.get("status") or "").lower() or None
    if status and status not in signal_svc.STATUSES | {"all"}:
        status = None
    rows = signal_svc.list_signals(
        db, client_id=client_id, status=status,
        signal_type=str(args.get("signal_type") or "").lower() or None,
        campaign_id=_int(args["campaign_id"], "campaign_id") if args.get("campaign_id") else None,
        limit=max(1, min(_int(args.get("limit") or 15, "limit"), 30)),
    )
    names = {c.id: c.name for c in db.scalars(select(ClientProfile))}
    return {"signals": [signal_svc.signal_dict(s, names) for s in rows]}


def tool_outreach_overview(db: Session, args: dict) -> dict:
    from app.models import Mailbox, OutreachSequence
    from app.services import outreach as outreach_svc

    boxes = [{"id": b.id, "email": b.email, "provider": b.provider, "status": b.status,
              "sent_today": outreach_svc.mailbox_dict(b)["sent_today"], "daily_limit": b.daily_limit}
             for b in db.scalars(select(Mailbox)).all()]
    sequences = [{k: v for k, v in outreach_svc.sequence_dict(db, seq).items()
                  if k in ("id", "name", "campaign_id", "campaign_name", "client_name", "title_keywords", "counts", "status")}
                 for seq in db.scalars(select(OutreachSequence).where(OutreachSequence.status != "archived")).all()]
    return {"stats": outreach_svc.overview(db), "mailboxes": boxes, "sequences": sequences[:20]}


def _client_fields(args: dict) -> dict:
    fields = {}
    for key in ("name", "website", "offer", "icp", "notes"):
        if args.get(key) not in (None, ""):
            fields[key] = _clip(args[key], 3000)
    for key in ("signal_types", "keywords", "locations"):
        if args.get(key) not in (None, ""):
            fields[key] = args[key]
    return fields


# --------------------------------------------------------------------------- #
# Tool registry and prompt
# --------------------------------------------------------------------------- #

READ_TOOLS: dict[str, Callable[[Session, dict], dict]] = {
    "workspace_overview": tool_workspace_overview,
    "list_campaigns": tool_list_campaigns,
    "campaign_details": tool_campaign_details,
    "search_leads": tool_search_leads,
    "lead_details": tool_lead_details,
    "recent_jobs": tool_recent_jobs,
    "data_providers": tool_data_providers,
    "web_search": tool_web_search,
    "find_signals": tool_find_signals,
    "check_company": tool_check_company,
    "list_clients": tool_list_clients,
    "list_signals": tool_list_signals,
    "outreach_overview": tool_outreach_overview,
}
WRITE_TOOLS = {"create_campaign", "update_campaign", "set_campaign_status", "start_discovery", "ai_analyze",
               "website_check", "move_leads", "save_note", "cancel_job",
               "create_client", "update_client", "add_signals_to_campaign", "scan_campaign_signals",
               "create_sequence", "draft_emails"}
CLIENT_TOOLS = {"open_view", "open_lead", "export_csv", "draft_email"}

SYSTEM_PROMPT = """You are RINGO AI, the built-in assistant of RINGO, a B2B prospecting app for a sales agency.
You help the user find companies, find buying signals on the live internet, manage campaigns and work their outreach pipeline. Today is {today}.
RINGO is the user's own outbound agency (ringooutbound.com). The user also runs signal hunting for their B2B clients; each has a client profile (what they sell, who they target).
{context}

Reply ONLY with a JSON object: {{"reply": "<message for the user>", "calls": [{{"tool": "<name>", "args": {{...}}}}]}}

TOOLS
Lookups (run instantly; you then see the result and answer):
- workspace_overview {{}}: totals, pipeline, running jobs, free AI usage today
- list_campaigns {{}}: every campaign with id, industry, location, lead count
- campaign_details {{campaign_id}}: targeting, pipeline counts, reply rate, top cities, website status counts, recent jobs
- search_leads {{campaign_id?, text?, city?, stage?, min_score?, website?: none|broken|weak|issues|working|unchecked, has_email?, has_phone?, has_decision_maker?, ai_fit?, sort?: score|newest, limit? (max 25)}}
- lead_details {{lead_id}}: full lead incl. decision-makers, AI summary and icebreaker
- recent_jobs {{campaign_id?}}: discovery job history
- data_providers {{}}: which data sources are ready and their pricing
- web_search {{query, news?: true|false, days?}}: search the live internet (free). Use it for any question about companies, people, news or markets outside RINGO's database.
- find_signals {{client?: id|name|"ringo" (default ringo), signal_types?: [hiring|funding|expansion|leadership|launch|contract|intent], location?, focus?: "segment, e.g. SaaS 20-200 employees", days? (default 30), limit? (max 30)}}: hunt the web for companies showing buying signals for RINGO or a client. Results are saved to the Signals tab automatically. Slow (~20s): call it at most once per reply.
- check_company {{company?, website?, client?}}: signals for ONE company: open jobs (job boards), email setup (SPF/DMARC), tech stack, SEC Form D funding, recent news. Saved to the Signals tab.
- list_clients {{}}: client profiles (RINGO + B2B clients)
- list_signals {{client?, status?: new|saved|added|dismissed, signal_type?, campaign_id?, limit?}}
- outreach_overview {{}}: connected inboxes (sent today / daily limit), email sequences with draft/sent/replied counts
Actions (the user must approve them; they do NOT run until approved):
- create_campaign {{name, industry, location, description?, targeting?: {{country?, states?, cities?, keywords?, excluded_keywords?, decision_maker_titles?, require_website?}}}}
- update_campaign {{campaign_id, name?, industry?, location?, description?, targeting?}} (targeting keys you pass replace those lists)
- set_campaign_status {{campaign_id, status: active|paused|archived}}
- start_discovery {{campaign_id, limit? (default 50, max 200), locations?: [..], providers?: [..]}} free sources: "OpenStreetMap / Overpass", "Overture Maps"
- ai_analyze {{campaign_id, limit? (max 40)}}: free AI fit check, summary and icebreaker per lead
- website_check {{campaign_id, kind: check|domains|quality}}
- move_leads {{lead_ids: [..], stage: new|contacted|replied|meeting|won|lost, note?}}
- save_note {{lead_id, note}}
- cancel_job {{job_id}}
- create_client {{name, website?, offer: "what they sell", icp: "who buys it", signal_types?: [..], keywords?: [..], locations?: [..]}}
- update_client {{client, name?, website?, offer?, icp?, signal_types?, keywords?, locations?}}
- add_signals_to_campaign {{signal_ids: [..], campaign_id}}: turn signal companies into campaign leads
- scan_campaign_signals {{campaign_id, limit? (max 40), client?}}: check a campaign's top leads for signals in the background
- create_sequence {{campaign_id, name, title_keywords?: ["owner","ceo",..], brief?: "goal / offer angle / CTA", client?, steps?: [{{wait_days, goal}}]}}: email sequence that targets people by job title (uses all connected inboxes)
- draft_emails {{sequence_id (or "new" right after create_sequence), limit? (max 25)}}: AI writes personalised drafts for review
UI (run in the browser instantly):
- open_view {{view: overview|campaigns|leads|pipeline|audits|activity|providers|settings|signals|outreach|autopilot, campaign_id?}}
- open_lead {{lead_id}}
- export_csv {{campaign_id}}

RULES
1. Never invent campaigns, leads, numbers or ids. Look them up first with lookup tools. If you need data, return only lookup calls (reply may be empty); you will get the results and can then answer. Never put placeholders in args: if a call needs an id you don't know yet, make the lookup first and the dependent call in the next step.
2. To change anything, propose action calls with real ids. In "reply" say briefly what you prepared and that the user can approve it. Do not claim an action is done.
3. To create a campaign and act on it in the same turn, use "campaign_id": "new" in the follow-up actions.
4. When creating campaigns, fill targeting thoughtfully (cities in the area, keywords, decision_maker_titles such as Owner/CEO/President, excluded_keywords for chains/franchises).
5. Prefer free tools. Never suggest paid services. Nothing can be deleted through you; tell the user to use the Leads page for deletions.
6. If the request is unclear and a wrong guess would waste work, ask one short question instead of acting.
7. If the user asks for an email or message, write it in "reply" using the lead's real details (and its AI icebreaker if present).
8. Signals: "my company", "us", "RINGO" mean client "ringo". If the user wants signals for a client with no profile (check list_clients), propose create_client with a thoughtful offer, icp and signal_types, and say you'll hunt once it's approved. When you report signals give company, what happened, date and source, and offer to add them to a campaign (add_signals_to_campaign with the signal ids). Never invent signals: only report what the tools returned.
9. Be concise and friendly. Plain text; "- " bullets and **bold** are fine. When listing leads include company, city and score. Max {max_calls} calls per reply.
10. Email outreach: you can create sequences and write drafts, but you can never send or approve emails. The user reviews and clicks Send in the Outreach tab. Leads can be imported from CSV/Excel/Google Sheets with the Import button on the Prospects page.
"""


def _context_text(db: Session, context: dict) -> str:
    lines = []
    campaign_id = context.get("campaign_id")
    if campaign_id:
        campaign = db.get(Campaign, int(campaign_id)) if str(campaign_id).isdigit() else None
        if campaign:
            lines.append(f"The user currently has this campaign open: campaign_id={campaign.id} “{campaign.name}” ({campaign.industry}, {campaign.location}). "
                         f"When they say “this campaign” use campaign_id {campaign.id} directly; no lookup is needed.")
    if context.get("view"):
        lines.append(f"They are on the {context['view']} page.")
    user = context.get("user_name")
    if user:
        lines.append(f"The user's name is {user}.")
    return " ".join(lines)


def _history_text(messages: list[dict]) -> str:
    rows = []
    for message in messages[-MAX_HISTORY_MESSAGES:]:
        role = str(message.get("role") or "user").lower()
        content = _clip(message.get("content"), MAX_MESSAGE_CHARS)
        if not content:
            continue
        label = {"user": "USER", "assistant": "RINGO AI", "tool": "ACTION RESULT"}.get(role, "USER")
        rows.append(f"{label}: {content}")
    return "\n".join(rows)


def _normalize_calls(data: Any) -> tuple[str, list[dict]]:
    if not isinstance(data, dict):
        return "", []
    reply = str(data.get("reply") or data.get("message") or "").strip()
    raw_calls = data.get("calls") or data.get("tool_calls") or data.get("actions") or []
    calls: list[dict] = []
    if isinstance(raw_calls, list):
        for item in raw_calls[:MAX_CALLS_PER_STEP]:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or item.get("name") or "").strip()
            args = item.get("args") or item.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if tool and isinstance(args, dict):
                calls.append({"tool": tool, "args": args})
    return reply, calls


def _client_action(db: Session, tool: str, args: dict) -> dict | None:
    if tool == "open_view":
        view = str(args.get("view") or "").lower()
        if view not in VIEWS:
            return None
        payload: dict[str, Any] = {"tool": tool, "view": view}
        if args.get("campaign_id") not in (None, ""):
            payload["campaign_id"] = _campaign(db, args["campaign_id"]).id
        return payload
    if tool == "open_lead":
        lead = db.get(Lead, _int(args.get("lead_id"), "lead_id"))
        return {"tool": tool, "lead_id": lead.id, "campaign_id": lead.campaign_id} if lead else None
    if tool == "export_csv":
        return {"tool": tool, "campaign_id": _campaign(db, args.get("campaign_id")).id}
    return None


def run_assistant(db: Session, messages: list[dict], context: dict | None = None) -> dict:
    """Run one assistant turn. Returns reply text, proposed actions and lookups used."""

    context = context or {}
    raw_context_id = context.get("campaign_id")
    context_campaign_id = int(raw_context_id) if str(raw_context_id or "").isdigit() else None
    system = SYSTEM_PROMPT.format(
        today=datetime.now(timezone.utc).strftime("%A %d %B %Y"),
        context=_context_text(db, context),
        max_calls=MAX_CALLS_PER_STEP,
    )
    history = _history_text(messages)
    scratch: list[str] = []
    lookups: list[dict] = []
    leads_seen: dict[int, dict] = {}
    signals_seen: dict[int, dict] = {}
    model = ""
    reply = ""
    calls: list[dict] = []

    for step in range(MAX_STEPS):
        user = history
        if scratch:
            user += "\n\nLOOKUP RESULTS (only you can see these):\n" + "\n".join(scratch)
            user += "\n\nNow answer the user's last message using these results (or make more calls if truly needed)."
        last_step = step == MAX_STEPS - 1
        if last_step:
            user += "\nThis is your final step: do not call lookup tools again."
        data, model = complete_json(system, user, max_tokens=2600)
        reply, calls = _normalize_calls(data)
        calls = [{**call, "args": _normalize_campaign_arg(db, call["args"], context_campaign_id)} for call in calls]
        reads = [call for call in calls if call["tool"] in READ_TOOLS]
        if not reads or last_step:
            calls = [call for call in calls if call["tool"] not in READ_TOOLS]
            break
        for call in reads:
            try:
                result = READ_TOOLS[call["tool"]](db, call["args"])
                status = "ok"
            except AssistantError as exc:
                result = {"error": str(exc)}
                status = "error"
            except Exception as exc:  # noqa: BLE001 - a broken lookup must not crash the chat
                db.rollback()
                result = {"error": f"lookup failed ({type(exc).__name__})"}
                status = "error"
            for lead in result.get("leads", []) if isinstance(result, dict) else []:
                leads_seen[lead["id"]] = lead
            model_view = result
            if isinstance(result, dict) and isinstance(result.get("signals"), list):
                for item in result["signals"]:
                    if isinstance(item, dict) and item.get("id"):
                        signals_seen[item["id"]] = item
                model_view = {**result, "signals": [_signal_brief(item) for item in result["signals"][:20]]}
            text = json.dumps(model_view, default=str, ensure_ascii=False)
            if len(text) > MAX_TOOL_RESULT_CHARS:
                text = text[:MAX_TOOL_RESULT_CHARS] + "…(truncated)"
            scratch.append(f"{call['tool']}({json.dumps(call['args'], ensure_ascii=False)}) -> {text}")
            lookups.append({"tool": call["tool"], "status": status, "label": _lookup_label(call["tool"], call["args"], result)})

    actions: list[dict] = []
    client_actions: list[dict] = []
    problems: list[str] = []
    for index, call in enumerate(calls):
        tool, args = call["tool"], call["args"]
        try:
            if tool in WRITE_TOOLS:
                actions.append({"id": f"a{index + 1}", "tool": tool, "args": args, "summary": describe_action(db, tool, args)})
            elif tool in CLIENT_TOOLS:
                action = _client_action(db, tool, args)
                if action:
                    client_actions.append(action)
        except AssistantError as exc:
            problems.append(f"I couldn't prepare “{tool.replace('_', ' ')}”: {exc}.")

    if problems:
        reply = (reply + "\n\n" if reply else "") + "\n".join(problems)
    if not reply:
        reply = "Here's what I prepared." if actions else "Done."

    mentioned = [lead for lead_id, lead in leads_seen.items() if str(lead.get("company", "")) and str(lead["company"]) in reply]
    return {
        "reply": reply,
        "actions": actions,
        "client_actions": client_actions,
        "lookups": lookups,
        "leads": (mentioned or list(leads_seen.values()))[:12],
        "signals": sorted(signals_seen.values(), key=lambda item: -(item.get("strength") or 0))[:15],
        "model": model,
    }


def _lookup_label(tool: str, args: dict, result: Any) -> str:
    if isinstance(result, dict) and result.get("error"):
        return f"{tool.replace('_', ' ')} failed: {result['error']}"
    if tool == "search_leads":
        return f"Searched leads · {result.get('matches', 0)} match(es)"
    if tool == "list_campaigns":
        return f"Read {len(result.get('campaigns', []))} campaign(s)"
    if tool == "campaign_details":
        return f"Read “{result.get('name')}” stats"
    if tool == "lead_details":
        return f"Opened {result.get('company')}"
    if tool == "recent_jobs":
        return f"Read {len(result.get('jobs', []))} discovery job(s)"
    if tool == "data_providers":
        return "Checked data sources"
    if tool == "web_search":
        return f"Searched the web for “{_clip(args.get('query'), 50)}” · {len(result.get('results', []))} result(s)"
    if tool == "find_signals":
        return f"Hunted signals for {result.get('client')} · read {result.get('results_read', 0)} pages · {result.get('new_signals', 0)} new"
    if tool == "check_company":
        return f"Checked {result.get('company') or result.get('domain')} · {len(result.get('signals', []))} signal(s)"
    if tool == "list_clients":
        return f"Read {len(result.get('clients', []))} client profile(s)"
    if tool == "list_signals":
        return f"Read {len(result.get('signals', []))} saved signal(s)"
    if tool == "outreach_overview":
        return f"Read outreach · {len(result.get('mailboxes', []))} inbox(es), {len(result.get('sequences', []))} sequence(s)"
    return "Read workspace overview"


def execute_actions(
    db: Session,
    background: BackgroundTasks,
    actions: list[dict],
    created_campaign_id: int | None = None,
    user: Any = None,
) -> dict:
    """Run approved actions in order, resolving ``campaign_id: "new"``."""

    results = []
    created_sequence_id: int | None = None
    for action in actions[:10]:
        tool = str(action.get("tool") or "")
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        if tool not in WRITE_TOOLS:
            results.append({"id": action.get("id"), "ok": False, "message": f"Unknown action {tool}"})
            continue
        try:
            if tool == "draft_emails" and str(args.get("sequence_id") or "").strip().lower() in {"new", "$new", "created"}:
                if not created_sequence_id:
                    raise AssistantError("Create the sequence first")
                args = {**args, "sequence_id": created_sequence_id}
            outcome = run_write_tool(db, background, tool, args, created_campaign_id, user=user)
            if outcome.get("sequence_id"):
                created_sequence_id = outcome["sequence_id"]
            if outcome.get("created_campaign_id"):
                created_campaign_id = outcome["created_campaign_id"]
            results.append({"id": action.get("id"), "ok": True, **outcome})
        except AssistantError as exc:
            db.rollback()
            results.append({"id": action.get("id"), "ok": False, "message": str(exc)})
        except AIUnavailableError as exc:
            db.rollback()
            results.append({"id": action.get("id"), "ok": False, "message": f"AI is busy right now: {_clip(exc, 160)}"})
    return {"results": results, "created_campaign_id": created_campaign_id}
