"""Email verification without paid tools.

Built-in (free, unlimited): syntax, domain has mail servers (MX), disposable domains,
role addresses (info@, sales@ ...). Railway blocks port 25, so we cannot ask the
receiving server whether a mailbox exists; for that, an optional free Reoon key
(20 checks/day) does a deep check.

Results: valid | risky | invalid | unknown.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import EmailCheck

SYNTAX = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
ROLE = {"info", "contact", "hello", "sales", "support", "admin", "office", "team", "help", "service",
        "enquiries", "inquiries", "enquiry", "inquiry", "marketing", "billing", "accounts", "hr", "jobs",
        "careers", "noreply", "no-reply", "donotreply", "webmaster", "postmaster", "mail", "general", "booking",
        "reception", "customerservice", "privacy", "abuse", "press", "media", "legal"}
DISPOSABLE = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "temp-mail.org",
              "yopmail.com", "trashmail.com", "sharklasers.com", "getnada.com", "dispostable.com",
              "maildrop.cc", "throwawaymail.com", "fakeinbox.com", "mintemail.com", "mohmal.com", "emailondeck.com"}
NO_REPLY = re.compile(r"^(no-?reply|do-?not-?reply|bounce|mailer-daemon)", re.I)
CACHE_DAYS = 30

_mx_cache: dict[str, bool | None] = {}


def _has_mx(domain: str) -> bool | None:
    if domain in _mx_cache:
        return _mx_cache[domain]
    result: bool | None
    try:
        import dns.resolver

        try:
            answers = dns.resolver.resolve(domain, "MX", lifetime=6)
            result = any(str(r.exchange).strip(".") for r in answers)
        except dns.resolver.NoAnswer:
            # RFC 5321 fallback: a domain with an A record can still receive mail.
            try:
                dns.resolver.resolve(domain, "A", lifetime=6)
                result = True
            except Exception:
                result = False
        except (dns.resolver.NXDOMAIN, dns.resolver.NoNameservers):
            result = False
    except Exception:
        result = None  # DNS trouble: don't punish the address
    _mx_cache[domain] = result
    return result


def basic_check(email: str) -> tuple[str, str]:
    email = (email or "").strip().lower()
    if not SYNTAX.match(email) or ".." in email:
        return "invalid", "Not a valid email address"
    local, domain = email.split("@", 1)
    if NO_REPLY.match(local):
        return "invalid", "No-reply address"
    if domain in DISPOSABLE:
        return "invalid", "Disposable email domain"
    mx = _has_mx(domain)
    if mx is False:
        return "invalid", "Domain can't receive email (no mail server)"
    if local.split("+")[0] in ROLE:
        return "risky", "Shared inbox (e.g. info@): lower reply rate"
    if mx is None:
        return "unknown", "Couldn't check the domain's mail server"
    return "unknown", "Domain receives email; mailbox not deep-checked"


def _reoon(email: str) -> tuple[str, str] | None:
    key = (settings.reoon_api_key or "").strip()
    if not key:
        return None
    try:
        response = httpx.get("https://emailverifier.reoon.com/api/v1/verify",
                             params={"email": email, "key": key, "mode": "power"}, timeout=70.0)
        data = response.json()
    except Exception:
        return None
    status = str(data.get("status") or "").lower()
    if response.status_code != 200 or not status:
        return None
    mapping = {
        "safe": ("valid", "Mailbox exists (Reoon)"),
        "valid": ("valid", "Mailbox exists (Reoon)"),
        "invalid": ("invalid", "Mailbox doesn't exist (Reoon)"),
        "disabled": ("invalid", "Mailbox disabled (Reoon)"),
        "disposable": ("invalid", "Disposable address (Reoon)"),
        "spamtrap": ("invalid", "Spam trap (Reoon), never email this"),
        "inbox_full": ("risky", "Inbox full (Reoon)"),
        "catch_all": ("risky", "Catch-all domain: accepts any address (Reoon)"),
        "role_account": ("risky", "Shared inbox (Reoon)"),
        "unknown": ("unknown", "Server didn't answer (Reoon)"),
    }
    return mapping.get(status, ("unknown", f"Reoon: {status}"))


def verify_email(db: Session, email: str, *, deep: bool = False, use_cache: bool = True) -> dict:
    email = (email or "").strip().lower()
    cached = db.scalar(select(EmailCheck).where(EmailCheck.email == email)) if email else None
    if cached and use_cache:
        checked = cached.checked_at if cached.checked_at.tzinfo else cached.checked_at.replace(tzinfo=timezone.utc)
        fresh = datetime.now(timezone.utc) - checked < timedelta(days=CACHE_DAYS)
        if fresh and (not deep or cached.provider == "reoon"):
            return {"email": email, "result": cached.result, "note": cached.note, "provider": cached.provider}
    result, note = basic_check(email)
    provider = "basic"
    if deep and result != "invalid":
        deep_result = _reoon(email)
        if deep_result:
            result, note = deep_result
            provider = "reoon"
    if email:
        if cached:
            cached.result, cached.note, cached.provider = result, note[:300], provider
            cached.checked_at = datetime.now(timezone.utc)
        else:
            db.add(EmailCheck(email=email, result=result, note=note[:300], provider=provider))
        db.commit()
    return {"email": email, "result": result, "note": note, "provider": provider}


def deep_available() -> bool:
    return bool((settings.reoon_api_key or "").strip())
