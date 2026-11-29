"""Manual two-way sync between RINGO SCRAPER and RINGO CRM (Supabase).

Nothing here runs on a timer. A person presses "Send to CRM" or "Sync from CRM".

The CRM side is a set of add-only `ringo_*` database functions (see apps/api/crm/supabase_ringo_sync.sql)
called through Supabase's REST API with the public anon key plus a shared secret.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Campaign, CrmLink, Lead, OutreachMessage, Signal
from app.services import outreach as outreach_svc

MAX_LEADS_PER_PUSH = 2000
CHUNK = 400

# CRM status -> what the scraper does
LOST_STATUSES = {"not_interested", "do_not_call", "disqualified"}
MEETING_STATUSES = {"meeting_booked"}
HANDLED_STATUSES = {"interested", "callback", "qualified", "connected"}
HOLD_STATUSES = LOST_STATUSES | MEETING_STATUSES | HANDLED_STATUSES  # stop emailing this person
STAGE_ORDER = ["new", "contacted", "replied", "meeting", "won"]


class CrmError(RuntimeError):
    pass


def configured() -> bool:
    return bool(settings.crm_supabase_url.strip() and settings.crm_supabase_anon_key.strip()
                and len(settings.crm_sync_secret.strip()) >= 32)


def missing_settings() -> list[str]:
    out = []
    if not settings.crm_supabase_url.strip():
        out.append("CRM_SUPABASE_URL")
    if not settings.crm_supabase_anon_key.strip():
        out.append("CRM_SUPABASE_ANON_KEY")
    if len(settings.crm_sync_secret.strip()) < 32:
        out.append("CRM_SYNC_SECRET (at least 32 characters)")
    return out


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ transport

def _auth_headers(key: str) -> dict[str, str]:
    """Supabase accepts two kinds of public key:
    * Publishable key (sb_publishable_...): new format, NOT a JWT -> send only in the apikey header.
    * Legacy anon key (eyJ...): a JWT -> apikey + Authorization: Bearer (the classic pattern).
    Both run as the anon role, so the CRM functions behave the same either way."""
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _rpc(name: str, params: dict[str, Any], client: httpx.Client | None = None) -> Any:
    if not configured():
        raise CrmError("CRM sync is not set up yet. Add " + ", ".join(missing_settings()) + " in Railway → ringo-api → Variables.")
    url = settings.crm_supabase_url.strip().rstrip("/") + f"/rest/v1/rpc/{name}"
    key = settings.crm_supabase_anon_key.strip()
    headers = _auth_headers(key)
    body = {"p_secret": settings.crm_sync_secret.strip(), **params}
    try:
        if client is not None:
            response = client.post(url, json=body, headers=headers)
        else:
            with httpx.Client(timeout=settings.crm_timeout_seconds) as c:
                response = c.post(url, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise CrmError(f"Could not reach the CRM: {exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        message = ""
        try:
            data = response.json()
            message = str(data.get("message") or data.get("hint") or "")
        except ValueError:
            message = response.text[:200]
        if "not authorized" in message.lower():
            raise CrmError("The CRM refused the sync secret. Check CRM_SYNC_SECRET matches the one set in the CRM.")
        if response.status_code == 404 or "could not find the function" in message.lower():
            raise CrmError("The CRM sync functions are not installed yet (run the RINGO setup script in the CRM).")
        if response.status_code == 401:
            raise CrmError("The CRM rejected the key. Put the Supabase Publishable key (sb_publishable_...) or the legacy anon key in CRM_SUPABASE_ANON_KEY.")
        raise CrmError(message or f"CRM error {response.status_code}")
    return response.json()


# ------------------------------------------------------------------ options

def options() -> dict:
    data = _rpc("ringo_crm_options", {}) or {}
    return {"clients": data.get("clients") or [], "reps": data.get("reps") or []}


# ------------------------------------------------------------------ building CRM rows

def _clean(value: Any, limit: int = 300) -> str | None:
    text = str(value or "").strip()
    return text[:limit] or None


def _first(values: Iterable[Any]) -> str | None:
    for value in values or []:
        text = _clean(value)
        if text:
            return text
    return None


def _state(lead: Lead) -> str | None:
    region = _clean(lead.region, 60)
    return region


def _country(lead: Lead) -> str:
    country = (lead.country or "").strip()
    if not country or country.upper() in {"US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"}:
        return "United States"
    return country[:80]


def person_key(email: str | None, name: str | None) -> str:
    if email:
        return email.strip().lower()[:320]
    if name and name.strip().lower() != "main line":
        return ("name:" + re.sub(r"\s+", " ", name.strip().lower()))[:320]
    return "main"


def _company_extras(db: Session, lead: Lead, campaign: Campaign | None) -> dict:
    """Extra info for the CRM's "Custom Fields" panel: flat ringo_* keys with plain text values."""
    signals = db.scalars(select(Signal).where(Signal.lead_id == lead.id).order_by(Signal.created_at.desc()).limit(3)).all()
    emails_sent = db.scalar(select(func.count()).select_from(OutreachMessage).where(
        OutreachMessage.lead_id == lead.id, OutreachMessage.sent_at.is_not(None))) or 0
    website = None
    if lead.website_status and lead.website_status != "not_checked":
        website = lead.website_status.replace("_", " ") + (f" ({lead.website_status_reason})" if lead.website_status_reason else "")
    extras = {
        "ringo_lead_id": str(lead.id),
        "ringo_campaign": campaign.name if campaign else None,
        "ringo_score": f"{lead.score}/100" if lead.score is not None else None,
        "ringo_ai_summary": lead.ai_summary,
        "ringo_fit_reason": lead.ai_fit_reason,
        "ringo_icebreaker": lead.ai_icebreaker,
        "ringo_website_check": website,
        "ringo_company_emails": " · ".join(str(e) for e in (lead.emails or [])[:5]) or None,
        "ringo_company_phones": " · ".join(str(p) for p in (lead.phones or [])[:5]) or None,
        "ringo_company_linkedin": lead.linkedin_url,
        "ringo_address": lead.address,
        "ringo_revenue": lead.annual_revenue,
        "ringo_signals": " · ".join(f"{s.title}{f' ({s.published})' if s.published else ''}" for s in signals) or None,
        "ringo_emails_sent": str(int(emails_sent)) if emails_sent else None,
        "ringo_sent_at": _now().strftime("%Y-%m-%d"),
    }
    return {k: str(v)[:1500] for k, v in extras.items() if v not in (None, "")}


def _person_line(person: dict) -> str:
    bits = [person["contact_name"]]
    if person.get("job_title"):
        bits[0] += f" ({person['job_title']})"
    bits += [v for v in (person.get("email"), person.get("direct_phone")) if v]
    return " · ".join(bits)


def build_contacts(db: Session, lead: Lead, campaign: Campaign | None, only_email: str | None = None) -> list[dict]:
    """Turn one scraper company into ONE CRM lead row.

    The best decision maker becomes the CRM contact; every other decision maker is listed on the same
    CRM lead (custom fields ``ringo_other_contacts`` / ``ringo_decision_makers``) instead of becoming a
    separate CRM lead. Companies with no named person go in as "Main line".
    The private ``_members`` key lists every person on the row so the sender can link them all to the
    one CRM lead; it is removed before anything is sent to the CRM.
    """

    company_phone = _first(lead.phones)
    company_email = _first(lead.emails)
    extras = _company_extras(db, lead, campaign)
    base = {
        "company_name": _clean(lead.company_name, 240),
        "website": _clean(lead.website, 500),
        "industry": _clean(lead.industry, 120),
        "employee_count": _clean(lead.employee_count or lead.employee_range, 40),
        "city": _clean(lead.city, 120),
        "state": _state(lead),
        "country": _country(lead),
        "tags": [t for t in [campaign.name if campaign else None] if t],
    }
    people: list[dict] = []
    seen: set[str] = set()
    for person in lead.decision_makers or []:
        if not isinstance(person, dict):
            continue
        name = _clean(person.get("name"), 200)
        if not name:
            continue
        email = _clean(person.get("email"), 320)
        email = email.lower() if email and "@" in email else None
        status = str(person.get("email_verification_status") or "").lower()
        if status in {"invalid", "undeliverable"}:
            email = None
        key = person_key(email, name)
        if key in seen:
            continue
        seen.add(key)
        people.append({
            "contact_name": name,
            "job_title": _clean(person.get("title"), 200),
            "email": email,
            "email_verified": status in {"valid", "deliverable", "verified"},
            "direct_phone": _clean(person.get("phone"), 60),
            "linkedin_url": _clean(person.get("linkedin_url"), 500),
            "key": key,
        })

    custom = dict(extras)
    if not people:
        row = {**base, "contact_name": "Main line", "email": company_email, "phone": company_phone,
               "custom_fields": custom}
        key = person_key(company_email, "Main line")
        members = [{"key": key, "contact_name": "Main line", "email": company_email}]
    else:
        wanted = (only_email or "").strip().lower()
        primary = next((p for p in people if wanted and p["email"] == wanted), None) or \
            next((p for p in people if p["email"] or p["direct_phone"]), people[0])
        others = [p for p in people if p is not primary]
        phone = primary["direct_phone"] or company_phone
        if company_phone and phone != company_phone:
            custom["ringo_company_phone"] = company_phone
        if len(people) > 1:
            custom["ringo_decision_makers"] = str(len(people))
            custom["ringo_other_contacts"] = " | ".join(_person_line(p) for p in others)[:1500]
        row = {**base, "contact_name": primary["contact_name"], "job_title": primary["job_title"],
               "email": primary["email"] or company_email,
               "email_verified": primary["email_verified"] if primary["email"] else None,
               "phone": phone, "linkedin_url": primary["linkedin_url"], "custom_fields": custom}
        key = primary["key"]
        members = [{"key": p["key"], "contact_name": p["contact_name"], "email": p["email"]}
                   for p in [primary, *others]]
        if not primary["email"] and company_email:
            members[0]["email"] = company_email
    row["ref"] = f"{lead.id}|{key}"
    for field in [k for k, v in row.items() if v in (None, "")]:
        row.pop(field)
    row["_members"] = members
    return [row]


# ------------------------------------------------------------------ push

def _sent_lead_ids(db: Session, client_id: str, lead_ids: Iterable[int] | None = None) -> set[int]:
    query = select(CrmLink.lead_id).where(CrmLink.crm_client_id == str(client_id), CrmLink.crm_deleted.is_(False))
    if lead_ids is not None:
        query = query.where(CrmLink.lead_id.in_(list(lead_ids)))
    return set(db.scalars(query.distinct()).all())


def _remaining(db: Session, client_id: str, campaign_id: int) -> int:
    """Companies in the campaign not yet sent to this CRM client."""
    sent = select(CrmLink.lead_id).where(CrmLink.crm_client_id == str(client_id), CrmLink.crm_deleted.is_(False))
    return int(db.scalar(select(func.count()).select_from(Lead).where(
        Lead.campaign_id == campaign_id, Lead.id.not_in(sent))) or 0)


def _select_leads(db: Session, lead_ids: list[int] | None, campaign_id: int | None,
                  exclude_client: str | None = None) -> list[Lead]:
    query = select(Lead)
    if lead_ids:
        query = query.where(Lead.id.in_(lead_ids[:MAX_LEADS_PER_PUSH]))
    elif campaign_id is not None:
        query = query.where(Lead.campaign_id == campaign_id)
        if exclude_client:
            # campaign sends move through the campaign: leads already sent to this client are left out
            sent = select(CrmLink.lead_id).where(CrmLink.crm_client_id == str(exclude_client),
                                                 CrmLink.crm_deleted.is_(False))
            query = query.where(Lead.id.not_in(sent))
        query = query.order_by(Lead.score.desc(), Lead.id)
    else:
        raise CrmError("Choose leads or a campaign to send")
    leads = db.scalars(query.limit(MAX_LEADS_PER_PUSH)).all()
    if not leads and not (exclude_client and campaign_id is not None and not lead_ids):
        raise CrmError("No leads found to send")
    return list(leads)


def push(db: Session, *, client_id: str, client_name: str | None = None, assigned_to: str | None = None,
         lead_ids: list[int] | None = None, campaign_id: int | None = None, only_email: str | None = None,
         label: str | None = None, skip_sent: bool = False) -> dict:
    """Send companies to the CRM. Each company becomes ONE CRM lead (all its decision makers on it).

    skip_sent=True leaves out companies already sent to this CRM client (they keep their "In CRM" mark).
    """
    if not client_id:
        raise CrmError("Choose the CRM client these leads are for")
    leads = _select_leads(db, lead_ids, campaign_id, exclude_client=client_id if skip_sent else None)
    already_sent = 0
    if skip_sent and leads:
        sent_ids = _sent_lead_ids(db, client_id, [l.id for l in leads])
        already_sent = len(sent_ids)
        leads = [l for l in leads if l.id not in sent_ids]
    if skip_sent and not leads:
        remaining = _remaining(db, client_id, campaign_id) if campaign_id is not None and not lead_ids else None
        return {"created": 0, "updated": 0, "skipped": 0, "contacts": 0, "companies": 0, "skipped_details": [],
                "client_name": client_name, "already_sent": already_sent, "remaining": remaining}
    campaigns = {c.id: c for c in db.scalars(select(Campaign).where(Campaign.id.in_({l.campaign_id for l in leads}))).all()}
    rows: list[dict] = []
    for lead in leads:
        rows.extend(build_contacts(db, lead, campaigns.get(lead.campaign_id), only_email=only_email))
    if not rows:
        raise CrmError("Nothing to send")
    members = {r["ref"]: r.pop("_members", []) for r in rows}
    if not label:
        names = sorted({c.name for c in campaigns.values()})
        label = "RINGO Scraper: " + (names[0] if len(names) == 1 else f"{len(names)} campaigns")

    totals = {"created": 0, "updated": 0, "skipped": 0}
    skipped: list[dict] = []
    links: list[CrmLink] = []
    with httpx.Client(timeout=settings.crm_timeout_seconds) as client:
        for start in range(0, len(rows), CHUNK):
            chunk = rows[start:start + CHUNK]
            result = _rpc("ringo_receive_leads", {"p_client_id": client_id, "p_assigned_to": assigned_to or None,
                                                  "p_batch_label": label[:200], "p_leads": chunk}, client=client)
            for key in totals:
                totals[key] += int(result.get(key) or 0)
            by_ref = {r["ref"]: r for r in chunk}
            for item in result.get("results") or []:
                row = by_ref.get(item.get("ref"))
                if row is None:
                    continue
                if item.get("action") == "skipped" or not item.get("crm_id"):
                    skipped.append({"company": row.get("company_name"), "contact": row.get("contact_name"),
                                    "reason": item.get("reason") or "Skipped"})
                    continue
                lead_id = int(str(item["ref"]).split("|", 1)[0])
                people = members.get(item["ref"]) or [{"key": str(item["ref"]).split("|", 1)[1],
                                                       "contact_name": row.get("contact_name"), "email": row.get("email")}]
                for person in people:
                    link = db.scalar(select(CrmLink).where(CrmLink.lead_id == lead_id, CrmLink.person_key == person["key"],
                                                           CrmLink.crm_client_id == str(client_id)))
                    if link is None:
                        link = CrmLink(lead_id=lead_id, person_key=person["key"], crm_client_id=str(client_id),
                                       contact_name=person.get("contact_name") or "Main line",
                                       crm_lead_id=str(item["crm_id"]))
                        db.add(link)
                    link.crm_lead_id = str(item["crm_id"])
                    link.contact_name = (person.get("contact_name") or link.contact_name)[:200]
                    link.email = person.get("email")
                    link.crm_deleted = False
                    link.crm_client_name = (client_name or link.crm_client_name or "")[:200] or None
                    link.crm_status = item.get("status") or link.crm_status
                    link.crm_temperature = item.get("temperature") or link.crm_temperature
                    link.sent_at = _now()
                    links.append(link)
    db.commit()
    remaining = _remaining(db, client_id, campaign_id) if campaign_id is not None and not lead_ids else None
    return {**totals, "contacts": len(rows), "companies": len(leads), "skipped_details": skipped[:50],
            "client_name": client_name, "already_sent": already_sent, "remaining": remaining}


# ------------------------------------------------------------------ replies

def push_reply(db: Session, *, message_id: int, client_id: str | None = None, client_name: str | None = None,
               assigned_to: str | None = None) -> dict:
    message = db.get(OutreachMessage, message_id)
    if message is None or message.lead_id is None:
        raise CrmError("Reply not found")
    if message.status != "replied" and not message.replied_at:
        raise CrmError("This email has no reply yet")
    email = (message.to_email or "").lower()
    link = db.scalar(select(CrmLink).where(CrmLink.lead_id == message.lead_id, CrmLink.email == email)
                     .order_by(CrmLink.sent_at.desc()))
    if link is None:
        link = db.scalar(select(CrmLink).where(CrmLink.lead_id == message.lead_id).order_by(CrmLink.sent_at.desc()))
    pushed = None
    if link is None:
        if not client_id:
            raise CrmError("This lead is not in the CRM yet. Choose a CRM client to send it with the reply.")
        pushed = push(db, client_id=client_id, client_name=client_name, assigned_to=assigned_to,
                      lead_ids=[message.lead_id], only_email=email)
        link = db.scalar(select(CrmLink).where(CrmLink.lead_id == message.lead_id, CrmLink.email == email)) or \
            db.scalar(select(CrmLink).where(CrmLink.lead_id == message.lead_id).order_by(CrmLink.sent_at.desc()))
        if link is None:
            reason = (pushed.get("skipped_details") or [{}])[0].get("reason") if pushed else None
            raise CrmError(reason or "The CRM did not accept this lead")
    if message.id in (link.replies_logged or []):
        return {"already_logged": True, "crm_lead_id": link.crm_lead_id, "pushed": pushed}
    result = _rpc("ringo_log_reply", {"p_lead_id": link.crm_lead_id, "p_details": {
        "subject": message.subject, "snippet": (message.reply_snippet or "")[:2000], "from": message.to_email,
        "replied_at": message.replied_at.isoformat() if message.replied_at else None,
        "scraper_message_id": message.id, "company": message.company}})
    link.replies_logged = list(link.replies_logged or []) + [message.id]
    link.crm_temperature = result.get("temperature") or link.crm_temperature
    db.commit()
    return {"already_logged": False, "crm_lead_id": link.crm_lead_id, "temperature": link.crm_temperature,
            "task_created": bool(result.get("task_id")), "pushed": pushed}


# ------------------------------------------------------------------ pull (CRM -> scraper)

def _advance(lead: Lead, stage: str) -> bool:
    current = lead.outreach_stage or "new"
    if current in ("won", "lost") or current == stage:
        return False
    if current in STAGE_ORDER and stage in STAGE_ORDER and STAGE_ORDER.index(stage) <= STAGE_ORDER.index(current):
        return False
    lead.outreach_stage = stage
    lead.outreach_updated_at = _now()
    return True


def pull(db: Session) -> dict:
    links = db.scalars(select(CrmLink)).all()
    if not links:
        return {"checked": 0, "changed": 0, "stopped_emails": 0, "blocked": 0, "stage_changes": 0}
    by_crm: dict[str, list[CrmLink]] = {}
    for link in links:
        by_crm.setdefault(link.crm_lead_id, []).append(link)
    ids = list(by_crm)
    updates: list[dict] = []
    with httpx.Client(timeout=settings.crm_timeout_seconds) as client:
        for start in range(0, len(ids), 1000):
            updates.extend(_rpc("ringo_lead_updates", {"p_ids": ids[start:start + 1000]}, client=client) or [])

    changed = blocked = stopped = 0
    now = _now()
    touched_leads: set[int] = set()
    for item in updates:
        for link in by_crm.get(str(item.get("id")), []):
            before = (link.crm_status, link.crm_temperature, link.crm_do_not_call, link.crm_deleted)
            link.crm_status = item.get("status")
            link.crm_temperature = item.get("temperature")
            link.crm_do_not_call = bool(item.get("do_not_call"))
            link.crm_deleted = bool(item.get("deleted"))
            link.crm_assigned_to = (item.get("assigned_to") or "")[:200] or None
            link.synced_at = now
            if before != (link.crm_status, link.crm_temperature, link.crm_do_not_call, link.crm_deleted):
                changed += 1
            touched_leads.add(link.lead_id)
            if link.crm_deleted or not link.email:
                continue
            if link.crm_status in LOST_STATUSES or link.crm_do_not_call:
                if not outreach_svc.suppression_hit(db, link.email):
                    outreach_svc.suppress(db, link.email, "crm", f"RINGO CRM: {link.crm_status or 'do not call'}")
                    blocked += 1
            elif link.crm_status in HOLD_STATUSES:
                stopped += outreach_svc._stop_pending_for(db, link.email, f"Stopped: RINGO CRM status {link.crm_status}")

    stage_changes = 0
    if touched_leads:
        all_links = db.scalars(select(CrmLink).where(CrmLink.lead_id.in_(touched_leads), CrmLink.crm_deleted.is_(False))).all()
        per_lead: dict[int, list[CrmLink]] = {}
        for link in all_links:
            per_lead.setdefault(link.lead_id, []).append(link)
        leads = {l.id: l for l in db.scalars(select(Lead).where(Lead.id.in_(per_lead))).all()}
        for lead_id, items in per_lead.items():
            lead = leads.get(lead_id)
            if lead is None:
                continue
            statuses = {i.crm_status for i in items}
            if statuses & MEETING_STATUSES:
                stage_changes += _advance(lead, "meeting")
            elif statuses & HANDLED_STATUSES:
                stage_changes += _advance(lead, "replied")
            elif items and all((i.crm_status in LOST_STATUSES) or i.crm_do_not_call for i in items):
                if (lead.outreach_stage or "new") not in ("won", "lost"):
                    lead.outreach_stage = "lost"
                    lead.outreach_updated_at = now
                    stage_changes += 1
    db.commit()
    return {"checked": len(updates), "changed": changed, "stopped_emails": stopped, "blocked": blocked,
            "stage_changes": stage_changes, "missing": max(0, len(ids) - len(updates))}


# ------------------------------------------------------------------ read helpers

def held_emails(db: Session) -> set[str]:
    """Emails the CRM team is handling (meeting, interested, lost…): outreach must not draft new emails to them."""
    rows = db.execute(select(CrmLink.email, CrmLink.crm_status, CrmLink.crm_do_not_call)
                      .where(CrmLink.email.is_not(None), CrmLink.crm_deleted.is_(False))).all()
    return {email for email, status, dnc in rows if email and (status in HOLD_STATUSES or dnc)}


def link_dict(link: CrmLink) -> dict:
    return {"lead_id": link.lead_id, "contact": link.contact_name, "email": link.email, "crm_lead_id": link.crm_lead_id,
            "client": link.crm_client_name, "status": link.crm_status, "temperature": link.crm_temperature,
            "do_not_call": link.crm_do_not_call, "deleted": link.crm_deleted, "assigned_to": link.crm_assigned_to,
            "replies_logged": link.replies_logged or [],
            "sent_at": link.sent_at.isoformat() if link.sent_at else None,
            "synced_at": link.synced_at.isoformat() if link.synced_at else None}


def overview(db: Session) -> dict:
    total = db.scalar(select(func.count()).select_from(CrmLink)) or 0
    leads = db.scalar(select(func.count(func.distinct(CrmLink.lead_id)))) or 0
    last_sent = db.scalar(select(func.max(CrmLink.sent_at)))
    last_sync = db.scalar(select(func.max(CrmLink.synced_at)))
    return {"configured": configured(), "missing": missing_settings(), "contacts_sent": int(total),
            "companies_sent": int(leads), "last_sent": last_sent.isoformat() if last_sent else None,
            "last_sync": last_sync.isoformat() if last_sync else None}
