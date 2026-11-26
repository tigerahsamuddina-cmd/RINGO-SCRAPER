"""Send email and detect replies through connected inboxes.

* Gmail / Google Workspace: Gmail API over HTTPS (OAuth, scopes gmail.send + gmail.readonly).
* Outlook / Microsoft 365: Microsoft Graph over HTTPS (OAuth, Mail.Send + Mail.Read).
* SMTP/IMAP: any provider (Hostinger, cPanel, Titan...). Railway Hobby blocks mail ports, so
  when MAIL_RELAY_URL/MAIL_RELAY_SECRET are set, SMTP and IMAP go through the RINGO mail relay
  (apps/mail-relay-vercel, a free Vercel function) over HTTPS instead of direct sockets.

Tokens are encrypted at rest with RINGO_SECRET_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import imaplib
import json
import re
import smtplib
import ssl
import time
from email import policy as email_policy
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

from app.core.config import settings

GOOGLE_SCOPES = "openid email https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly"
MS_SCOPES = "offline_access openid email User.Read Mail.Send Mail.Read"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GRAPH = "https://graph.microsoft.com/v1.0/me"
MS_IMMUTABLE = {"Prefer": 'IdType="ImmutableId"'}
AUTO_REPLY = re.compile(r"(automatic reply|auto[- ]?reply|out of (the )?office|autoreply|away from)", re.I)
BOUNCE_FROM = re.compile(r"(mailer-daemon|postmaster|mail delivery)", re.I)
BOUNCE_SUBJECT = re.compile(r"(undeliver|delivery status notification|delivery has failed|returned mail|failure notice|"
                            r"mail delivery failed|address not found)", re.I)


class MailboxError(RuntimeError):
    """User-facing mailbox problem (bad credentials, expired connection, blocked port...)."""


# ------------------------------------------------------------------ secrets

def _fernet():
    secret = (settings.ringo_secret_key or "").strip()
    if len(secret) < 16:
        raise MailboxError("Add RINGO_SECRET_KEY (any long random text) in Railway → ringo-api → Variables first.")
    from cryptography.fernet import Fernet

    key = base64.urlsafe_b64encode(hashlib.sha256(("ringo-mailbox:" + secret).encode()).digest())
    return Fernet(key)


def encrypt_secret(data: dict) -> str:
    return _fernet().encrypt(json.dumps(data).encode()).decode()


def decrypt_secret(token: str | None) -> dict:
    if not token:
        return {}
    try:
        return json.loads(_fernet().decrypt(token.encode()).decode())
    except MailboxError:
        raise
    except Exception as exc:
        raise MailboxError("Saved mailbox credentials can't be read (was RINGO_SECRET_KEY changed?). Reconnect it.") from exc


def secret_ready() -> bool:
    return len((settings.ringo_secret_key or "").strip()) >= 16


def sign(value: str) -> str:
    secret = (settings.ringo_secret_key or "ringo-dev-only").encode()
    return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()[:32]


def make_state(provider: str, user_id: int) -> str:
    payload = f"{provider}.{user_id}.{int(time.time())}"
    return base64.urlsafe_b64encode(f"{payload}.{sign(payload)}".encode()).decode().rstrip("=")


def read_state(state: str, provider: str, max_age: int = 900) -> int:
    try:
        raw = base64.urlsafe_b64decode(state + "=" * (-len(state) % 4)).decode()
        p, user_id, ts, signature = raw.split(".")
    except Exception as exc:
        raise MailboxError("The sign-in link is invalid. Start again.") from exc
    if p != provider or not hmac.compare_digest(signature, sign(f"{p}.{user_id}.{ts}")):
        raise MailboxError("The sign-in link is invalid. Start again.")
    if time.time() - int(ts) > max_age:
        raise MailboxError("The sign-in link expired. Start again.")
    return int(user_id)


# ------------------------------------------------------------------ config

def public_url() -> str:
    url = (settings.public_app_url or "").strip().rstrip("/")
    if url:
        return url
    for origin in settings.cors_origins:
        if origin.startswith("https://"):
            return origin.rstrip("/")
    return (settings.cors_origins[0] if settings.cors_origins else "http://localhost:3000").rstrip("/")


def redirect_uri(provider: str) -> str:
    return f"{public_url()}/api/outreach/oauth/{provider}/callback"


def provider_status() -> dict:
    return {
        "secret_ready": secret_ready(),
        "gmail": bool(settings.google_oauth_client_id and settings.google_oauth_client_secret),
        "outlook": bool(settings.microsoft_oauth_client_id and settings.microsoft_oauth_client_secret),
        "smtp": True,
        "relay": relay_ready(),
        "redirect_uris": {"gmail": redirect_uri("gmail"), "outlook": redirect_uri("outlook")},
        "public_url": public_url(),
    }


# ------------------------------------------------------------------ http (swappable in tests)

HttpFn = Callable[..., httpx.Response]


def _default_http(method: str, url: str, **kwargs) -> httpx.Response:
    kwargs.setdefault("timeout", 30.0)
    return httpx.request(method, url, **kwargs)


_http: HttpFn = _default_http


def relay_ready() -> bool:
    return bool((settings.mail_relay_url or "").strip() and (settings.mail_relay_secret or "").strip())


def _relay(path: str, body: dict, timeout: float = 45.0) -> dict:
    """Call the RINGO mail relay. Raises MailboxError with a user-facing message."""
    url = settings.mail_relay_url.strip().rstrip("/") + path
    try:
        response = _http("POST", url, json=body, timeout=timeout,
                         headers={"Authorization": f"Bearer {settings.mail_relay_secret.strip()}"})
    except httpx.HTTPError as exc:
        raise MailboxError("Couldn't reach the mail relay. Check MAIL_RELAY_URL in Railway.") from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code == 401:
        raise MailboxError("The mail relay rejected RINGO: MAIL_RELAY_SECRET in Railway doesn't match RELAY_SECRET on the relay.")
    if response.status_code == 404 and not data:
        raise MailboxError("MAIL_RELAY_URL doesn't point to the RINGO mail relay.")
    if not data.get("ok"):
        kind = data.get("kind")
        error = str(data.get("error") or f"HTTP {response.status_code}")[:300]
        if kind == "auth":
            raise MailboxError(f"Mailbox login failed: check the email/password. ({error})")
        if kind == "connect":
            if "proxy request failed" in error:
                raise MailboxError("This mail server is on Cloudflare's network, which Cloudflare Workers can't reach "
                                   "(Hostinger is). Use the Vercel mail relay instead (apps/mail-relay-vercel).")
            raise MailboxError(f"Couldn't reach the mail server: {error}")
        if kind == "config":
            raise MailboxError("The mail relay has no RELAY_SECRET set.")
        raise MailboxError(f"Mail relay error: {error}")
    return data


def _relay_conn(kind: str, mailbox_email: str, creds: dict, settings_: dict) -> dict:
    if kind == "smtp":
        port = int(settings_.get("smtp_port") or 587)
        return {"host": settings_.get("smtp_host"), "port": port,
                "security": "ssl" if port == 465 or settings_.get("smtp_security") == "ssl" else "starttls",
                "username": settings_.get("username") or mailbox_email, "password": creds.get("password") or ""}
    return {"host": settings_.get("imap_host"), "port": int(settings_.get("imap_port") or 993),
            "username": settings_.get("username") or mailbox_email, "password": creds.get("password") or ""}


def set_http(fn: HttpFn | None) -> None:
    global _http
    _http = fn or _default_http


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
        return data if isinstance(data, dict) else {"value": data}
    except Exception:
        return {}


def _api_error(provider: str, response: httpx.Response) -> MailboxError:
    data = _json(response)
    err = data.get("error")
    message = ""
    if isinstance(err, dict):
        message = str(err.get("message") or err.get("code") or "")
    elif err:
        message = str(data.get("error_description") or err)
    if response.status_code in (401, 403) and "insufficient" not in message.lower():
        return MailboxError(f"{provider} connection expired or was revoked. Click Reconnect. ({message[:120]})")
    if response.status_code == 429:
        return MailboxError(f"{provider} is rate-limiting this inbox. It will retry later.")
    return MailboxError(f"{provider} error {response.status_code}: {message[:200] or response.text[:200]}")


# ------------------------------------------------------------------ OAuth

def oauth_url(provider: str, state: str, login_hint: str | None = None) -> str:
    if provider == "gmail":
        if not settings.google_oauth_client_id:
            raise MailboxError("Gmail isn't set up yet: add GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET.")
        params = {"client_id": settings.google_oauth_client_id, "redirect_uri": redirect_uri("gmail"),
                  "response_type": "code", "scope": GOOGLE_SCOPES, "access_type": "offline",
                  "prompt": "consent", "include_granted_scopes": "true", "state": state}
        if login_hint:
            params["login_hint"] = login_hint
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)
    if provider == "outlook":
        if not settings.microsoft_oauth_client_id:
            raise MailboxError("Outlook isn't set up yet: add MICROSOFT_OAUTH_CLIENT_ID and MICROSOFT_OAUTH_CLIENT_SECRET.")
        params = {"client_id": settings.microsoft_oauth_client_id, "redirect_uri": redirect_uri("outlook"),
                  "response_type": "code", "scope": MS_SCOPES, "response_mode": "query",
                  "prompt": "select_account", "state": state}
        if login_hint:
            params["login_hint"] = login_hint
        return "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?" + urlencode(params)
    raise MailboxError("Unknown mailbox type.")


def _token_request(provider: str, data: dict) -> dict:
    if provider == "gmail":
        url = "https://oauth2.googleapis.com/token"
        data = {**data, "client_id": settings.google_oauth_client_id,
                "client_secret": settings.google_oauth_client_secret}
    else:
        url = "https://login.microsoftonline.com/common/oauth2/v2.0/token"
        data = {**data, "client_id": settings.microsoft_oauth_client_id,
                "client_secret": settings.microsoft_oauth_client_secret, "scope": MS_SCOPES}
    response = _http("POST", url, data=data)
    payload = _json(response)
    if response.status_code != 200 or "access_token" not in payload:
        reason = payload.get("error_description") or payload.get("error") or response.text[:200]
        if "invalid_grant" in str(payload.get("error")):
            raise MailboxError("This inbox's sign-in expired (Google test-mode apps expire every 7 days). Click Reconnect.")
        raise MailboxError(f"Sign-in failed: {reason}")
    return payload


def exchange_code(provider: str, code: str) -> tuple[str, str | None, dict]:
    """Returns (email, display_name, credentials)."""
    tokens = _token_request(provider, {"grant_type": "authorization_code", "code": code,
                                       "redirect_uri": redirect_uri(provider)})
    creds = {"access_token": tokens["access_token"], "refresh_token": tokens.get("refresh_token"),
             "expires_at": time.time() + int(tokens.get("expires_in", 3600)) - 60}
    if not creds["refresh_token"]:
        raise MailboxError("Google didn't return a long-term token. Remove RINGO's access at "
                           "myaccount.google.com/permissions and connect again.")
    headers = {"Authorization": f"Bearer {creds['access_token']}"}
    if provider == "gmail":
        response = _http("GET", f"{GMAIL}/profile", headers=headers)
        if response.status_code != 200:
            raise _api_error("Gmail", response)
        email = _json(response).get("emailAddress")
        name = None
        info = _http("GET", "https://openidconnect.googleapis.com/v1/userinfo", headers=headers)
        if info.status_code == 200:
            name = _json(info).get("name")
    else:
        response = _http("GET", GRAPH, headers=headers)
        if response.status_code != 200:
            raise _api_error("Outlook", response)
        data = _json(response)
        email = data.get("mail") or data.get("userPrincipalName")
        name = data.get("displayName")
    if not email:
        raise MailboxError("Couldn't read the inbox's email address.")
    return str(email).lower(), name, creds


def _access_token(provider: str, creds: dict) -> tuple[str, bool]:
    """Return a valid access token, refreshing when needed. bool = creds changed."""
    if creds.get("access_token") and float(creds.get("expires_at") or 0) > time.time():
        return creds["access_token"], False
    if not creds.get("refresh_token"):
        raise MailboxError("Inbox connection expired. Click Reconnect.")
    tokens = _token_request(provider, {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"]})
    creds["access_token"] = tokens["access_token"]
    creds["expires_at"] = time.time() + int(tokens.get("expires_in", 3600)) - 60
    if tokens.get("refresh_token"):
        creds["refresh_token"] = tokens["refresh_token"]
    return creds["access_token"], True


# ------------------------------------------------------------------ messages

@dataclass
class Outgoing:
    from_email: str
    from_name: str | None
    to_email: str
    to_name: str | None
    subject: str
    body: str
    unsubscribe_url: str | None = None
    in_reply_to: str | None = None  # RFC Message-ID of the first email (follow-ups)
    thread_id: str | None = None  # provider thread / conversation id (follow-ups)
    reply_to_provider_id: str | None = None  # Outlook: message to reply to


@dataclass
class SentResult:
    provider_message_id: str | None
    thread_id: str | None
    rfc_message_id: str | None


@dataclass
class ThreadEvent:
    kind: str  # reply | bounce | auto_reply
    sender: str
    snippet: str
    extra: dict = field(default_factory=dict)


def build_mime(msg: Outgoing) -> tuple[EmailMessage, str]:
    mime = EmailMessage()
    domain = msg.from_email.split("@", 1)[-1]
    message_id = make_msgid(domain=domain)
    mime["From"] = formataddr((msg.from_name or "", msg.from_email)) if msg.from_name else msg.from_email
    mime["To"] = formataddr((msg.to_name or "", msg.to_email)) if msg.to_name else msg.to_email
    mime["Subject"] = msg.subject
    mime["Message-ID"] = message_id
    if msg.in_reply_to:
        mime["In-Reply-To"] = msg.in_reply_to
        mime["References"] = msg.in_reply_to
    unsub = [f"<mailto:{msg.from_email}?subject=unsubscribe>"]
    if msg.unsubscribe_url:
        unsub.insert(0, f"<{msg.unsubscribe_url}>")
        mime["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    mime["List-Unsubscribe"] = ", ".join(unsub)
    mime.set_content(msg.body)
    return mime, message_id


def _classify(sender: str, subject: str, snippet: str) -> str:
    if BOUNCE_FROM.search(sender) or BOUNCE_SUBJECT.search(subject):
        return "bounce"
    if AUTO_REPLY.search(subject):
        return "auto_reply"
    return "reply"


def send(provider: str, mailbox_email: str, creds: dict, settings_: dict, msg: Outgoing) -> tuple[SentResult, bool]:
    """Send one email. Returns (result, creds_changed)."""
    if provider == "gmail":
        token, changed = _access_token("gmail", creds)
        mime, message_id = build_mime(msg)
        payload: dict[str, Any] = {"raw": base64.urlsafe_b64encode(mime.as_bytes()).decode()}
        if msg.thread_id:
            payload["threadId"] = msg.thread_id
        response = _http("POST", f"{GMAIL}/messages/send", headers={"Authorization": f"Bearer {token}"}, json=payload)
        if response.status_code not in (200, 201):
            raise _api_error("Gmail", response)
        data = _json(response)
        return SentResult(data.get("id"), data.get("threadId"), message_id), changed
    if provider == "outlook":
        token, changed = _access_token("outlook", creds)
        headers = {"Authorization": f"Bearer {token}", **MS_IMMUTABLE}
        body = {"contentType": "Text", "content": msg.body}
        if msg.reply_to_provider_id:
            response = _http("POST", f"{GRAPH}/messages/{msg.reply_to_provider_id}/createReply", headers=headers, json={})
            if response.status_code not in (200, 201):
                raise _api_error("Outlook", response)
            draft = _json(response)
            patch = _http("PATCH", f"{GRAPH}/messages/{draft['id']}", headers=headers,
                          json={"body": body, "subject": msg.subject})
            if patch.status_code not in (200, 201):
                raise _api_error("Outlook", patch)
        else:
            payload = {"subject": msg.subject, "body": body,
                       "toRecipients": [{"emailAddress": {"address": msg.to_email, "name": msg.to_name or msg.to_email}}]}
            response = _http("POST", f"{GRAPH}/messages", headers=headers, json=payload)
            if response.status_code not in (200, 201):
                raise _api_error("Outlook", response)
            draft = _json(response)
        sent = _http("POST", f"{GRAPH}/messages/{draft['id']}/send", headers=headers)
        if sent.status_code not in (200, 202, 204):
            raise _api_error("Outlook", sent)
        return SentResult(draft.get("id"), draft.get("conversationId"), draft.get("internetMessageId")), changed
    if provider == "smtp":
        mime, message_id = build_mime(msg)
        host = settings_.get("smtp_host")
        port = int(settings_.get("smtp_port") or 587)
        user = settings_.get("username") or mailbox_email
        password = creds.get("password")
        if not host or not password:
            raise MailboxError("SMTP host and password are required.")
        if relay_ready():
            raw = base64.b64encode(mime.as_bytes(policy=email_policy.SMTP)).decode()
            _relay("/smtp/send", {**_relay_conn("smtp", mailbox_email, creds, settings_),
                                  "from": msg.from_email, "to": [msg.to_email], "raw": raw}, timeout=60.0)
            return SentResult(message_id, message_id, message_id), False
        try:
            if port == 465 or settings_.get("smtp_security") == "ssl":
                server = smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(host, port, timeout=20)
                server.starttls(context=ssl.create_default_context())
            with server:
                server.login(user, password)
                server.send_message(mime)
        except (TimeoutError, OSError) as exc:
            if isinstance(exc, smtplib.SMTPAuthenticationError):
                raise MailboxError("SMTP login failed: check the username/app password.") from exc
            if isinstance(exc, smtplib.SMTPException):
                raise MailboxError(f"SMTP error: {exc}") from exc
            raise MailboxError("Couldn't reach the SMTP server. Railway's Hobby plan blocks SMTP ports; set up the "
                               "free RINGO mail relay (MAIL_RELAY_URL) or use Gmail/Outlook.") from exc
        return SentResult(message_id, message_id, message_id), False
    raise MailboxError("Unknown mailbox type.")


def check_thread(provider: str, mailbox_email: str, creds: dict, settings_: dict, *,
                 thread_id: str | None, rfc_message_id: str | None) -> tuple[list[ThreadEvent], bool]:
    """Find replies / bounces in the conversation started by our email."""
    me = mailbox_email.lower()
    events: list[ThreadEvent] = []
    if provider == "gmail":
        if not thread_id:
            return [], False
        token, changed = _access_token("gmail", creds)
        response = _http("GET", f"{GMAIL}/threads/{thread_id}", headers={"Authorization": f"Bearer {token}"},
                         params={"format": "metadata", "metadataHeaders": ["From", "Subject"]})
        if response.status_code == 404:
            return [], changed
        if response.status_code != 200:
            raise _api_error("Gmail", response)
        for item in _json(response).get("messages", []):
            headers = {h["name"].lower(): h["value"] for h in item.get("payload", {}).get("headers", [])}
            sender = headers.get("from", "")
            if parseaddr(sender)[1].lower() == me or "SENT" in (item.get("labelIds") or []):
                continue
            subject = headers.get("subject", "")
            snippet = item.get("snippet", "")
            events.append(ThreadEvent(_classify(sender, subject, snippet), sender, snippet[:400]))
        return events, changed
    if provider == "outlook":
        if not thread_id:
            return [], False
        token, changed = _access_token("outlook", creds)
        safe = thread_id.replace("'", "''")
        response = _http("GET", f"{GRAPH}/messages", headers={"Authorization": f"Bearer {token}", **MS_IMMUTABLE},
                         params={"$filter": f"conversationId eq '{safe}'", "$top": "25",
                                 "$select": "from,subject,bodyPreview,receivedDateTime"})
        if response.status_code != 200:
            raise _api_error("Outlook", response)
        for item in _json(response).get("value", []):
            sender = ((item.get("from") or {}).get("emailAddress") or {})
            address = str(sender.get("address") or "").lower()
            if address == me:
                continue
            label = f"{sender.get('name') or ''} <{address}>"
            events.append(ThreadEvent(_classify(label, item.get("subject", ""), item.get("bodyPreview", "")), label,
                                      str(item.get("bodyPreview") or "")[:400]))
        return events, changed
    if provider == "smtp":
        host = settings_.get("imap_host")
        if not host or not rfc_message_id:
            return [], False
        if relay_ready():
            data = _relay("/imap/thread", {**_relay_conn("imap", mailbox_email, creds, settings_),
                                           "message_id": rfc_message_id})
            for item in data.get("messages") or []:
                raw = str(item.get("headers") or "")
                sender = re.search(r"^From:\s*(.*)$", raw, re.M | re.I)
                subject = re.search(r"^Subject:\s*(.*)$", raw, re.M | re.I)
                sender_text = sender.group(1).strip() if sender else ""
                subject_text = subject.group(1).strip() if subject else ""
                if parseaddr(sender_text)[1].lower() == me:
                    continue
                kind = "bounce" if item.get("bounce") else _classify(sender_text, subject_text, "")
                events.append(ThreadEvent(kind, sender_text, subject_text[:400]))
            return events, False
        try:
            with imaplib.IMAP4_SSL(host, int(settings_.get("imap_port") or 993), timeout=20) as imap:
                imap.login(settings_.get("username") or mailbox_email, creds.get("password") or "")
                imap.select("INBOX", readonly=True)
                mid = rfc_message_id.replace('"', "")
                status, data = imap.search(None, f'(OR HEADER In-Reply-To "{mid}" HEADER References "{mid}")')
                ids = (data[0] or b"").split() if status == "OK" else []
                status, bounced = imap.search(None, f'(FROM "mailer-daemon" BODY "{mid}")')
                bounce_ids = set((bounced[0] or b"").split()) if status == "OK" else set()
                for num in list(dict.fromkeys([*ids, *bounce_ids]))[:10]:
                    status, parts = imap.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
                    raw = parts[0][1].decode(errors="replace") if status == "OK" and parts and parts[0] else ""
                    sender = re.search(r"^From:\s*(.*)$", raw, re.M | re.I)
                    subject = re.search(r"^Subject:\s*(.*)$", raw, re.M | re.I)
                    sender_text = sender.group(1).strip() if sender else ""
                    if parseaddr(sender_text)[1].lower() == me:
                        continue
                    kind = "bounce" if num in bounce_ids else _classify(sender_text, subject.group(1) if subject else "", "")
                    events.append(ThreadEvent(kind, sender_text, (subject.group(1).strip() if subject else "")[:400]))
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailboxError(f"IMAP check failed: {exc}") from exc
        return events, False
    return [], False


def test_connection(provider: str, mailbox_email: str, creds: dict, settings_: dict) -> tuple[str, bool]:
    if provider == "gmail":
        token, changed = _access_token("gmail", creds)
        response = _http("GET", f"{GMAIL}/profile", headers={"Authorization": f"Bearer {token}"})
        if response.status_code != 200:
            raise _api_error("Gmail", response)
        return "Gmail connection works.", changed
    if provider == "outlook":
        token, changed = _access_token("outlook", creds)
        response = _http("GET", GRAPH, headers={"Authorization": f"Bearer {token}"})
        if response.status_code != 200:
            raise _api_error("Outlook", response)
        return "Outlook connection works.", changed
    if provider == "smtp" and relay_ready():
        _relay("/smtp/test", _relay_conn("smtp", mailbox_email, creds, settings_))
        if settings_.get("imap_host"):
            _relay("/imap/test", _relay_conn("imap", mailbox_email, creds, settings_))
            return "Sending and reply checking both work (via the RINGO mail relay).", False
        return "Sending works (via the RINGO mail relay). Add an IMAP host to detect replies.", False
    if provider == "smtp":
        host = settings_.get("smtp_host")
        port = int(settings_.get("smtp_port") or 587)
        try:
            if port == 465 or settings_.get("smtp_security") == "ssl":
                server = smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(host, port, timeout=15)
                server.starttls(context=ssl.create_default_context())
            with server:
                server.login(settings_.get("username") or mailbox_email, creds.get("password") or "")
        except smtplib.SMTPAuthenticationError as exc:
            raise MailboxError("SMTP login failed: check the username/app password.") from exc
        except (TimeoutError, OSError) as exc:
            raise MailboxError("Couldn't reach the SMTP server. Railway's Hobby plan blocks SMTP ports; set up the "
                               "free RINGO mail relay (MAIL_RELAY_URL) or use Gmail/Outlook.") from exc
        return "SMTP login works.", False
    raise MailboxError("Unknown mailbox type.")
