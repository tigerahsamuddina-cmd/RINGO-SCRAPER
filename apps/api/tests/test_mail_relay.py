"""SMTP/IMAP mailboxes (Hostinger etc.) through the HTTPS mail relay Worker."""
from __future__ import annotations

import base64

import httpx
import pytest

from app.core.config import settings
from app.services import mail_providers as mp

SETTINGS = {"smtp_host": "smtp.hostinger.com", "smtp_port": 465, "smtp_security": "ssl",
            "imap_host": "imap.hostinger.com", "imap_port": 993, "username": "ali@client.com"}
CREDS = {"password": "s3cret"}


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.setattr(settings, "mail_relay_url", "https://ringo-mail-relay.example.workers.dev/")
    monkeypatch.setattr(settings, "mail_relay_secret", "relay-secret-abc")
    calls: list[dict] = []
    replies: dict[str, tuple[int, dict]] = {}

    def fake(method, url, **kwargs):
        path = url.split("workers.dev", 1)[1]
        calls.append({"method": method, "path": path, "json": kwargs.get("json"), "headers": kwargs.get("headers")})
        status, body = replies.get(path, (200, {"ok": True}))
        return httpx.Response(status, json=body, request=httpx.Request(method, url))

    mp.set_http(fake)
    yield calls, replies
    mp.set_http(None)


def _msg(**extra):
    return mp.Outgoing(from_email="ali@client.com", from_name="Ali", to_email="carla@sunline.com", to_name="Carla",
                       subject="Quick question", body="Hi Carla,\n.dot line\ncafé", **extra)


def test_relay_ready_needs_both_values(monkeypatch):
    monkeypatch.setattr(settings, "mail_relay_url", "https://x.workers.dev")
    monkeypatch.setattr(settings, "mail_relay_secret", "")
    assert not mp.relay_ready()
    monkeypatch.setattr(settings, "mail_relay_secret", "s")
    assert mp.relay_ready()
    assert mp.provider_status()["relay"] is True


def test_send_goes_through_relay(relay):
    calls, _ = relay
    result, changed = mp.send("smtp", "ali@client.com", CREDS, SETTINGS, _msg(in_reply_to="<first@client.com>"))
    assert not changed
    call = calls[0]
    assert call["path"] == "/smtp/send"
    assert call["headers"]["Authorization"] == "Bearer relay-secret-abc"
    body = call["json"]
    assert body["host"] == "smtp.hostinger.com" and body["port"] == 465 and body["security"] == "ssl"
    assert body["username"] == "ali@client.com" and body["password"] == "s3cret"
    assert body["from"] == "ali@client.com" and body["to"] == ["carla@sunline.com"]
    raw = base64.b64decode(body["raw"])
    assert b"\r\n" in raw and b"In-Reply-To: <first@client.com>" in raw and b"List-Unsubscribe" in raw
    assert result.rfc_message_id and result.rfc_message_id.encode() in raw


def test_starttls_port_maps_to_starttls(relay):
    calls, _ = relay
    mp.send("smtp", "ali@client.com", CREDS, {**SETTINGS, "smtp_port": 587, "smtp_security": "starttls"}, _msg())
    assert calls[0]["json"]["security"] == "starttls" and calls[0]["json"]["port"] == 587


def test_auth_error_is_friendly(relay):
    _, replies = relay
    replies["/smtp/send"] = (502, {"ok": False, "kind": "auth", "error": "AUTH failed: 535 5.7.8 Authentication failed."})
    with pytest.raises(mp.MailboxError, match="Mailbox login failed"):
        mp.send("smtp", "ali@client.com", CREDS, SETTINGS, _msg())


def test_wrong_secret_and_wrong_url(relay):
    _, replies = relay
    replies["/smtp/test"] = (401, {"ok": False, "kind": "unauthorized", "error": "Wrong relay secret"})
    with pytest.raises(mp.MailboxError, match="MAIL_RELAY_SECRET"):
        mp.test_connection("smtp", "ali@client.com", CREDS, SETTINGS)


def test_unreachable_relay(monkeypatch):
    monkeypatch.setattr(settings, "mail_relay_url", "https://down.workers.dev")
    monkeypatch.setattr(settings, "mail_relay_secret", "s")

    def boom(method, url, **kwargs):
        raise httpx.ConnectError("nope")

    mp.set_http(boom)
    try:
        with pytest.raises(mp.MailboxError, match="Couldn't reach the mail relay"):
            mp.send("smtp", "ali@client.com", CREDS, SETTINGS, _msg())
    finally:
        mp.set_http(None)


def test_test_connection_checks_smtp_and_imap(relay):
    calls, _ = relay
    message, _ = mp.test_connection("smtp", "ali@client.com", CREDS, SETTINGS)
    assert [c["path"] for c in calls] == ["/smtp/test", "/imap/test"]
    assert "reply checking" in message
    calls.clear()
    message, _ = mp.test_connection("smtp", "ali@client.com", CREDS, {**SETTINGS, "imap_host": None})
    assert [c["path"] for c in calls] == ["/smtp/test"] and "IMAP" in message


def test_check_thread_reads_replies_and_bounces(relay):
    calls, replies = relay
    replies["/imap/thread"] = (200, {"ok": True, "messages": [
        {"uid": "7", "headers": "From: Carla Ruiz <carla@sunline.com>\r\nSubject: Re: Quick question\r\n\r\n", "bounce": False},
        {"uid": "8", "headers": "From: Ali <ali@client.com>\r\nSubject: Re: Quick question\r\n\r\n", "bounce": False},
        {"uid": "9", "headers": "From: Mail Delivery System <MAILER-DAEMON@mx.example>\r\nSubject: Undelivered\r\n\r\n", "bounce": True},
        {"uid": "10", "headers": "From: Bob <bob@sunline.com>\r\nSubject: Automatic reply: out of office\r\n\r\n", "bounce": False},
    ]})
    events, _ = mp.check_thread("smtp", "ali@client.com", CREDS, SETTINGS, thread_id=None, rfc_message_id="<abc@client.com>")
    assert calls[0]["json"]["message_id"] == "<abc@client.com>" and calls[0]["json"]["host"] == "imap.hostinger.com"
    assert [e.kind for e in events] == ["reply", "bounce", "auto_reply"]
    assert events[0].sender.startswith("Carla Ruiz")


def test_without_relay_smtp_still_direct(monkeypatch):
    monkeypatch.setattr(settings, "mail_relay_url", "")
    monkeypatch.setattr(settings, "mail_relay_secret", "")

    def no_http(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("relay must not be used")

    mp.set_http(no_http)
    try:
        events, _ = mp.check_thread("smtp", "a@b.com", CREDS, {"imap_host": None}, thread_id=None, rfc_message_id="<x@y>")
        assert events == []
    finally:
        mp.set_http(None)


def test_cloudflare_blocked_host_gets_clear_hint(relay):
    _, replies = relay
    replies["/smtp/test"] = (502, {"ok": False, "kind": "connect", "error":
                                   "Couldn't connect to smtp.hostinger.com:465 (proxy request failed, cannot connect to the specified address)"})
    with pytest.raises(mp.MailboxError, match="Vercel mail relay"):
        mp.test_connection("smtp", "ali@client.com", CREDS, SETTINGS)
