"""Email outreach: AI-written emails, human approval, inbox rotation, follow-ups, reply detection.

Rules that keep this safe:
* Nothing is sent until a person approves it (follow-ups are drafted for review too).
* Each inbox has a daily limit (default 30) and a random gap between sends.
* Suppressed addresses (unsubscribed, bounced, asked to stop, manual) are never emailed.
* A reply or bounce stops every remaining step for that person.
* Every email carries a one-click unsubscribe link and the sender's footer (CAN-SPAM).
"""
from __future__ import annotations

import logging
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import (
    Campaign, ClientProfile, Lead, Mailbox, OutreachMessage, OutreachSequence, Signal, Suppression,
)
from app.services import mail_providers as mp
from app.services.ai import AIUnavailableError, ai_available, complete_json
from app.services.email_verify import basic_check, verify_email

log = logging.getLogger("ringo.outreach")

DEFAULT_STEPS = [
    {"wait_days": 0, "goal": "First email: one specific observation about them, why it matters, soft question."},
    {"wait_days": 3, "goal": "Short follow-up: new angle or useful idea, easy yes/no question."},
    {"wait_days": 5, "goal": "Final short break-up note: offer to close the loop, no pressure."},
]
STOP_WORDS = re.compile(r"\b(unsubscribe|remove me|take me off|stop (emailing|sending|contacting)|not interested|"
                        r"do not (contact|email)|don'?t (contact|email))\b", re.I)
PENDING = ("draft", "approved")
DRAFT_BATCH = 5


class OutreachError(ValueError):
    """User-fixable outreach problem."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _today() -> str:
    return utcnow().strftime("%Y-%m-%d")


# ============================================================== mailboxes

def mailbox_dict(box: Mailbox) -> dict:
    sent_today = box.sent_today if box.sent_day == _today() else 0
    return {
        "id": box.id, "provider": box.provider, "email": box.email, "display_name": box.display_name,
        "daily_limit": box.daily_limit, "min_gap_seconds": box.min_gap_seconds, "sent_today": sent_today,
        "status": box.status, "last_error": box.last_error, "signature": box.signature,
        "settings": {k: v for k, v in (box.settings or {}).items() if "pass" not in k.lower()},
        "last_sent_at": box.last_sent_at.isoformat() if box.last_sent_at else None,
        "created_at": box.created_at.isoformat() if box.created_at else None,
    }


def save_oauth_mailbox(db: Session, provider: str, email: str, name: str | None, creds: dict) -> Mailbox:
    box = db.scalar(select(Mailbox).where(func.lower(Mailbox.email) == email.lower()))
    if box is None:
        box = Mailbox(provider=provider, email=email.lower(), display_name=name, settings={},
                      daily_limit=30, min_gap_seconds=150)
        db.add(box)
    box.provider = provider
    box.display_name = box.display_name or name
    box.secret = mp.encrypt_secret(creds)
    box.status = "active"
    box.last_error = None
    db.commit()
    db.refresh(box)
    return box


def save_smtp_mailbox(db: Session, data: dict) -> Mailbox:
    email = str(data.get("email") or "").strip().lower()
    if basic_check(email)[0] == "invalid":
        raise OutreachError("Enter the inbox's full email address.")
    for field in ("smtp_host", "password"):
        if not str(data.get(field) or "").strip():
            raise OutreachError("SMTP host and password are required.")
    settings_ = {
        "smtp_host": str(data["smtp_host"]).strip(), "smtp_port": int(data.get("smtp_port") or 587),
        "smtp_security": "ssl" if int(data.get("smtp_port") or 587) == 465 else "starttls",
        "imap_host": str(data.get("imap_host") or "").strip() or None, "imap_port": int(data.get("imap_port") or 993),
        "username": str(data.get("username") or email).strip(),
    }
    box = db.scalar(select(Mailbox).where(func.lower(Mailbox.email) == email))
    if box is None:
        box = Mailbox(provider="smtp", email=email, daily_limit=30, min_gap_seconds=150)
        db.add(box)
    box.provider = "smtp"
    box.display_name = str(data.get("display_name") or "").strip() or box.display_name
    box.settings = settings_
    box.secret = mp.encrypt_secret({"password": str(data["password"])})
    box.status = "active"
    box.last_error = None
    db.commit()
    db.refresh(box)
    return box


def update_mailbox(db: Session, box: Mailbox, data: dict) -> Mailbox:
    if "daily_limit" in data and data["daily_limit"] is not None:
        box.daily_limit = max(1, min(500, int(data["daily_limit"])))
    if "min_gap_seconds" in data and data["min_gap_seconds"] is not None:
        box.min_gap_seconds = max(30, min(3600, int(data["min_gap_seconds"])))
    if "status" in data and data["status"] in ("active", "paused"):
        box.status = data["status"]
        if data["status"] == "active":
            box.last_error = None
    for field in ("display_name", "signature"):
        if field in data:
            value = str(data[field] or "").strip()
            setattr(box, field, value[:2000] or None)
    db.commit()
    db.refresh(box)
    return box


def _creds(box: Mailbox) -> dict:
    return mp.decrypt_secret(box.secret)


def _save_creds(db: Session, box: Mailbox, creds: dict, changed: bool) -> None:
    if changed:
        box.secret = mp.encrypt_secret(creds)
        db.commit()


def test_mailbox(db: Session, box: Mailbox) -> str:
    creds = _creds(box)
    try:
        message, changed = mp.test_connection(box.provider, box.email, creds, box.settings or {})
    except mp.MailboxError as exc:
        box.status, box.last_error = "error", str(exc)
        db.commit()
        raise OutreachError(str(exc)) from exc
    _save_creds(db, box, creds, changed)
    if box.status == "error":
        box.status, box.last_error = "active", None
        db.commit()
    return message


# ============================================================== suppression

def suppression_hit(db: Session, email: str) -> Suppression | None:
    email = (email or "").lower().strip()
    domain = "@" + email.split("@", 1)[-1] if "@" in email else None
    values = [email] + ([domain] if domain else [])
    return db.scalar(select(Suppression).where(Suppression.value.in_(values)).limit(1))


def suppress(db: Session, value: str, reason: str, note: str | None = None) -> Suppression | None:
    value = (value or "").strip().lower()
    if not value:
        return None
    if not value.startswith("@") and "@" not in value:
        value = "@" + value  # bare domain -> block the whole domain
    existing = db.scalar(select(Suppression).where(Suppression.value == value))
    if existing:
        return existing
    item = Suppression(value=value[:320], reason=reason, note=(note or "")[:300] or None)
    db.add(item)
    _stop_pending_for(db, value, f"Stopped: {reason}")
    db.commit()
    return item


def _stop_pending_for(db: Session, value: str, note: str) -> int:
    query = select(OutreachMessage).where(OutreachMessage.status.in_(PENDING))
    if value.startswith("@"):
        query = query.where(OutreachMessage.to_email.like(f"%{value}"))
    else:
        query = query.where(OutreachMessage.to_email == value)
    count = 0
    for message in db.scalars(query).all():
        message.status = "stopped"
        message.error = note
        count += 1
    return count


def suppression_dict(item: Suppression) -> dict:
    return {"id": item.id, "value": item.value, "reason": item.reason, "note": item.note,
            "created_at": item.created_at.isoformat() if item.created_at else None}


def unsubscribe_token(message_id: int) -> str:
    return f"{message_id}.{mp.sign(f'unsub:{message_id}')}"


def unsubscribe_url(message_id: int) -> str:
    return f"{mp.public_url()}/api/outreach/u/{unsubscribe_token(message_id)}"


def handle_unsubscribe(db: Session, token: str) -> str | None:
    try:
        raw_id, signature = token.split(".", 1)
        message_id = int(raw_id)
    except ValueError:
        return None
    if signature != mp.sign(f"unsub:{message_id}"):
        return None
    message = db.get(OutreachMessage, message_id)
    if not message:
        return None
    suppress(db, message.to_email, "unsubscribed", f"Clicked unsubscribe (message {message_id})")
    return message.to_email


# ============================================================== sequences

def _clean_steps(steps: Any) -> list[dict]:
    clean: list[dict] = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict):
            continue
        wait = 0 if index == 0 else max(1, min(30, int(step.get("wait_days") or 3)))
        clean.append({"wait_days": wait, "goal": str(step.get("goal") or "").strip()[:400]})
    return clean[:4] or [dict(s) for s in DEFAULT_STEPS]


def _keywords(value: Any) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    return [str(v).strip() for v in (value or []) if str(v).strip()][:20]


def save_sequence(db: Session, data: dict, sequence: OutreachSequence | None = None) -> OutreachSequence:
    name = str(data.get("name") or (sequence.name if sequence else "") or "").strip()
    if not name:
        raise OutreachError("Give the sequence a name.")
    campaign_id = data.get("campaign_id", sequence.campaign_id if sequence else None)
    if campaign_id and not db.get(Campaign, int(campaign_id)):
        raise OutreachError("That campaign doesn't exist.")
    client_id = data.get("client_id", sequence.client_id if sequence else None)
    if client_id and not db.get(ClientProfile, int(client_id)):
        raise OutreachError("That client profile doesn't exist.")
    mailbox_ids = [int(m) for m in data.get("mailbox_ids", sequence.mailbox_ids if sequence else []) or []]
    valid_boxes = set(db.scalars(select(Mailbox.id).where(Mailbox.id.in_(mailbox_ids))).all()) if mailbox_ids else set()
    if sequence is None:
        sequence = OutreachSequence(name=name)
        db.add(sequence)
    sequence.name = name[:160]
    sequence.campaign_id = int(campaign_id) if campaign_id else None
    sequence.client_id = int(client_id) if client_id else None
    sequence.mailbox_ids = [m for m in mailbox_ids if m in valid_boxes]
    if "brief" in data or sequence.brief is None:
        sequence.brief = (str(data.get("brief") or "").strip() or None)
    for field in ("sender_name", "footer"):
        if field in data:
            setattr(sequence, field, str(data.get(field) or "").strip()[:2000] or None)
    if "title_keywords" in data:
        sequence.title_keywords = _keywords(data.get("title_keywords"))
    if "use_company_emails" in data:
        sequence.use_company_emails = bool(data.get("use_company_emails"))
    if "steps" in data or not sequence.steps:
        sequence.steps = _clean_steps(data.get("steps"))
    if data.get("status") in ("active", "paused", "archived"):
        sequence.status = data["status"]
    db.commit()
    db.refresh(sequence)
    return sequence


def sequence_dict(db: Session, sequence: OutreachSequence) -> dict:
    counts = dict(db.execute(
        select(OutreachMessage.status, func.count()).where(OutreachMessage.sequence_id == sequence.id)
        .group_by(OutreachMessage.status)
    ).all())
    campaign = db.get(Campaign, sequence.campaign_id) if sequence.campaign_id else None
    client = db.get(ClientProfile, sequence.client_id) if sequence.client_id else None
    return {
        "id": sequence.id, "name": sequence.name, "campaign_id": sequence.campaign_id,
        "campaign_name": campaign.name if campaign else None, "client_id": sequence.client_id,
        "client_name": client.name if client else None, "brief": sequence.brief,
        "sender_name": sequence.sender_name, "footer": sequence.footer,
        "title_keywords": sequence.title_keywords or [], "use_company_emails": sequence.use_company_emails,
        "mailbox_ids": sequence.mailbox_ids or [], "steps": sequence.steps or DEFAULT_STEPS,
        "status": sequence.status, "counts": counts,
        "created_at": sequence.created_at.isoformat() if sequence.created_at else None,
    }


# ============================================================== recipients

def _title_matches(title: str | None, keywords: list[str]) -> bool:
    if not keywords:
        return True
    text = (title or "").lower()
    return any(re.search(r"\b" + re.escape(k.lower()), text) for k in keywords)


def candidate_recipients(db: Session, sequence: OutreachSequence, *, lead_ids: list[int] | None = None) -> list[dict]:
    """People (or company inboxes) in the campaign who have an email and haven't been written to yet."""
    if not sequence.campaign_id and not lead_ids:
        raise OutreachError("Pick a campaign for this sequence first.")
    query = select(Lead)
    if lead_ids:
        query = query.where(Lead.id.in_(lead_ids))
    else:
        query = query.where(Lead.campaign_id == sequence.campaign_id)
    leads = db.scalars(query.order_by(Lead.score.desc(), Lead.id)).all()
    existing = set(db.scalars(select(func.lower(OutreachMessage.to_email))
                              .where(OutreachMessage.sequence_id == sequence.id)).all())
    # Anyone already emailed by another sequence in the last 60 days is skipped.
    since = utcnow() - timedelta(days=60)
    recent = set(db.scalars(select(func.lower(OutreachMessage.to_email)).where(
        OutreachMessage.sequence_id != sequence.id,
        or_(OutreachMessage.sent_at >= since, OutreachMessage.status.in_(PENDING)),
    )).all())
    blocked = {s.value for s in db.scalars(select(Suppression)).all()}
    from app.services.crm_sync import held_emails  # local import: crm_sync imports this module

    blocked |= held_emails(db)  # people the CRM team is already handling
    keywords = sequence.title_keywords or []
    out: list[dict] = []
    for lead in leads:
        if (lead.outreach_stage or "new") in ("won", "lost"):
            continue
        picked: list[dict] = []
        for person in lead.decision_makers or []:
            if not isinstance(person, dict):
                continue
            email = str(person.get("email") or "").strip().lower()
            if not email or (person.get("email_verification_status") or "").lower() in ("invalid", "undeliverable"):
                continue
            if not _title_matches(person.get("title"), keywords):
                continue
            picked.append({"email": email, "name": person.get("name"), "title": person.get("title")})
        if not picked and sequence.use_company_emails:
            for email in lead.emails or []:
                email = str(email).strip().lower()
                if email:
                    picked.append({"email": email, "name": None, "title": None})
                    break
        for person in picked:
            email = person["email"]
            if email in existing or email in recent:
                continue
            if email in blocked or ("@" + email.split("@", 1)[-1]) in blocked:
                continue
            existing.add(email)
            out.append({**person, "lead_id": lead.id, "company": lead.company_name})
    return out


# ============================================================== AI drafting

SYSTEM = """You write short, human, plain-text B2B cold emails for an outbound agency.
Rules:
- Sound like one busy person writing to another. No hype, no buzzwords, no "I hope this email finds you well".
- Open with "Hi <first name>," (or "Hi there," when no name is known).
- Use ONE concrete, true detail from the prospect data (signal, website issue, summary, industry, city, role).
- NEVER invent anything: no facts, numbers, clients, results, blog posts, articles, news, awards, reviews or projects.
  Do not claim you saw, read or noticed something (their site, blog, post, LinkedIn) unless it is in that prospect's
  data ("signals", "summary", "icebreaker_idea" or "website_problem"). When a prospect has only company, city,
  industry or title, write about common challenges for that role/industry in that city, phrased as a question or
  general observation, not as something you saw.
- Explain the benefit in their terms, then end with ONE low-friction question (e.g. "Worth a quick chat?").
- First email: 60-110 words. Follow-ups: 25-70 words, written as a reply in the same thread (don't repeat the first email).
- No links, no attachments, no emojis, no ALL CAPS, avoid spammy words (free, guarantee, act now, $$$, 100%).
- Do NOT add a signature, sign-off name, address or unsubscribe text: those are added automatically.
- Subject: 2-6 words, lowercase-friendly, specific, no clickbait. Follow-up subjects must be "Re: <first subject>".
Return JSON only: {"emails":[{"key":"<key>","subject":"...","body":"..."}]}"""


def _pitch(db: Session, sequence: OutreachSequence) -> dict:
    client = db.get(ClientProfile, sequence.client_id) if sequence.client_id else None
    if client is None:
        client = db.scalar(select(ClientProfile).where(ClientProfile.is_self.is_(True)).limit(1))
    if client is None:
        return {"company": "RINGO", "offer": "Outbound appointment setting: dedicated SDRs, targeted lead lists and "
                                             "multi-channel cold outreach that books qualified meetings."}
    return {"company": client.name, "offer": client.offer or "", "ideal_customer": client.icp or ""}


def _lead_context(db: Session, lead: Lead | None) -> dict:
    if lead is None:
        return {}
    signals = []
    if lead.domain or lead.id:
        query = select(Signal).where(or_(Signal.lead_id == lead.id, Signal.domain == lead.domain) if lead.domain
                                     else Signal.lead_id == lead.id)
        for signal in db.scalars(query.order_by(Signal.strength.desc()).limit(2)).all():
            signals.append(f"{signal.signal_type}: {signal.title}" + (f" ({signal.published})" if signal.published else ""))
    problem = None
    if lead.website_status in ("broken_website", "listed_url_unavailable", "no_website_listed", "needs_improvement"):
        problem = (lead.website_status_reason or lead.website_status.replace("_", " "))[:200]
    speed = _site_speed_fact(lead)
    if speed and lead.website_status == "needs_improvement":
        problem = speed  # concrete numbers beat "needs improvement"
    context = {
        "company": lead.company_name, "website": lead.domain or lead.website, "industry": lead.industry,
        "city": ", ".join(p for p in (lead.city, lead.region) if p) or None,
        "employees": lead.employee_count or lead.employee_range, "summary": (lead.ai_summary or "")[:300] or None,
        "icebreaker_idea": (lead.ai_icebreaker or "")[:240] or None, "website_problem": problem,
        "signals": signals or None,
    }
    return {k: v for k, v in context.items() if v}


def _site_speed_fact(lead: Lead) -> str | None:
    """'On mobile their homepage takes 9.2 s to load (Google PageSpeed performance 34/100)' from the last site check."""
    evidence = lead.website_evidence if isinstance(lead.website_evidence, dict) else {}
    report = evidence.get("external_verification") or {}
    pagespeed = ((report.get("providers") or {}).get("pagespeed") or {}) if isinstance(report, dict) else {}
    if not isinstance(pagespeed, dict) or pagespeed.get("status") != "success":
        return None
    metrics = pagespeed.get("metrics") or {}
    scores = pagespeed.get("scores") or {}
    load = str(metrics.get("largest-contentful-paint") or "").replace("\u00a0", " ").strip()
    performance = scores.get("performance") if isinstance(scores.get("performance"), int) else None
    parts = []
    if load:
        parts.append(f"on mobile their homepage takes {load} to fully load")
    if performance is not None:
        parts.append(f"Google PageSpeed mobile performance score {performance}/100")
    low = [f"{name.replace('-', ' ')} {value}/100" for name, value in scores.items()
           if name != "performance" and isinstance(value, int) and value < 60]
    if low:
        parts.append("also low: " + ", ".join(low[:2]))
    return ("; ".join(parts) + " (measured by Google PageSpeed Insights)")[:240] if parts else None


def _first_name(name: str | None) -> str | None:
    if not name:
        return None
    first = re.split(r"\s+", name.strip())[0]
    return first if first.isalpha() and len(first) > 1 else None


def _write(db: Session, sequence: OutreachSequence, items: list[dict], step: int) -> tuple[dict[str, dict], str]:
    steps = sequence.steps or DEFAULT_STEPS
    goal = steps[min(step, len(steps)) - 1].get("goal") if steps else ""
    prospects = []
    for item in items:
        prospect = {"key": item["key"], "first_name": _first_name(item.get("name")), "title": item.get("title"),
                    **_lead_context(db, db.get(Lead, item["lead_id"]) if item.get("lead_id") else None)}
        if step > 1:
            prospect["previous_subject"] = item.get("previous_subject")
            prospect["previous_email"] = (item.get("previous_body") or "")[:700]
        prospects.append({k: v for k, v in prospect.items() if v})
    import json as _json

    user = _json.dumps({
        "today": utcnow().strftime("%A %d %B %Y"),
        "we_are": _pitch(db, sequence),
        "campaign_brief": sequence.brief or "Book a short intro call.",
        "this_step": f"Email {step} of {len(steps)}: {goal}",
        "prospects": prospects,
    }, ensure_ascii=False)
    data, model = complete_json(SYSTEM, user, max_tokens=2600)
    results = _parse_emails(data)
    # Guard against made-up "I saw your blog post" lines for prospects we know little about: rewrite those once.
    thin = {p["key"] for p in prospects if not any(p.get(k) for k in ("signals", "summary", "icebreaker_idea", "website_problem"))}
    suspicious = [key for key, email in results.items() if key in thin and _CLAIM_RE.search(email["body"])]
    if suspicious:
        retry = _json.loads(user)
        retry["prospects"] = [p for p in prospects if p["key"] in suspicious]
        retry["warning"] = ("Your previous draft claimed you saw/read something about these companies (a blog, post, "
                            "article, site or project) that is NOT in the data. Rewrite without any such claim.")
        try:
            fixed, _ = complete_json(SYSTEM, _json.dumps(retry, ensure_ascii=False), max_tokens=1600)
            for key, email in _parse_emails(fixed).items():
                if key in suspicious and not _CLAIM_RE.search(email["body"]):
                    results[key] = email
        except AIUnavailableError:
            pass
    return results, model


_CLAIM_RE = re.compile(
    r"\b(blog|article|podcast|interview|press release|newsletter|linkedin|recent post|your post|your site|your website|"
    r"site highlights|website highlights|i (?:saw|read|noticed|came across|spotted)|i've (?:seen|read|noticed)|"
    r"recently (?:won|launched|announced|opened|expanded|hired))\b", re.I)


def _parse_emails(data) -> dict[str, dict]:
    results: dict[str, dict] = {}
    emails = data.get("emails") if isinstance(data, dict) else data
    for entry in emails or []:
        if not isinstance(entry, dict) or not entry.get("key"):
            continue
        subject = re.sub(r"\s+", " ", str(entry.get("subject") or "")).strip()[:200]
        body = str(entry.get("body") or "").strip()
        body = re.sub(r"\n{3,}", "\n\n", body)
        if subject and body:
            results[str(entry["key"])] = {"subject": subject, "body": body[:4000]}
    return results


def draft_first_emails(db: Session, sequence: OutreachSequence, *, limit: int = 20,
                       lead_ids: list[int] | None = None) -> dict:
    if not ai_available():
        raise OutreachError("Free AI isn't configured, so emails can't be written. Add a Groq or Gemini key.")
    candidates = candidate_recipients(db, sequence, lead_ids=lead_ids)
    limit = max(1, min(50, int(limit or 20)))
    batch = candidates[:limit]
    created: list[OutreachMessage] = []
    skipped_invalid = 0
    errors: list[str] = []
    model_used = None
    for start in range(0, len(batch), DRAFT_BATCH):
        chunk = batch[start:start + DRAFT_BATCH]
        for i, item in enumerate(chunk):
            item["key"] = f"p{start + i}"
        try:
            written, model_used = _write(db, sequence, chunk, step=1)
        except AIUnavailableError as exc:
            errors.append(str(exc))
            break
        for item in chunk:
            check = verify_email(db, item["email"])
            draft = written.get(item["key"])
            if not draft:
                errors.append(f"AI skipped {item['email']}")
                continue
            message = OutreachMessage(
                sequence_id=sequence.id, lead_id=item.get("lead_id"), step=1, to_email=item["email"],
                to_name=item.get("name"), to_title=item.get("title"), company=item.get("company"),
                subject=draft["subject"], body=draft["body"], verification=check["result"],
                verification_note=check["note"], ai_model=model_used,
                status="skipped" if check["result"] == "invalid" else "draft",
                error=("Email failed verification: " + check["note"]) if check["result"] == "invalid" else None,
            )
            skipped_invalid += check["result"] == "invalid"
            db.add(message)
            created.append(message)
        db.commit()
    return {
        "drafted": len(created) - skipped_invalid, "skipped_invalid": skipped_invalid,
        "remaining": max(0, len(candidates) - len(batch)), "errors": errors[:5], "model": model_used,
        "messages": [message_dict(m) for m in created],
    }


def draft_follow_ups(db: Session, *, limit: int = 10) -> int:
    """Create follow-up drafts (for review) when a step's wait time has passed and nobody replied."""
    if not ai_available():
        return 0
    now = utcnow()
    made = 0
    for sequence in db.scalars(select(OutreachSequence).where(OutreachSequence.status == "active")).all():
        steps = sequence.steps or DEFAULT_STEPS
        if len(steps) < 2:
            continue
        due: list[dict] = []
        sent = db.scalars(select(OutreachMessage).where(
            OutreachMessage.sequence_id == sequence.id, OutreachMessage.status == "sent",
            OutreachMessage.step < len(steps)).order_by(OutreachMessage.sent_at)).all()
        for message in sent:
            next_step = message.step + 1
            wait = int(steps[next_step - 1].get("wait_days") or 3)
            if not message.sent_at or _aware(message.sent_at) + timedelta(days=wait) > now:
                continue
            exists = db.scalar(select(OutreachMessage.id).where(
                OutreachMessage.sequence_id == sequence.id, OutreachMessage.to_email == message.to_email,
                OutreachMessage.step == next_step))
            if exists or suppression_hit(db, message.to_email):
                continue
            first = db.scalar(select(OutreachMessage).where(
                OutreachMessage.sequence_id == sequence.id, OutreachMessage.to_email == message.to_email,
                OutreachMessage.step == 1))
            due.append({"key": f"f{message.id}", "source": message, "lead_id": message.lead_id,
                        "name": message.to_name, "title": message.to_title,
                        "previous_subject": (first or message).subject, "previous_body": message.body})
            if len(due) >= limit - made:
                break
        for start in range(0, len(due), DRAFT_BATCH):
            chunk = due[start:start + DRAFT_BATCH]
            try:
                written, model = _write(db, sequence, chunk, step=chunk[0]["source"].step + 1)
            except AIUnavailableError:
                return made
            for item in chunk:
                draft = written.get(item["key"])
                source: OutreachMessage = item["source"]
                if not draft:
                    continue
                subject = draft["subject"]
                base = item["previous_subject"] or ""
                if not subject.lower().startswith("re:"):
                    subject = f"Re: {base}" if base else subject
                db.add(OutreachMessage(
                    sequence_id=sequence.id, lead_id=source.lead_id, step=source.step + 1, to_email=source.to_email,
                    to_name=source.to_name, to_title=source.to_title, company=source.company, subject=subject[:300],
                    body=draft["body"], verification=source.verification, verification_note=source.verification_note,
                    mailbox_id=source.mailbox_id, thread_id=source.thread_id, ai_model=model, status="draft",
                ))
                made += 1
            db.commit()
        if made >= limit:
            break
    return made


# ============================================================== messages

def message_dict(message: OutreachMessage) -> dict:
    return {
        "id": message.id, "sequence_id": message.sequence_id, "lead_id": message.lead_id, "step": message.step,
        "to_email": message.to_email, "to_name": message.to_name, "to_title": message.to_title,
        "company": message.company, "subject": message.subject, "body": message.body, "status": message.status,
        "verification": message.verification, "verification_note": message.verification_note,
        "mailbox_id": message.mailbox_id, "error": message.error, "reply_snippet": message.reply_snippet,
        "scheduled_at": message.scheduled_at.isoformat() if message.scheduled_at else None,
        "sent_at": message.sent_at.isoformat() if message.sent_at else None,
        "replied_at": message.replied_at.isoformat() if message.replied_at else None,
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }


# ============================================================== choosing the address

EMAIL_RE = re.compile(r"^[^@\s<>(),;:\"']+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$")
GREETING_RE = re.compile(r"^(\s*(?:Hi|Hello|Hey|Dear)\s+)([^\s,!]+)(\s*[,!])", re.IGNORECASE)


def _clean_email(value: Any) -> str:
    return str(value or "").strip().strip("<>").strip().lower()


def _swap_greeting(body: str, old_first: str | None, new_first: str | None) -> str:
    """'Hi Dana,' -> 'Hi Sam,' (or 'Hi there,') when the email is moved to someone else."""
    match = GREETING_RE.match(body or "")
    if not match:
        return body
    current = match.group(2)
    if current.lower() not in {(old_first or "").lower(), "there"}:
        return body  # the greeting was written by hand: leave it alone
    return body[:match.start(2)] + (new_first or "there") + body[match.end(2):]


def address_options(db: Session, message: OutreachMessage) -> dict:
    """Every address RINGO knows for this prospect's company, plus whether each one can be used."""
    lead = db.get(Lead, message.lead_id) if message.lead_id else None
    taken = {
        e.lower() for e in db.scalars(select(OutreachMessage.to_email).where(
            OutreachMessage.sequence_id == message.sequence_id, OutreachMessage.id != message.id)).all()
    }
    options: list[dict] = []
    seen: set[str] = set()

    def add(email: Any, name: Any, title: Any, kind: str, checked: Any = None) -> None:
        address = _clean_email(email)
        if not address or address in seen or not EMAIL_RE.match(address):
            return
        seen.add(address)
        blocked = suppression_hit(db, address)
        status = str(checked or "").lower() or None
        options.append({
            "email": address, "name": (str(name).strip() or None) if name else None,
            "title": (str(title).strip() or None) if title else None, "kind": kind,
            "verification": status,
            "current": address == message.to_email.lower(),
            "blocked": bool(blocked), "blocked_reason": blocked.reason if blocked else None,
            "used": address in taken and address != message.to_email.lower(),
        })

    add(message.to_email, message.to_name, message.to_title, "current", message.verification)
    if lead is not None:
        for person in lead.decision_makers or []:
            if isinstance(person, dict):
                add(person.get("email"), person.get("name"), person.get("title"), "person",
                    person.get("email_verification_status"))
        for email in lead.emails or []:
            add(email, None, None, "company")
    if options and options[0]["kind"] == "current":
        # describe the current address by what it is, not just "current"
        match = next((o for o in options[1:] if o["email"] == options[0]["email"]), None)
        options[0]["kind"] = match["kind"] if match else ("person" if message.to_name else "other")
    can_change = message.step == 1 and message.status in ("draft", "approved", "skipped", "failed")
    reason = None
    if message.step != 1:
        reason = "Follow-ups always go to the same address as the first email, so the thread stays together."
    elif not can_change:
        reason = "This email has already been sent."
    return {"current": message.to_email, "can_change": can_change, "reason": reason,
            "company": message.company, "options": options}


def _change_recipient(db: Session, message: OutreachMessage, data: dict) -> None:
    address = _clean_email(data.get("to_email"))
    name_given = "to_name" in data
    new_name = str(data.get("to_name") or "").strip()[:200] or None
    if address == message.to_email.lower():
        if name_given and new_name != message.to_name:
            old_first = _first_name(message.to_name)
            message.to_name = new_name
            if "body" not in data:
                message.body = _swap_greeting(message.body, old_first, _first_name(new_name))
        return
    if message.step != 1:
        raise OutreachError("Follow-ups always go to the same address as the first email. Change the first email instead.")
    if not EMAIL_RE.match(address):
        raise OutreachError("That doesn't look like a full email address (name@company.com).")
    blocked = suppression_hit(db, address)
    if blocked:
        raise OutreachError(f"{address} is on the do-not-contact list ({blocked.reason.replace('_', ' ')}).")
    duplicate = db.scalar(select(OutreachMessage.id).where(
        OutreachMessage.sequence_id == message.sequence_id, OutreachMessage.id != message.id,
        func.lower(OutreachMessage.to_email) == address))
    if duplicate:
        raise OutreachError(f"{address} already has an email in this sequence.")
    lead = db.get(Lead, message.lead_id) if message.lead_id else None
    person = next((p for p in (lead.decision_makers or []) if isinstance(p, dict)
                   and _clean_email(p.get("email")) == address), None) if lead else None
    old_first = _first_name(message.to_name)
    if name_given:
        name = new_name
    else:
        name = (str(person.get("name") or "").strip() or None) if person else None
    message.to_email = address
    message.to_name = name
    message.to_title = (str(person.get("title") or "").strip() or None) if person else None
    message.verification = None  # the new address hasn't been checked yet
    message.verification_note = None
    if message.status == "approved":
        message.status = "draft"  # new recipient: approve it again
        message.scheduled_at = None
    if "body" not in data:
        message.body = _swap_greeting(message.body, old_first, _first_name(name))


def edit_message(db: Session, message: OutreachMessage, data: dict) -> OutreachMessage:
    if message.status not in ("draft", "approved", "skipped", "failed"):
        raise OutreachError("Only unsent emails can be edited.")
    if "to_email" in data or "to_name" in data:
        if "to_email" not in data:
            data = {**data, "to_email": message.to_email}
        _change_recipient(db, message, data)
    if "subject" in data:
        message.subject = str(data["subject"] or "").strip()[:300]
    if "body" in data:
        message.body = str(data["body"] or "").strip()[:6000]
    if data.get("status") in ("draft", "skipped"):
        if data["status"] == "draft" and message.verification == "invalid" and not data.get("force"):
            raise OutreachError("This address failed verification; it would bounce and hurt your inbox.")
        message.status = data["status"]
        message.error = None if data["status"] == "draft" else (message.error or "Skipped by you")
    db.commit()
    db.refresh(message)
    return message


def approve_messages(db: Session, ids: list[int]) -> dict:
    approved = refused = 0
    reasons: list[str] = []
    now = utcnow()
    for message in db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(ids))).all():
        sequence = db.get(OutreachSequence, message.sequence_id)
        if message.status not in ("draft", "failed"):
            continue
        problems = []
        if not message.subject.strip() or not message.body.strip():
            problems.append("subject or body is empty")
        if message.verification == "invalid":
            problems.append("address failed verification")
        if suppression_hit(db, message.to_email):
            problems.append("address is on the do-not-contact list")
        if sequence is None or not (sequence.mailbox_ids or []):
            problems.append("no inbox selected for this sequence")
        if problems:
            refused += 1
            reasons.append(f"{message.to_email}: {', '.join(problems)}")
            continue
        message.status = "approved"
        message.error = None
        message.scheduled_at = now
        approved += 1
    db.commit()
    return {"approved": approved, "refused": refused, "reasons": reasons[:10]}


def verify_messages(db: Session, ids: list[int], *, deep: bool) -> dict:
    counts: dict[str, int] = {}
    for message in db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(ids))).all():
        if message.status not in ("draft", "skipped", "failed"):
            continue
        result = verify_email(db, message.to_email, deep=deep)
        message.verification, message.verification_note = result["result"], result["note"]
        if result["result"] == "invalid" and message.status == "draft":
            message.status, message.error = "skipped", "Email failed verification: " + result["note"]
        counts[result["result"]] = counts.get(result["result"], 0) + 1
        db.commit()
    return counts


# ============================================================== sending

def _footer(sequence: OutreachSequence, box: Mailbox, message: OutreachMessage) -> str:
    sign = (box.signature or sequence.sender_name or box.display_name or "").strip()
    parts = [message.body.rstrip()]
    if sign:
        parts.append(sign)
    if sequence.footer:
        parts.append(sequence.footer.strip())
    parts.append(f"Not relevant? Reply \"no thanks\" or unsubscribe: {unsubscribe_url(message.id)}")
    return "\n\n".join(parts)


def _box_ready(box: Mailbox, now: datetime) -> bool:
    if box.status != "active" or not box.secret:
        return False
    if box.sent_day != _today():
        box.sent_day, box.sent_today = _today(), 0
    if box.sent_today >= box.daily_limit:
        return False
    last = _aware(box.last_sent_at)
    gap = box.min_gap_seconds + random.randint(0, max(1, box.min_gap_seconds // 2))
    return last is None or (now - last).total_seconds() >= gap


def send_due(db: Session, *, max_per_tick: int = 10) -> int:
    now = utcnow()
    boxes = {b.id: b for b in db.scalars(select(Mailbox)).all()}
    used: set[int] = set()
    sent = 0
    due = db.scalars(select(OutreachMessage).where(
        OutreachMessage.status == "approved",
        or_(OutreachMessage.scheduled_at.is_(None), OutreachMessage.scheduled_at <= now),
    ).order_by(OutreachMessage.step.desc(), OutreachMessage.scheduled_at, OutreachMessage.id).limit(200)).all()
    for message in due:
        if sent >= max_per_tick:
            break
        sequence = db.get(OutreachSequence, message.sequence_id)
        if sequence is None or sequence.status != "active":
            continue
        if suppression_hit(db, message.to_email):
            message.status, message.error = "stopped", "On the do-not-contact list"
            db.commit()
            continue
        stopped = db.scalar(select(OutreachMessage.id).where(
            OutreachMessage.sequence_id == sequence.id, OutreachMessage.to_email == message.to_email,
            OutreachMessage.status.in_(("replied", "bounced"))))
        if stopped:
            message.status, message.error = "stopped", "They already replied or the address bounced"
            db.commit()
            continue
        if message.step > 1 and message.mailbox_id:
            options = [message.mailbox_id]  # follow-ups stay in the same inbox/thread
        else:
            options = [int(m) for m in sequence.mailbox_ids or []]
            random.shuffle(options)
        box = next((boxes[m] for m in options if m in boxes and m not in used and _box_ready(boxes[m], now)), None)
        if box is None:
            continue
        used.add(box.id)
        previous = None
        if message.step > 1:
            previous = db.scalar(select(OutreachMessage).where(
                OutreachMessage.sequence_id == sequence.id, OutreachMessage.to_email == message.to_email,
                OutreachMessage.step == message.step - 1, OutreachMessage.status == "sent"))
        outgoing = mp.Outgoing(
            from_email=box.email, from_name=sequence.sender_name or box.display_name, to_email=message.to_email,
            to_name=message.to_name, subject=message.subject, body=_footer(sequence, box, message),
            unsubscribe_url=unsubscribe_url(message.id),
            in_reply_to=previous.rfc_message_id if previous else None,
            thread_id=previous.thread_id if previous else None,
            reply_to_provider_id=previous.provider_message_id if previous and box.provider == "outlook" else None,
        )
        try:
            creds = _creds(box)
            result, changed = mp.send(box.provider, box.email, creds, box.settings or {}, outgoing)
            _save_creds(db, box, creds, changed)
        except mp.MailboxError as exc:
            text = str(exc)
            message.error = text[:500]
            if "rate-limiting" in text:
                message.scheduled_at = now + timedelta(minutes=30)
            else:
                message.status = "failed"
            if any(w in text.lower() for w in ("expired", "revoked", "reconnect", "secret_key", "can't be read")):
                box.status, box.last_error = "error", text[:500]
            db.commit()
            continue
        message.status = "sent"
        message.sent_at = now
        message.mailbox_id = box.id
        message.provider_message_id = result.provider_message_id
        message.thread_id = result.thread_id or message.thread_id
        message.rfc_message_id = result.rfc_message_id
        message.error = None
        box.sent_today += 1
        box.last_sent_at = now
        if message.lead_id:
            lead = db.get(Lead, message.lead_id)
            if lead and (lead.outreach_stage or "new") == "new":
                lead.outreach_stage, lead.outreach_updated_at = "contacted", now
        db.commit()
        sent += 1
    return sent


def check_replies(db: Session, *, force: bool = False) -> dict:
    now = utcnow()
    found = {"replies": 0, "bounces": 0, "checked": 0}
    interval = timedelta(minutes=settings.outreach_reply_check_minutes)
    since = now - timedelta(days=30)
    for box in db.scalars(select(Mailbox).where(Mailbox.status == "active")).all():
        last = _aware(box.last_checked_at)
        if not force and last and now - last < interval:
            continue
        box.last_checked_at = now
        db.commit()
        rows = db.scalars(select(OutreachMessage).where(
            OutreachMessage.mailbox_id == box.id, OutreachMessage.status == "sent",
            OutreachMessage.sent_at >= since).order_by(OutreachMessage.step.desc())).all()
        seen_threads: set[str] = set()
        try:
            creds = _creds(box)
        except mp.MailboxError as exc:
            box.status, box.last_error = "error", str(exc)
            db.commit()
            continue
        for message in rows[:150]:
            key = message.thread_id or message.rfc_message_id or str(message.id)
            if key in seen_threads:
                continue
            seen_threads.add(key)
            try:
                events, changed = mp.check_thread(box.provider, box.email, creds, box.settings or {},
                                                  thread_id=message.thread_id, rfc_message_id=message.rfc_message_id)
                _save_creds(db, box, creds, changed)
            except mp.MailboxError as exc:
                if "expired" in str(exc).lower() or "revoked" in str(exc).lower():
                    box.status, box.last_error = "error", str(exc)[:500]
                    db.commit()
                    break
                continue
            found["checked"] += 1
            real = [e for e in events if e.kind in ("reply", "bounce")]
            if not real:
                continue
            event = next((e for e in real if e.kind == "bounce"), real[0])
            _record_event(db, message, event, now)
            found["replies" if event.kind == "reply" else "bounces"] += 1
    return found


def _record_event(db: Session, message: OutreachMessage, event: mp.ThreadEvent, now: datetime) -> None:
    status = "bounced" if event.kind == "bounce" else "replied"
    thread_messages = db.scalars(select(OutreachMessage).where(
        OutreachMessage.sequence_id == message.sequence_id, OutreachMessage.to_email == message.to_email)).all()
    for item in thread_messages:
        if item.status == "sent" and item.id == message.id:
            item.status = status
            item.replied_at = now
            item.reply_snippet = f"{event.sender}: {event.snippet}"[:1000]
        elif item.status in PENDING:
            item.status, item.error = "stopped", f"Stopped: they {status}"
    if event.kind == "bounce":
        suppress(db, message.to_email, "bounced", event.snippet[:200])
    elif STOP_WORDS.search(event.snippet or ""):
        suppress(db, message.to_email, "asked_to_stop", event.snippet[:200])
    if message.lead_id and event.kind == "reply":
        lead = db.get(Lead, message.lead_id)
        if lead and (lead.outreach_stage or "new") in ("new", "contacted"):
            lead.outreach_stage, lead.outreach_updated_at = "replied", now
            note = f"Email reply: {event.snippet[:300]}"
            lead.outreach_note = (note + ("\n" + lead.outreach_note if lead.outreach_note else ""))[:4000]
    db.commit()


def overview(db: Session) -> dict:
    today_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    boxes = db.scalars(select(Mailbox)).all()
    capacity = sum(b.daily_limit for b in boxes if b.status == "active")
    sent_today = sum((b.sent_today if b.sent_day == _today() else 0) for b in boxes)
    counts = dict(db.execute(select(OutreachMessage.status, func.count()).group_by(OutreachMessage.status)).all())
    sent_total = counts.get("sent", 0) + counts.get("replied", 0) + counts.get("bounced", 0)
    replied = counts.get("replied", 0)
    return {
        "mailboxes": len(boxes), "capacity_today": capacity, "sent_today": sent_today,
        "queued": counts.get("approved", 0), "to_review": counts.get("draft", 0),
        "sent_total": sent_total, "replied": replied, "bounced": counts.get("bounced", 0),
        "reply_rate": round(100 * replied / sent_total, 1) if sent_total else None,
        "sent_since_midnight": db.scalar(select(func.count()).select_from(OutreachMessage)
                                         .where(OutreachMessage.sent_at >= today_start)) or 0,
    }


# ============================================================== background worker

_worker: threading.Thread | None = None
_stop = threading.Event()
_last_follow_up = 0.0


def worker_tick() -> dict:
    global _last_follow_up
    result: dict[str, Any] = {}
    with SessionLocal() as db:
        result["sent"] = send_due(db)
        result["replies"] = check_replies(db)
        if time.time() - _last_follow_up > 600:
            _last_follow_up = time.time()
            result["follow_ups"] = draft_follow_ups(db)
    try:
        from app.services import autopilot  # local import: autopilot imports this module

        result["autopilot"] = autopilot.tick()
    except Exception:  # Autopilot problems never stop sending
        log.exception("autopilot tick failed")
    return result


def _loop() -> None:
    while not _stop.wait(settings.outreach_worker_interval_seconds):
        try:
            worker_tick()
        except Exception:  # never let the worker die
            log.exception("outreach worker tick failed")


def start_worker() -> None:
    global _worker
    if not settings.outreach_worker_enabled or (_worker and _worker.is_alive()):
        return
    _stop.clear()
    _worker = threading.Thread(target=_loop, name="ringo-outreach", daemon=True)
    _worker.start()


def stop_worker() -> None:
    _stop.set()
