"""RINGO mail relay for Vercel (free Hobby plan).

Railway Hobby blocks mail ports, and Cloudflare Workers can't reach mail servers that sit on
Cloudflare's network (Hostinger does), so this relay runs as a Vercel Python function:

    RINGO (Railway) --HTTPS--> this function --SMTP 465/587--> mail server (send)
                                             --IMAP 993-----> mail server (reply / bounce check)

Same HTTP contract as apps/mail-relay/worker.js. Every POST needs
``Authorization: Bearer <RELAY_SECRET>``. Mailbox passwords are never stored here: RINGO keeps
them encrypted and sends them per request over HTTPS.
"""
from __future__ import annotations

import base64
import hmac
import imaplib
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs

VERSION = "2.0-vercel"
SMTP_PORTS = {465, 587, 2525}
IMAP_PORTS = {993}
TIMEOUT = 20
ADDRESS = re.compile(r"^[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+$")
HOST = re.compile(r"^[a-z0-9.-]{3,253}$", re.I)


class RelayError(Exception):
    def __init__(self, message: str, kind: str = "error", status: int = 502):
        super().__init__(message)
        self.kind = kind  # auth | connect | protocol | error
        self.status = status


def dev() -> bool:
    return os.environ.get("RELAY_DEV") == "1"


def check_host(host: str, port: int, allowed: set[int]) -> None:
    if dev():
        return
    if not HOST.match(host or "") or "." not in host:
        raise RelayError("Invalid mail server host", "error", 400)
    if port not in allowed:
        raise RelayError(f"Port must be one of {sorted(allowed)}", "error", 400)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise RelayError(f"Couldn't find mail server {host} ({exc})", "connect") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise RelayError("Mail server address not allowed", "error", 400)


def conn_fields(body: dict, default_port: int) -> tuple[str, int, str, str]:
    host = str(body.get("host") or "").strip().lower()
    port = int(body.get("port") or default_port)
    user = str(body.get("username") or "")
    password = str(body.get("password") or "")
    if not user or not password:
        raise RelayError("Username and password are required", "auth", 400)
    return host, port, user, password


# ------------------------------------------------------------------ SMTP

def smtp_open(body: dict) -> smtplib.SMTP:
    host, port, user, password = conn_fields(body, 465)
    check_host(host, port, SMTP_PORTS)
    plain = dev() and body.get("security") == "none"
    use_ssl = not plain and (port == 465 or body.get("security") == "ssl")
    try:
        if use_ssl:
            server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(host, port, timeout=TIMEOUT)
            server.ehlo()
            if not plain:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
    except smtplib.SMTPException as exc:
        raise RelayError(f"SMTP error: {exc}", "protocol") from exc
    except (OSError, TimeoutError) as exc:
        raise RelayError(f"Couldn't connect to {host}:{port} ({exc})", "connect") from exc
    try:
        server.login(user, password)
    except smtplib.SMTPAuthenticationError as exc:
        server.close()
        detail = exc.smtp_error.decode(errors="replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
        raise RelayError(f"AUTH failed: {exc.smtp_code} {detail}", "auth") from exc
    except smtplib.SMTPException as exc:
        server.close()
        raise RelayError(f"SMTP login error: {exc}", "auth") from exc
    except (OSError, TimeoutError) as exc:
        server.close()
        raise RelayError(f"Mail server dropped the connection ({exc})", "connect") from exc
    return server


def smtp_test(body: dict) -> dict:
    server = smtp_open(body)
    try:
        server.quit()
    except Exception:
        pass
    return {"ok": True, "message": "SMTP login works (via relay)."}


def smtp_send(body: dict) -> dict:
    sender = str(body.get("from") or "").strip()
    rcpts = body.get("to") if isinstance(body.get("to"), list) else [body.get("to")]
    rcpts = [str(r or "").strip() for r in rcpts]
    for addr in [sender, *rcpts]:
        if not ADDRESS.match(addr):
            raise RelayError(f"Invalid address: {addr}", "error", 400)
    if not 1 <= len(rcpts) <= 50:
        raise RelayError("1-50 recipients allowed", "error", 400)
    try:
        raw = base64.b64decode(str(body.get("raw") or ""), validate=True)
    except Exception as exc:
        raise RelayError("Message must be base64", "error", 400) from exc
    if not raw or len(raw) > 20_000_000:
        raise RelayError("Missing or oversized message", "error", 400)
    server = smtp_open(body)
    try:
        refused = server.sendmail(sender, rcpts, raw)
        if refused:
            raise RelayError(f"Some recipients were refused: {refused}", "protocol")
        try:
            server.quit()
        except Exception:
            pass
    except smtplib.SMTPRecipientsRefused as exc:
        raise RelayError(f"Recipient refused: {exc.recipients}", "protocol") from exc
    except smtplib.SMTPException as exc:
        raise RelayError(f"Message rejected: {exc}", "protocol") from exc
    except (OSError, TimeoutError) as exc:
        raise RelayError(f"Mail server dropped the connection ({exc})", "connect") from exc
    finally:
        try:
            server.close()
        except Exception:
            pass
    return {"ok": True, "response": "queued"}


# ------------------------------------------------------------------ IMAP

def imap_open(body: dict) -> imaplib.IMAP4:
    host, port, user, password = conn_fields(body, 993)
    check_host(host, port, IMAP_PORTS)
    try:
        if dev() and body.get("security") == "none":
            imap: imaplib.IMAP4 = imaplib.IMAP4(host, port, timeout=TIMEOUT)
        else:
            imap = imaplib.IMAP4_SSL(host, port, timeout=TIMEOUT, ssl_context=ssl.create_default_context())
    except imaplib.IMAP4.error as exc:
        raise RelayError(f"IMAP server error: {exc}", "protocol") from exc
    except (OSError, TimeoutError) as exc:
        raise RelayError(f"Couldn't connect to {host}:{port} ({exc})", "connect") from exc
    try:
        imap.login(user, password)
    except imaplib.IMAP4.error as exc:
        try:
            imap.shutdown()
        except Exception:
            pass
        detail = exc.args[0] if exc.args else exc
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise RelayError(f"LOGIN failed: {detail}", "auth") from exc
    return imap


def imap_close(imap: imaplib.IMAP4) -> None:
    try:
        imap.logout()
    except Exception:
        pass


def imap_test(body: dict) -> dict:
    imap = imap_open(body)
    try:
        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise RelayError("Couldn't open INBOX", "protocol")
    finally:
        imap_close(imap)
    return {"ok": True, "message": "IMAP login works (via relay)."}


def imap_thread(body: dict) -> dict:
    mid = re.sub(r'["\\\r\n]', "", str(body.get("message_id") or "")).strip()
    if not mid:
        raise RelayError("Missing message_id", "error", 400)
    imap = imap_open(body)
    messages = []
    try:
        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise RelayError("Couldn't open INBOX", "protocol")
        status, data = imap.uid("SEARCH", None, f'(OR HEADER In-Reply-To "{mid}" HEADER References "{mid}")')
        replies = (data[0] or b"").split() if status == "OK" and data else []
        status, data = imap.uid("SEARCH", None, f'(FROM "mailer-daemon" BODY "{mid}")')
        bounces = set((data[0] or b"").split()) if status == "OK" and data else set()
        for uid in list(dict.fromkeys([*replies, *bounces]))[:10]:
            status, parts = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            headers = ""
            if status == "OK":
                for part in parts or []:
                    if isinstance(part, tuple) and len(part) > 1:
                        headers = part[1].decode(errors="replace")
                        break
            messages.append({"uid": uid.decode(), "headers": headers[:4000], "bounce": uid in bounces})
    except imaplib.IMAP4.error as exc:
        raise RelayError(f"IMAP error: {exc}", "protocol") from exc
    except (OSError, TimeoutError) as exc:
        raise RelayError(f"Mail server dropped the connection ({exc})", "connect") from exc
    finally:
        imap_close(imap)
    return {"ok": True, "messages": messages}


# ------------------------------------------------------------------ HTTP

ROUTES = {"/smtp/send": smtp_send, "/smtp/test": smtp_test, "/imap/test": imap_test, "/imap/thread": imap_thread}


def route_path(raw_path: str) -> str:
    """Original request path. vercel.json rewrites every path to /api/index?path=/<original>."""
    base, _, query = raw_path.partition("?")
    original = parse_qs(query).get("path", [""])[0]
    path = (original or base).rstrip("/") or "/"
    if path.startswith("/api/index"):
        path = path[len("/api/index"):] or "/"
    return "/" + path.lstrip("/")


class handler(BaseHTTPRequestHandler):  # Vercel looks for a class named `handler`
    def _send(self, status: int, data: dict) -> None:
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # never log request details (they contain passwords)
        return

    def do_GET(self) -> None:
        if route_path(self.path) == "/":
            self._send(200, {"ok": True, "service": "ringo-mail-relay", "version": VERSION,
                             "configured": bool(os.environ.get("RELAY_SECRET"))})
        else:
            self._send(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        fn = ROUTES.get(route_path(self.path))
        if fn is None:
            self._send(404, {"ok": False, "error": "Not found"})
            return
        secret = os.environ.get("RELAY_SECRET", "")
        if not secret:
            self._send(500, {"ok": False, "kind": "config", "error": "RELAY_SECRET is not set on the relay"})
            return
        auth = re.sub(r"^Bearer\s+", "", self.headers.get("authorization", ""), flags=re.I)
        if not hmac.compare_digest(auth.encode(), secret.encode()):
            self._send(401, {"ok": False, "kind": "unauthorized", "error": "Wrong relay secret"})
            return
        try:
            length = min(int(self.headers.get("content-length") or 0), 30_000_000)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._send(400, {"ok": False, "kind": "error", "error": "Body must be a JSON object"})
            return
        try:
            self._send(200, fn(body))
        except RelayError as exc:
            self._send(exc.status, {"ok": False, "kind": exc.kind, "error": str(exc)[:400]})
        except Exception as exc:  # pragma: no cover - unexpected
            self._send(502, {"ok": False, "kind": "error", "error": f"Relay error: {type(exc).__name__}"})
