"""Calendars + video for Autopilot meetings: Google Calendar (+ Google Meet), Zoom and Zoho Calendar.

All three use free plans and OAuth, so RINGO never sees a password:

* Google Calendar: reuses the Gmail OAuth client (GOOGLE_OAUTH_CLIENT_ID/SECRET). Scope calendar.events lets RINGO
  read busy times and create events with a Google Meet link; Google emails the invite to the prospect.
* Zoom: a free "General app" (user-managed OAuth) in marketplace.zoom.us. RINGO only creates meetings (join links).
  Free Zoom calls end after 40 minutes.
* Zoho Calendar: a "Server-based application" in api-console.zoho.com. Reads free/busy and creates events.

Tokens are encrypted with RINGO_SECRET_KEY (same as mailboxes).
"""
from __future__ import annotations

import base64
import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import CalendarConnection
from app.services import mail_providers as mp

log = logging.getLogger(__name__)

PROVIDERS = ("google", "zoom", "zoho")
LABELS = {"google": "Google Calendar", "zoom": "Zoom", "zoho": "Zoho Calendar"}
GOOGLE_SCOPES = "openid email https://www.googleapis.com/auth/calendar.events"
GOOGLE_CAL = "https://www.googleapis.com/calendar/v3/calendars/primary"
ZOOM_API = "https://api.zoom.us/v2"
ZOHO_SCOPES = "ZohoCalendar.calendar.READ,ZohoCalendar.event.ALL,ZohoCalendar.freebusy.READ,AaaServer.profile.READ"


class CalendarError(RuntimeError):
    """Readable problem with a calendar connection."""


# ------------------------------------------------------------------ http (swappable in tests)

HttpFn = Callable[..., httpx.Response]


def _default_http(method: str, url: str, **kwargs) -> httpx.Response:
    kwargs.setdefault("timeout", 25.0)
    return httpx.request(method, url, **kwargs)


_http: HttpFn = _default_http


def set_http(fn: HttpFn | None) -> None:
    global _http
    _http = fn or _default_http


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {"items": data}


def _error(provider: str, response: httpx.Response) -> CalendarError:
    data = _json(response)
    reason = data.get("error_description") or data.get("message") or data.get("error") or response.text[:200]
    if isinstance(reason, dict):
        reason = reason.get("message") or json.dumps(reason)[:200]
    if response.status_code in (401, 403):
        return CalendarError(f"{LABELS[provider]} refused the request ({reason}). Click Reconnect.")
    return CalendarError(f"{LABELS[provider]} error {response.status_code}: {str(reason)[:200]}")


# ------------------------------------------------------------------ config / status

def configured(provider: str) -> bool:
    if provider == "google":
        return bool(settings.google_oauth_client_id and settings.google_oauth_client_secret)
    if provider == "zoom":
        return bool(settings.zoom_oauth_client_id and settings.zoom_oauth_client_secret)
    if provider == "zoho":
        return bool(settings.zoho_oauth_client_id and settings.zoho_oauth_client_secret)
    return False


def redirect_uri(provider: str) -> str:
    return f"{mp.public_url()}/api/autopilot/calendar/{provider}/callback"


def connection(db: Session, provider: str) -> CalendarConnection | None:
    return db.scalar(select(CalendarConnection).where(CalendarConnection.provider == provider))


def connection_dict(conn: CalendarConnection) -> dict:
    return {"provider": conn.provider, "label": LABELS.get(conn.provider, conn.provider), "email": conn.email,
            "status": conn.status, "last_error": conn.last_error,
            "created_at": conn.created_at.isoformat() if conn.created_at else None}


def status(db: Session) -> dict:
    conns = {c.provider: c for c in db.scalars(select(CalendarConnection)).all()}
    return {
        "secret_ready": mp.secret_ready(),
        "calcom_webhook": bool(settings.calcom_webhook_secret),
        "calcom_webhook_url": f"{mp.public_url()}/api/autopilot/calcom/webhook",
        "providers": [
            {"provider": p, "label": LABELS[p], "configured": configured(p), "redirect_uri": redirect_uri(p),
             "connection": connection_dict(conns[p]) if p in conns else None}
            for p in PROVIDERS
        ],
    }


# ------------------------------------------------------------------ OAuth

def oauth_url(provider: str, state: str) -> str:
    if provider not in PROVIDERS:
        raise CalendarError("Unknown calendar")
    if not configured(provider):
        raise CalendarError(f"{LABELS[provider]} isn't set up yet: add its client ID and secret in Railway first.")
    if provider == "google":
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": settings.google_oauth_client_id, "redirect_uri": redirect_uri("google"),
            "response_type": "code", "scope": GOOGLE_SCOPES, "access_type": "offline", "prompt": "consent",
            "include_granted_scopes": "true", "state": state})
    if provider == "zoom":
        return "https://zoom.us/oauth/authorize?" + urlencode({
            "response_type": "code", "client_id": settings.zoom_oauth_client_id,
            "redirect_uri": redirect_uri("zoom"), "state": state})
    return f"{settings.zoho_accounts_url.rstrip('/')}/oauth/v2/auth?" + urlencode({
        "scope": ZOHO_SCOPES, "client_id": settings.zoho_oauth_client_id, "response_type": "code",
        "access_type": "offline", "prompt": "consent", "redirect_uri": redirect_uri("zoho"), "state": state})


def _zoho_calendar_host(accounts: str) -> str:
    host = accounts.rstrip("/").replace("https://", "").replace("http://", "")
    if not host.startswith("accounts."):
        return "https://calendar.zoho.com"
    return "https://calendar." + host[len("accounts."):]


def _token(provider: str, data: dict, accounts: str | None = None) -> dict:
    if provider == "google":
        response = _http("POST", "https://oauth2.googleapis.com/token", data={
            **data, "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_client_secret})
    elif provider == "zoom":
        basic = base64.b64encode(f"{settings.zoom_oauth_client_id}:{settings.zoom_oauth_client_secret}".encode()).decode()
        response = _http("POST", "https://zoom.us/oauth/token", data=data, headers={"Authorization": f"Basic {basic}"})
    else:
        base = (accounts or settings.zoho_accounts_url).rstrip("/")
        response = _http("POST", f"{base}/oauth/v2/token", data={
            **data, "client_id": settings.zoho_oauth_client_id, "client_secret": settings.zoho_oauth_client_secret})
    payload = _json(response)
    if response.status_code != 200 or not payload.get("access_token"):
        reason = payload.get("error_description") or payload.get("reason") or payload.get("error") or response.text[:160]
        if str(reason) in ("invalid_grant", "invalid_code") or "invalid_grant" in str(reason):
            raise CalendarError(f"{LABELS[provider]} sign-in expired. Click Reconnect."
                                + (" (Google test-mode apps expire every 7 days.)" if provider == "google" else ""))
        raise CalendarError(f"{LABELS[provider]} sign-in failed: {reason}")
    return payload


def exchange_code(provider: str, code: str, params: dict | None = None) -> tuple[str | None, dict, dict]:
    """Returns (email, credentials, settings)."""
    params = params or {}
    accounts = None
    if provider == "zoho":
        accounts = str(params.get("accounts-server") or settings.zoho_accounts_url).rstrip("/")
        if not accounts.startswith("https://accounts.zoho") and not accounts.startswith("https://accounts.zohocloud"):
            accounts = settings.zoho_accounts_url.rstrip("/")
    tokens = _token(provider, {"grant_type": "authorization_code", "code": code,
                               "redirect_uri": redirect_uri(provider)}, accounts)
    creds = {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
             "expires_at": time.time() + int(tokens.get("expires_in", 3600)) - 60}
    if not creds["refresh_token"]:
        raise CalendarError(f"{LABELS[provider]} didn't return a long-term token. Remove RINGO's access in your "
                            "account's connected apps and connect again.")
    headers = _auth(provider, creds["access_token"])
    extra: dict[str, Any] = {}
    email = None
    if provider == "google":
        info = _http("GET", "https://openidconnect.googleapis.com/v1/userinfo", headers=headers)
        email = _json(info).get("email") if info.status_code == 200 else None
    elif provider == "zoom":
        me = _http("GET", f"{ZOOM_API}/users/me", headers=headers)
        if me.status_code != 200:
            raise _error("zoom", me)
        email = _json(me).get("email")
    else:
        extra["accounts"] = accounts
        extra["calendar_host"] = _zoho_calendar_host(accounts or "")
        info = _http("GET", f"{accounts}/oauth/user/info", headers=headers)
        if info.status_code == 200:
            data = _json(info)
            email = data.get("Email") or data.get("email")
        cals = _http("GET", f"{extra['calendar_host']}/api/v1/calendars", headers=headers)
        if cals.status_code != 200:
            raise _error("zoho", cals)
        items = _json(cals).get("calendars") or []
        default = next((c for c in items if c.get("isdefault") in (True, "true")), items[0] if items else None)
        if not default or not default.get("uid"):
            raise CalendarError("No Zoho calendar found in this account.")
        extra["calendar_uid"] = default["uid"]
        extra["calendar_name"] = default.get("name")
    return (str(email).lower() if email else None), creds, extra


def save_connection(db: Session, provider: str, email: str | None, creds: dict, extra: dict) -> CalendarConnection:
    conn = connection(db, provider) or CalendarConnection(provider=provider)
    conn.email = email
    conn.secret = mp.encrypt_secret(creds)
    conn.settings = extra
    conn.status, conn.last_error = "active", None
    db.add(conn)
    db.commit()
    db.refresh(conn)
    return conn


def _auth(provider: str, token: str) -> dict:
    return {"Authorization": f"Zoho-oauthtoken {token}" if provider == "zoho" else f"Bearer {token}"}


def _access(db: Session, conn: CalendarConnection) -> str:
    try:
        creds = mp.decrypt_secret(conn.secret)
    except mp.MailboxError as exc:
        raise CalendarError(str(exc)) from exc
    if creds.get("access_token") and float(creds.get("expires_at") or 0) > time.time():
        return creds["access_token"]
    if not creds.get("refresh_token"):
        raise CalendarError(f"{LABELS[conn.provider]} connection expired. Click Reconnect.")
    try:
        tokens = _token(conn.provider, {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"]},
                        (conn.settings or {}).get("accounts"))
    except CalendarError as exc:
        conn.status, conn.last_error = "error", str(exc)[:500]
        db.commit()
        raise
    creds["access_token"] = tokens["access_token"]
    creds["expires_at"] = time.time() + int(tokens.get("expires_in", 3600)) - 60
    if tokens.get("refresh_token"):
        creds["refresh_token"] = tokens["refresh_token"]
    conn.secret = mp.encrypt_secret(creds)
    db.commit()
    return creds["access_token"]


# ------------------------------------------------------------------ free / busy

Busy = list[tuple[datetime, datetime]]


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        if len(text) == 16 and text.endswith("Z") and "T" in text:  # 20241028T103000Z
            return datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        if len(text) == 10 and text[4] == "-":  # all-day date
            return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _google_busy(db: Session, conn: CalendarConnection, start: datetime, end: datetime) -> Busy:
    token = _access(db, conn)
    response = _http("GET", f"{GOOGLE_CAL}/events", headers=_auth("google", token), params={
        "timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
        "orderBy": "startTime", "maxResults": "250"})
    if response.status_code != 200:
        raise _error("google", response)
    busy: Busy = []
    for item in _json(response).get("items") or []:
        if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
            continue
        s = _parse_dt((item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date"))
        e = _parse_dt((item.get("end") or {}).get("dateTime") or (item.get("end") or {}).get("date"))
        if s and e:
            busy.append((s, e))
    return busy


def _zoho_busy(db: Session, conn: CalendarConnection, start: datetime, end: datetime) -> Busy:
    token = _access(db, conn)
    host = (conn.settings or {}).get("calendar_host") or "https://calendar.zoho.com"
    response = _http("GET", f"{host}/api/v1/calendars/freebusy", headers=_auth("zoho", token), params={
        "uemail": conn.email or "", "sdate": start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"),
        "edate": end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S"), "ftype": "eventbased"})
    if response.status_code != 200:
        raise _error("zoho", response)
    busy: Busy = []
    for item in _json(response).get("freebusy") or []:
        if str(item.get("fbtype") or "busy").lower() != "busy":
            continue
        s, e = _parse_dt(item.get("startTime")), _parse_dt(item.get("endTime"))
        if s and e:
            busy.append((s, e))
    return busy


def busy_times(db: Session, start: datetime, end: datetime) -> tuple[Busy, list[str]]:
    """Busy blocks from every connected calendar. Returns (busy, sources_used)."""
    busy: Busy = []
    used: list[str] = []
    for provider, reader in (("google", _google_busy), ("zoho", _zoho_busy)):
        conn = connection(db, provider)
        if conn is None or conn.status != "active":
            continue
        try:
            busy += reader(db, conn, start, end)
            used.append(provider)
        except CalendarError as exc:
            log.warning("calendar busy read failed for %s: %s", provider, exc)
    return busy, used


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "America/New_York")
    except Exception:  # unknown zone
        return ZoneInfo("America/New_York")


PREFERRED_HOURS = (10, 14, 11, 15, 9, 16, 13)


def free_slots(db: Session, *, tz: str | None, count: int = 3, duration: int = 30,
               now: datetime | None = None, busy: Busy | None = None) -> tuple[list[datetime], list[str]]:
    """Up to `count` free meeting starts on different weekdays, in the prospect's business hours (9-17)."""
    zone = _zone(tz)
    now = (now or datetime.now(timezone.utc)).astimezone(zone)
    first = now.date() + timedelta(days=1)
    horizon_end = datetime.combine(first + timedelta(days=12), datetime.min.time(), zone)
    sources: list[str] = []
    if busy is None:
        busy, sources = busy_times(db, now, horizon_end)
    slots: list[datetime] = []
    day: date = first
    while len(slots) < count and day < horizon_end.date():
        if day.weekday() < 5:
            for hour in PREFERRED_HOURS:
                start = datetime.combine(day, datetime.min.time(), zone).replace(hour=hour)
                end = start + timedelta(minutes=duration)
                if start < now + timedelta(hours=16):
                    continue
                if any(s < end and e > start for s, e in busy):
                    continue
                slots.append(start)
                break
        day += timedelta(days=1)
    return slots, sources


def format_slot(slot: datetime, tz: str | None) -> str:
    local = slot.astimezone(_zone(tz))
    hour = local.strftime("%I:%M %p").lstrip("0")
    return f"{local.strftime('%a %b')} {local.day}, {hour} {local.tzname() or ''}".strip()


# ------------------------------------------------------------------ booking

def _zoom_meeting(db: Session, start: datetime, duration: int, title: str, agenda: str) -> dict:
    conn = connection(db, "zoom")
    if conn is None or conn.status != "active":
        raise CalendarError("Zoom isn't connected.")
    token = _access(db, conn)
    response = _http("POST", f"{ZOOM_API}/users/me/meetings", headers=_auth("zoom", token), json={
        "topic": title[:190], "type": 2, "start_time": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration": duration, "timezone": "UTC", "agenda": agenda[:1900],
        "settings": {"join_before_host": True, "waiting_room": False}})
    if response.status_code not in (200, 201):
        raise _error("zoom", response)
    data = _json(response)
    return {"event_id": str(data.get("id") or ""), "join_url": data.get("join_url")}


def _google_event(db: Session, *, start: datetime, end: datetime, title: str, description: str,
                  attendee: dict, meet: bool, location: str | None) -> dict:
    conn = connection(db, "google")
    if conn is None or conn.status != "active":
        raise CalendarError("Google Calendar isn't connected.")
    token = _access(db, conn)
    body: dict[str, Any] = {
        "summary": title[:250], "description": description[:7000],
        "start": {"dateTime": start.astimezone(timezone.utc).isoformat()},
        "end": {"dateTime": end.astimezone(timezone.utc).isoformat()},
        "attendees": [{"email": attendee["email"], **({"displayName": attendee["name"]} if attendee.get("name") else {})}],
        "reminders": {"useDefault": True},
    }
    if location:
        body["location"] = location[:500]
    if meet:
        body["conferenceData"] = {"createRequest": {"requestId": uuid.uuid4().hex,
                                                    "conferenceSolutionKey": {"type": "hangoutsMeet"}}}
    response = _http("POST", f"{GOOGLE_CAL}/events", headers=_auth("google", token), json=body,
                     params={"conferenceDataVersion": "1" if meet else "0", "sendUpdates": "all"})
    if response.status_code not in (200, 201):
        raise _error("google", response)
    data = _json(response)
    join = data.get("hangoutLink")
    for entry in ((data.get("conferenceData") or {}).get("entryPoints") or []):
        if entry.get("entryPointType") == "video" and entry.get("uri"):
            join = join or entry["uri"]
    return {"event_id": data.get("id"), "join_url": join, "html_link": data.get("htmlLink")}


def _zoho_event(db: Session, *, start: datetime, end: datetime, title: str, description: str,
                attendee: dict, location: str | None) -> dict:
    conn = connection(db, "zoho")
    if conn is None or conn.status != "active":
        raise CalendarError("Zoho Calendar isn't connected.")
    token = _access(db, conn)
    cfg = conn.settings or {}
    host = cfg.get("calendar_host") or "https://calendar.zoho.com"
    eventdata: dict[str, Any] = {
        "title": title[:250], "description": description[:9000],
        "dateandtime": {"start": start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                        "end": end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "timezone": "UTC"},
        "attendees": [{"email": attendee["email"], "permission": 1, "attendance": 1}],
    }
    if location:
        eventdata["location"] = location[:250]
        if location.startswith("http"):
            eventdata["url"] = location
    response = _http("POST", f"{host}/api/v1/calendars/{cfg.get('calendar_uid')}/events",
                     headers=_auth("zoho", token), params={"eventdata": json.dumps(eventdata)})
    if response.status_code not in (200, 201):
        raise _error("zoho", response)
    events = _json(response).get("events") or []
    return {"event_id": (events[0] or {}).get("uid") if events else None, "join_url": None}


def book(db: Session, *, start: datetime, duration: int, title: str, description: str, attendee: dict,
         calendar: str = "google", video: str = "meet") -> dict:
    """Create the meeting. calendar: google|zoho|none. video: meet|zoom|none.

    Returns {calendar_provider, video_provider, event_id, join_url, invite_sent, warnings}.
    """
    end = start + timedelta(minutes=duration)
    out: dict[str, Any] = {"calendar_provider": None, "video_provider": None, "event_id": None, "join_url": None,
                           "invite_sent": False, "warnings": []}
    zoom_link = None
    if video == "zoom":
        zoom = _zoom_meeting(db, start, duration, title, description)
        zoom_link = zoom["join_url"]
        out.update(video_provider="zoom", join_url=zoom_link, event_id=zoom["event_id"])
    if calendar == "google":
        event = _google_event(db, start=start, end=end, title=title, description=(
            description + (f"\n\nJoin Zoom: {zoom_link}" if zoom_link else "")), attendee=attendee,
            meet=video == "meet", location=zoom_link)
        out.update(calendar_provider="google", event_id=event["event_id"], invite_sent=True)
        if video == "meet":
            out.update(video_provider="meet", join_url=event.get("join_url"))
    elif calendar == "zoho":
        event = _zoho_event(db, start=start, end=end, title=title, description=(
            description + (f"\n\nJoin Zoom: {zoom_link}" if zoom_link else "")), attendee=attendee, location=zoom_link)
        out.update(calendar_provider="zoho", event_id=event["event_id"], invite_sent=True)
        if video == "meet":
            out["warnings"].append("Google Meet links need Google Calendar; add a Zoom link or send one by hand.")
    elif video == "meet":
        out["warnings"].append("Google Meet needs Google Calendar connected.")
    if not out["invite_sent"]:
        out["warnings"].append("No calendar connected: put the time and link in your reply so they have it.")
    return out
