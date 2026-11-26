"""Email outreach API: inboxes, sequences, AI drafts, approval, sending, replies, do-not-contact."""
from __future__ import annotations

import html
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import Mailbox, OutreachMessage, OutreachSequence, Suppression, User
from app.services import mail_providers as mp
from app.services import outreach as svc
from app.services.auth import get_current_user
from app.services.email_verify import deep_available
from app.services import inbox_health

router = APIRouter(prefix="/outreach", tags=["outreach"])


def _fail(exc: Exception) -> HTTPException:
    return HTTPException(422, str(exc))


class SmtpIn(BaseModel):
    email: str
    display_name: str | None = None
    smtp_host: str
    smtp_port: int = 587
    imap_host: str | None = None
    imap_port: int = 993
    username: str | None = None
    password: str


class MailboxPatch(BaseModel):
    daily_limit: int | None = None
    min_gap_seconds: int | None = None
    status: str | None = None
    display_name: str | None = None
    signature: str | None = None


class SequenceIn(BaseModel):
    name: str | None = None
    campaign_id: int | None = None
    client_id: int | None = None
    brief: str | None = None
    sender_name: str | None = None
    footer: str | None = None
    title_keywords: list[str] | str | None = None
    use_company_emails: bool | None = None
    mailbox_ids: list[int] | None = None
    steps: list[dict] | None = None
    status: str | None = None


class DraftIn(BaseModel):
    limit: int = 20
    lead_ids: list[int] | None = None


class MessagePatch(BaseModel):
    subject: str | None = None
    body: str | None = None
    to_email: str | None = None
    to_name: str | None = None
    status: str | None = None
    force: bool = False


class IdsIn(BaseModel):
    ids: list[int]
    deep: bool = False
    status: str | None = None


class SuppressIn(BaseModel):
    values: list[str] | str
    note: str | None = None


# ------------------------------------------------------------------ status

@router.get("/status")
def status(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return {**mp.provider_status(), "deep_verify": deep_available(), "overview": svc.overview(db),
            "worker": svc.settings.outreach_worker_enabled}


# ------------------------------------------------------------------ mailboxes

@router.get("/mailboxes")
def mailboxes(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return [svc.mailbox_dict(b) for b in db.scalars(select(Mailbox).order_by(Mailbox.id)).all()]


@router.post("/oauth/{provider}/start")
def oauth_start(provider: str, user: User = Depends(get_current_user)):
    if provider not in ("gmail", "outlook"):
        raise HTTPException(404, "Unknown mailbox type")
    try:
        if not mp.secret_ready():
            raise mp.MailboxError("Add RINGO_SECRET_KEY (any long random text) in Railway → ringo-api → Variables first.")
        return {"url": mp.oauth_url(provider, mp.make_state(provider, int(user.id)))}
    except mp.MailboxError as exc:
        raise _fail(exc) from exc


@router.get("/oauth/{provider}/callback")
def oauth_callback(provider: str, request: Request, db: Session = Depends(get_db)):
    base = mp.public_url()
    params = request.query_params
    if params.get("error"):
        reason = params.get("error_description") or params.get("error")
        return RedirectResponse(f"{base}/?view=outreach&mailbox_error={quote(str(reason)[:200])}", status_code=302)
    try:
        mp.read_state(params.get("state", ""), provider)
        email, name, creds = mp.exchange_code(provider, params.get("code", ""))
        svc.save_oauth_mailbox(db, provider, email, name, creds)
    except mp.MailboxError as exc:
        return RedirectResponse(f"{base}/?view=outreach&mailbox_error={quote(str(exc)[:240])}", status_code=302)
    return RedirectResponse(f"{base}/?view=outreach&mailbox_connected={quote(email)}", status_code=302)


@router.post("/mailboxes/smtp", status_code=201)
def add_smtp(payload: SmtpIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.mailbox_dict(svc.save_smtp_mailbox(db, payload.model_dump()))
    except (svc.OutreachError, mp.MailboxError) as exc:
        raise _fail(exc) from exc


@router.patch("/mailboxes/{mailbox_id}")
def patch_mailbox(mailbox_id: int, payload: MailboxPatch, db: Session = Depends(get_db),
                  _user: User = Depends(get_current_user)):
    box = db.get(Mailbox, mailbox_id)
    if not box:
        raise HTTPException(404, "Inbox not found")
    return svc.mailbox_dict(svc.update_mailbox(db, box, payload.model_dump(exclude_unset=True)))


@router.post("/mailboxes/{mailbox_id}/test")
def test_mailbox(mailbox_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    box = db.get(Mailbox, mailbox_id)
    if not box:
        raise HTTPException(404, "Inbox not found")
    try:
        return {"ok": True, "message": svc.test_mailbox(db, box)}
    except (svc.OutreachError, mp.MailboxError) as exc:
        raise _fail(exc) from exc


@router.delete("/mailboxes/{mailbox_id}", status_code=204)
def delete_mailbox(mailbox_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    box = db.get(Mailbox, mailbox_id)
    if box:
        for message in db.scalars(select(OutreachMessage).where(OutreachMessage.mailbox_id == box.id,
                                                                OutreachMessage.status == "approved")).all():
            message.mailbox_id = None
        db.delete(box)
        db.commit()


# ------------------------------------------------------------------ sequences

@router.get("/sequences")
def sequences(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    rows = db.scalars(select(OutreachSequence).where(OutreachSequence.status != "archived")
                      .order_by(OutreachSequence.id.desc())).all()
    return [svc.sequence_dict(db, s) for s in rows]


@router.post("/sequences", status_code=201)
def create_sequence(payload: SequenceIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    try:
        return svc.sequence_dict(db, svc.save_sequence(db, payload.model_dump(exclude_unset=True)))
    except svc.OutreachError as exc:
        raise _fail(exc) from exc


@router.put("/sequences/{sequence_id}")
def update_sequence(sequence_id: int, payload: SequenceIn, db: Session = Depends(get_db),
                    _user: User = Depends(get_current_user)):
    sequence = db.get(OutreachSequence, sequence_id)
    if not sequence:
        raise HTTPException(404, "Sequence not found")
    try:
        return svc.sequence_dict(db, svc.save_sequence(db, payload.model_dump(exclude_unset=True), sequence))
    except svc.OutreachError as exc:
        raise _fail(exc) from exc


@router.delete("/sequences/{sequence_id}", status_code=204)
def archive_sequence(sequence_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    sequence = db.get(OutreachSequence, sequence_id)
    if sequence:
        sequence.status = "archived"
        for message in db.scalars(select(OutreachMessage).where(OutreachMessage.sequence_id == sequence.id,
                                                                OutreachMessage.status.in_(svc.PENDING))).all():
            message.status, message.error = "stopped", "Sequence archived"
        db.commit()


@router.get("/sequences/{sequence_id}/recipients")
def recipients(sequence_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    sequence = db.get(OutreachSequence, sequence_id)
    if not sequence:
        raise HTTPException(404, "Sequence not found")
    try:
        people = svc.candidate_recipients(db, sequence)
    except svc.OutreachError as exc:
        raise _fail(exc) from exc
    return {"total": len(people), "people_with_title": sum(1 for p in people if p.get("title")),
            "sample": people[:25]}


@router.post("/sequences/{sequence_id}/draft")
def draft(sequence_id: int, payload: DraftIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    sequence = db.get(OutreachSequence, sequence_id)
    if not sequence:
        raise HTTPException(404, "Sequence not found")
    try:
        return svc.draft_first_emails(db, sequence, limit=payload.limit, lead_ids=payload.lead_ids)
    except svc.OutreachError as exc:
        raise _fail(exc) from exc


# ------------------------------------------------------------------ messages

@router.get("/messages")
def messages(sequence_id: int | None = None, status: str | None = None, limit: int = 200,
             db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    query = select(OutreachMessage)
    if sequence_id:
        query = query.where(OutreachMessage.sequence_id == sequence_id)
    if status and status != "all":
        query = query.where(OutreachMessage.status.in_(status.split(",")))
    rows = db.scalars(query.order_by(OutreachMessage.updated_at.desc(), OutreachMessage.id.desc())
                      .limit(max(1, min(1000, limit)))).all()
    return [svc.message_dict(m) for m in rows]


@router.get("/messages/{message_id}/addresses")
def message_addresses(message_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    """Addresses this email could go to: the company's decision-makers and inboxes."""
    message = db.get(OutreachMessage, message_id)
    if not message:
        raise HTTPException(404, "Email not found")
    return svc.address_options(db, message)


@router.patch("/messages/{message_id}")
def patch_message(message_id: int, payload: MessagePatch, db: Session = Depends(get_db),
                  _user: User = Depends(get_current_user)):
    message = db.get(OutreachMessage, message_id)
    if not message:
        raise HTTPException(404, "Email not found")
    try:
        return svc.message_dict(svc.edit_message(db, message, payload.model_dump(exclude_unset=True)))
    except svc.OutreachError as exc:
        raise _fail(exc) from exc


@router.post("/messages/approve")
def approve(payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return svc.approve_messages(db, payload.ids)


@router.post("/messages/unapprove")
def unapprove(payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    count = 0
    for message in db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(payload.ids),
                                                            OutreachMessage.status == "approved")).all():
        message.status, message.scheduled_at = "draft", None
        count += 1
    db.commit()
    return {"returned_to_review": count}


@router.post("/messages/skip")
def skip(payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    count = 0
    for message in db.scalars(select(OutreachMessage).where(OutreachMessage.id.in_(payload.ids),
                                                            OutreachMessage.status.in_(("draft", "failed")))).all():
        message.status, message.error = "skipped", "Skipped by you"
        count += 1
    db.commit()
    return {"skipped": count}


@router.post("/messages/verify")
def verify(payload: IdsIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return svc.verify_messages(db, payload.ids, deep=payload.deep)


@router.post("/process")
def process_now(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    """Send whatever is due right now and check for replies (the worker also does this every ~20s)."""
    return {"sent": svc.send_due(db), "replies": svc.check_replies(db, force=True)}


# ------------------------------------------------------------------ do-not-contact

@router.get("/suppressions")
def suppressions(db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    return [svc.suppression_dict(s) for s in db.scalars(select(Suppression).order_by(Suppression.id.desc())
                                                        .limit(2000)).all()]


@router.post("/suppressions")
def add_suppressions(payload: SuppressIn, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    values = payload.values if isinstance(payload.values, list) else payload.values.replace(",", "\n").split("\n")
    added = [svc.suppress(db, v, "manual", payload.note) for v in values if v.strip()]
    return {"added": len([a for a in added if a])}


@router.delete("/suppressions/{item_id}", status_code=204)
def delete_suppression(item_id: int, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    item = db.get(Suppression, item_id)
    if item:
        db.delete(item)
        db.commit()


# ------------------------------------------------------------------ public unsubscribe (no login)

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>body{{font-family:system-ui,sans-serif;background:#f4f2ec;color:#1d2433;display:grid;
place-items:center;min-height:100vh;margin:0}}main{{background:#fff;padding:32px 36px;border-radius:14px;max-width:420px;
box-shadow:0 10px 30px rgba(0,0,0,.08);text-align:center}}button{{background:#1d2433;color:#fff;border:0;border-radius:10px;
padding:12px 22px;font-size:15px;cursor:pointer}}p{{color:#5b6475;line-height:1.5}}</style></head><body><main>{body}</main></body></html>"""


@router.get("/u/{token}", response_class=HTMLResponse)
def unsubscribe_page(token: str):
    body = (f"<h2>Unsubscribe</h2><p>Click below and you won't get any more emails from us.</p>"
            f"<form method='post'><button type='submit'>Unsubscribe</button></form>")
    return HTMLResponse(PAGE.format(title="Unsubscribe", body=body))


@router.post("/u/{token}", response_class=HTMLResponse)
def unsubscribe(token: str, db: Session = Depends(get_db)):
    email = svc.handle_unsubscribe(db, token)
    if not email:
        return HTMLResponse(PAGE.format(title="Link not valid", body="<h2>Link not valid</h2><p>Reply to the email "
                                        "with \"unsubscribe\" and we'll remove you.</p>"), status_code=400)
    return HTMLResponse(PAGE.format(title="Unsubscribed", body=f"<h2>You're unsubscribed</h2><p>{html.escape(email)} "
                                    "won't receive any more emails from us.</p>"))


# ------------------------------------------------------------------ inbox health

@router.get("/inbox-health")
def inbox_health_overview(refresh: bool = False, db: Session = Depends(get_db), _user: User = Depends(get_current_user)):
    """Health of every domain you send from (one entry per domain, with its inboxes)."""
    emails = [m.email for m in db.scalars(select(Mailbox).order_by(Mailbox.id)).all()]
    reports = []
    for domain, boxes in inbox_health.sending_domains(emails).items():
        try:
            reports.append(inbox_health.check_domain(domain, mailboxes=boxes, refresh=refresh))
        except inbox_health.InboxHealthError as exc:
            reports.append({"domain": domain, "error": str(exc), "mailboxes": boxes, "checks": []})
    return {"domains": reports}


@router.get("/inbox-health/check")
def inbox_health_check(domain: str, refresh: bool = False, _user: User = Depends(get_current_user)):
    """Check any domain, e.g. one you're about to start sending from."""
    try:
        return inbox_health.check_domain(domain, refresh=refresh)
    except inbox_health.InboxHealthError as exc:
        raise _fail(exc)
