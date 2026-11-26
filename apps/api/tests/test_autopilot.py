"""RINGO Autopilot: planning, daily runs, approvals, replies, meetings, calendars and Cal.com (all offline)."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import (
    AutopilotBatch,
    AutopilotDecision,
    AutopilotMeeting,
    AutopilotMission,
    AutopilotReply,
    Campaign,
    Lead,
    Mailbox,
    OutreachMessage,
    OutreachSequence,
    Suppression,
)
from app.services import ai, autopilot as svc, calendars as cal, email_verify, mail_providers as mp

client = TestClient(app)


def _chat(content: dict) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]},
                          request=httpx.Request("POST", "https://ai.test/chat/completions"))


class Brain:
    """Scripted AI: answers by which system prompt is used."""

    def __init__(self):
        self.reply_answers: list[dict] = []
        self.calls: list[str] = []

    def __call__(self, url, headers, payload, timeout):
        system = payload["messages"][0]["content"]
        user = json.loads(payload["messages"][1]["content"])
        if system == svc.PLAN_PROMPT:
            self.calls.append("plan")
            return _chat({"name": "Miami roofers", "meetings": 10, "industry": "Roofing contractors",
                          "location": "Miami, FL", "cities": ["Miami"], "states": ["FL"], "country": "United States",
                          "keywords": ["roofing"], "decision_maker_titles": ["Owner", "President"],
                          "client_name": "BrightPath", "deadline": "2099-12-31", "prospect_timezone": "America/New_York",
                          "offer": None, "angles": [
                              {"name": "Slow website", "pitch": "Mobile speed costs storm-season calls."},
                              {"name": "Hiring signal", "pitch": "More crews need more leads."},
                              {"name": "Storm season", "pitch": "Hurricane season lead rush."}]})
        if system == svc.EXPAND_PROMPT:
            self.calls.append("expand")
            return _chat({"cities": ["Hialeah, FL", "Doral, FL", "Miami", "Kendall, FL"]})
        if system == svc.REPLY_PROMPT:
            self.calls.append("reply")
            return _chat({"replies": [{"key": r["key"], **self.reply_answers[i]} for i, r in enumerate(user["replies"])]})
        self.calls.append("emails")
        emails = [{"key": p["key"], "subject": "quick question", "body": f"Hi {p.get('first_name') or 'there'},\n\n"
                   f"{p.get('company')} in Miami. Worth a chat?"} for p in user["prospects"]]
        return _chat({"emails": emails})


@pytest.fixture
def brain(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-groq")
    monkeypatch.setattr(settings, "ai_models", "groq:openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "ai_min_interval_seconds", 0)
    ai.reset_ai_state()
    scripted = Brain()
    ai.set_transport(scripted)
    yield scripted
    ai.set_transport(None)
    ai.reset_ai_state()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    email_verify._mx_cache.clear()
    monkeypatch.setattr(email_verify, "_has_mx", lambda domain: True)
    monkeypatch.setattr(settings, "ringo_secret_key", "test-secret-key-0123456789")
    monkeypatch.setattr(settings, "public_app_url", "https://app.example.test")
    monkeypatch.setattr(settings, "reoon_api_key", "")
    monkeypatch.setattr(settings, "crm_supabase_url", "", raising=False)
    # No real discovery / searches in tests.
    monkeypatch.setattr(svc, "_discover", lambda db, mission: 0)
    monkeypatch.setattr(svc, "_find_people", lambda db, mission, limit=30: {"companies": 0, "emails_found": 0})
    sent: list[mp.Outgoing] = []

    def fake_send(provider, email, creds, settings_, msg):
        sent.append(msg)
        return mp.SentResult(provider_message_id=f"pm-{len(sent)}", thread_id="t-1",
                             rfc_message_id=f"<m{len(sent)}@x>"), False

    monkeypatch.setattr(mp, "send", fake_send)
    yield sent
    cal.set_http(None)


def _mailboxes(db, n=2):
    boxes = []
    for i in range(n):
        box = Mailbox(provider="smtp", email=f"ali{i}@brightpath.test", display_name="Ali", daily_limit=10,
                      secret=mp.encrypt_secret({"password": "x"}), settings={}, status="active")
        db.add(box)
        boxes.append(box)
    db.commit()
    return boxes


def _leads(db, campaign_id, n=9):
    for i in range(n):
        db.add(Lead(campaign_id=campaign_id, dedupe_key=f"roof-{i}", company_name=f"Roofer {i}",
                    domain=f"roofer{i}.test", city="Miami", region="FL", score=70, status="qualified",
                    decision_makers=[{"name": f"Owner{i} Smith", "title": "Owner", "email": f"owner@roofer{i}.test"}]))
    db.commit()


def _launched(db, brain, target=10):
    _mailboxes(db)
    draft = svc.plan_from_goal(db, "Book 10 meetings with roofing companies in Miami for BrightPath by Dec 31")
    mission = svc.create_mission(db, {**draft, "target_meetings": target})
    svc.launch(db, mission, run_now=False)
    return mission


# ------------------------------------------------------------------ planning

def test_plan_from_goal_builds_plan_and_math(brain):
    with SessionLocal() as db:
        _mailboxes(db, 3)
        draft = svc.plan_from_goal(db, "Book 10 meetings with roofing companies in Miami for BrightPath by Dec 31")
    plan = draft["plan"]
    assert draft["target_meetings"] == 10 and draft["deadline"] == "2099-12-31"
    assert plan["industry"] == "Roofing contractors" and plan["titles"] == ["Owner", "President"]
    assert [a["key"] for a in plan["angles"]] == ["A", "B", "C"]
    assert plan["daily_cap"] == 30 and len(plan["mailbox_ids"]) == 3
    math = draft["math"]
    assert math["contacts"] == 500 and math["found"] > math["qualified"] > math["owners"] >= math["contacts"]
    assert math["realistic"] is True
    assert any("BrightPath" in w for w in draft["warnings"])  # no client profile with that name yet


def test_plan_without_ai_is_a_rough_editable_guess():
    with SessionLocal() as db:
        draft = svc.plan_from_goal(db, "Book 5 meetings with dentists in Austin for Smile Co")
    assert draft["target_meetings"] == 5
    assert draft["plan"]["location"].startswith("Austin")
    assert "dentists" in draft["plan"]["industry"].lower()
    assert any("rough" in w for w in draft["warnings"])
    with pytest.raises(svc.AutopilotError):
        with SessionLocal() as db:
            svc.plan_from_goal(db, "hi")


def test_launch_creates_campaign_and_one_sequence_per_angle(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        assert mission.status == "running" and mission.campaign_id
        campaign = db.get(Campaign, mission.campaign_id)
        assert campaign.targeting["cities"] == ["Miami"] and campaign.targeting["require_website"] is True
        seqs = [db.get(OutreachSequence, a["sequence_id"]) for a in mission.angles]
        assert len(seqs) == 3 and all(s.status == "active" and s.title_keywords == ["Owner", "President"] for s in seqs)
        assert "Slow website" in seqs[0].brief
        assert abs(sum(a["weight"] for a in mission.angles) - 1) < 0.01


# ------------------------------------------------------------------ daily run + approvals

def test_day_run_drafts_split_batch_then_waits_for_approval(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        _leads(db, mission.campaign_id, 9)
        mission_id = mission.id
    report = svc.run_day(mission_id, force=True)
    assert report["batch"]["created"] == 9
    assert sorted(report["batch"]["counts"].values()) == [3, 3, 3]
    with SessionLocal() as db:
        mission = db.get(AutopilotMission, mission_id)
        batch = db.query(AutopilotBatch).one()
        assert batch.number == 1 and len(batch.message_ids) == 9
        # Pipeline was short and discovery found nothing: it asks before expanding the area.
        decision = db.query(AutopilotDecision).filter_by(kind="expand_area").one()
        assert "Hialeah" in decision.title and "Miami" not in decision.payload["cities"]
        assert mission.last_daily_run and mission.busy is None
    # Second run the same day while batch #1 waits: no new batch.
    again = svc.run_day(mission_id, force=True)
    assert "batch" not in again
    with SessionLocal() as db:
        assert db.query(AutopilotBatch).count() == 1


def test_approve_schedules_inside_prospect_send_window(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        _leads(db, mission.campaign_id, 6)
        mission_id = mission.id
    svc.run_day(mission_id, force=True)
    response = client.get(f"/api/autopilot/missions/{mission_id}/approvals")
    assert response.status_code == 200
    data = response.json()
    assert len(data["drafts"]) == 6 and all(d["angle"] in "ABC" for d in data["drafts"])
    assert any("Owner" in chip for chip in data["drafts"][0]["why"])
    ids = [d["id"] for d in data["drafts"]][:5]
    response = client.post(f"/api/autopilot/missions/{mission_id}/approve", json={"ids": ids})
    assert response.status_code == 200, response.text
    assert response.json()["approved"] == 5
    with SessionLocal() as db:
        mission = db.get(AutopilotMission, mission_id)
        zone = svc._zone("America/New_York")
        for message in db.query(OutreachMessage).filter(OutreachMessage.id.in_(ids)):
            local = svc._aware(message.scheduled_at).astimezone(zone)
            assert message.status == "approved"
            assert local.weekday() < 5 and 8 <= local.hour < 11 or local.hour == 11 and local.minute == 0
        assert db.query(AutopilotBatch).one().approved_count == 5
    # Skip the last one -> batch closes.
    rest = [d["id"] for d in data["drafts"]][5:]
    assert client.post(f"/api/autopilot/missions/{mission_id}/reject", json={"ids": rest}).json()["skipped"] == 1
    with SessionLocal() as db:
        assert db.query(AutopilotBatch).one().status == "approved"


def test_angle_shift_is_asked_not_applied(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        _leads(db, mission.campaign_id, 1)
        seq_a, seq_b = mission.angles[0]["sequence_id"], mission.angles[1]["sequence_id"]
        now = datetime.now(timezone.utc)
        for seq, replies in ((seq_a, 6), (seq_b, 1)):
            for i in range(32):
                db.add(OutreachMessage(sequence_id=seq, step=1, to_email=f"p{seq}-{i}@x.test", subject="s", body="b",
                                       status="replied" if i < replies else "sent", sent_at=now))
        db.commit()
        svc._learn(db, mission)
        decision = db.query(AutopilotDecision).filter_by(kind="angle_shift").one()
        assert decision.payload["weights"]["A"] == 0.7
        assert mission.angles[0]["weight"] < 0.5  # unchanged until you say yes
    response = client.post(f"/api/autopilot/decisions/{decision.id}", json={"accept": True})
    assert response.status_code == 200
    with SessionLocal() as db:
        mission = db.get(AutopilotMission, mission.id)
        assert mission.angles[0]["weight"] == 0.7


# ------------------------------------------------------------------ replies + meetings

def _sent_message(db, mission, email="carla@sunline.test", name="Carla Mendez"):
    box = db.query(Mailbox).first()
    message = OutreachMessage(sequence_id=mission.angles[0]["sequence_id"], step=1, to_email=email, to_name=name,
                              company="Sunline Roofing", subject="quick question", body="Hi Carla", status="replied",
                              mailbox_id=box.id, rfc_message_id="<first@x>", thread_id="t-1",
                              sent_at=datetime.now(timezone.utc), replied_at=datetime.now(timezone.utc),
                              reply_snippet=f"{name} <{email}>: Sure, Thursday at 11 works for me.")
    lead = Lead(campaign_id=mission.campaign_id, dedupe_key=email, company_name="Sunline Roofing", domain="sunline.test",
                score=60, status="qualified", outreach_stage="replied")
    db.add(lead)
    db.flush()
    message.lead_id = lead.id
    db.add(message)
    db.commit()
    return message


def test_replies_are_sorted_with_free_times_and_meeting_is_booked(brain, offline, monkeypatch):
    calls: list[tuple[str, str, dict]] = []

    def http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith("/events") and method == "GET":
            return httpx.Response(200, json={"items": []})
        if url.endswith("/events") and method == "POST":
            return httpx.Response(200, json={"id": "evt1", "hangoutLink": "https://meet.google.com/abc-defg-hij"})
        if "oauth2.googleapis.com" in url:
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        return httpx.Response(404, json={})

    cal.set_http(http)
    with SessionLocal() as db:
        cal.save_connection(db, "google", "ali@brightpath.test",
                            {"access_token": "a", "refresh_token": "r", "expires_at": 0}, {})
        mission = _launched(db, brain, target=1)
        assert mission.plan["meetings"]["calendar"] == "google" and mission.plan["meetings"]["video"] == "meet"
        message = _sent_message(db, mission)
        other = _sent_message(db, mission, email="stop@roof.test", name="Bob")
        other.reply_snippet = "Bob: please remove me from your list"
        db.commit()
        brain.reply_answers = [
            {"category": "meeting_time", "summary": "Agrees to Thursday 11", "agreed_time": "2099-01-08T11:00:00-05:00",
             "subject": "Re: quick question", "body": "Great, Thursday at 11 it is. Sending the invite now."},
            {"category": "unsubscribe", "summary": "Asks to stop", "agreed_time": None, "subject": "", "body": ""},
        ]
        assert svc.process_replies(db) == 2
        reply = db.query(AutopilotReply).filter_by(message_id=message.id).one()
        assert reply.category == "meeting_time" and reply.status == "pending" and reply.proposed_time
        assert db.query(AutopilotReply).filter_by(message_id=other.id).one().status == "info"
        assert db.query(Suppression).filter_by(value="stop@roof.test").count() == 1
        decision = db.query(AutopilotDecision).filter_by(kind="confirm_meeting").one()
        mission_id, reply_id, decision_id = mission.id, reply.id, decision.id
    # Yes -> Google Calendar event with Meet link + invite, meeting counted, goal of 1 reached.
    response = client.post(f"/api/autopilot/decisions/{decision_id}", json={"accept": True})
    assert response.status_code == 200, response.text
    assert response.json()["meeting"]["join_url"].startswith("https://meet.google.com/")
    created = [c for c in calls if c[0] == "POST" and c[1].endswith("/events")][0]
    assert created[2]["params"]["sendUpdates"] == "all" and created[2]["json"]["conferenceData"]
    assert created[2]["json"]["attendees"][0]["email"] == "carla@sunline.test"
    with SessionLocal() as db:
        meeting = db.query(AutopilotMeeting).one()
        assert meeting.calendar_provider == "google" and meeting.video_provider == "meet"
        assert db.get(Lead, meeting.lead_id).outreach_stage == "meeting"
        assert db.get(AutopilotMission, mission_id).status == "done"
    # Approving the drafted confirmation sends it in the same thread.
    response = client.post(f"/api/autopilot/replies/{reply_id}/send", json={})
    assert response.status_code == 200, response.text
    out = offline[-1]
    assert out.in_reply_to == "<first@x>" and out.thread_id == "t-1" and out.subject == "Re: quick question"
    assert "Thursday at 11" in out.body


def test_interested_reply_gets_three_real_free_slots(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        mission.plan = {**mission.plan, "meetings": {**mission.plan["meetings"], "booking_url": "https://cal.com/bp/15"}}
        db.commit()
        _sent_message(db, mission)
        brain.reply_answers = [{"category": "interested", "summary": "Wants pricing", "agreed_time": None,
                                "subject": "Re: quick question", "body": "Happy to. Would Tue 10 AM work?"}]
        svc.process_replies(db)
        reply = db.query(AutopilotReply).one()
        assert reply.category == "interested" and len(reply.slots) == 3
        days = {datetime.fromisoformat(s).date() for s in reply.slots}
        assert len(days) == 3 and all(d.weekday() < 5 for d in days)


# ------------------------------------------------------------------ calendars

def test_free_slots_skip_busy_times_and_weekends():
    now = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)  # Friday
    zone = svc._zone("America/New_York")
    monday_10 = datetime(2026, 12, 7, 10, 0, tzinfo=zone)
    busy = [(monday_10, monday_10 + timedelta(hours=1))]
    with SessionLocal() as db:
        slots, _ = cal.free_slots(db, tz="America/New_York", now=now, busy=busy)
    assert [s.weekday() for s in slots] == [0, 1, 2]
    assert slots[0].hour == 14  # 10:00 Monday is busy -> next preferred hour
    assert "Mon Dec 7, 2:00 PM" in cal.format_slot(slots[0], "America/New_York")


def test_zoom_link_goes_into_zoho_event(monkeypatch):
    calls = []

    def http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if "zoom.us/v2/users/me/meetings" in url:
            return httpx.Response(201, json={"id": 123, "join_url": "https://zoom.us/j/123"})
        if "/api/v1/calendars/cal-uid/events" in url:
            return httpx.Response(200, json={"events": [{"uid": "zoho-evt"}]})
        return httpx.Response(404, json={})

    cal.set_http(http)
    with SessionLocal() as db:
        cal.save_connection(db, "zoom", "ali@x.test", {"access_token": "z", "refresh_token": "r", "expires_at": 9e12}, {})
        cal.save_connection(db, "zoho", "ali@x.test", {"access_token": "h", "refresh_token": "r", "expires_at": 9e12},
                            {"calendar_uid": "cal-uid", "calendar_host": "https://calendar.zoho.in"})
        start = datetime(2099, 1, 8, 16, 0, tzinfo=timezone.utc)
        out = cal.book(db, start=start, duration=30, title="Intro", description="Hi",
                       attendee={"email": "p@x.test", "name": "P"}, calendar="zoho", video="zoom")
    assert out["join_url"] == "https://zoom.us/j/123" and out["calendar_provider"] == "zoho" and out["invite_sent"]
    zoho = [c for c in calls if "calendar.zoho.in" in c[1]][0]
    data = json.loads(zoho[2]["params"]["eventdata"])
    assert data["dateandtime"]["start"] == "20990108T160000Z" and data["url"] == "https://zoom.us/j/123"
    assert zoho[2]["headers"]["Authorization"] == "Zoho-oauthtoken h"


def test_calendar_oauth_urls_and_zoho_region(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_client_id", "gid")
    monkeypatch.setattr(settings, "google_oauth_client_secret", "gsecret")
    url = cal.oauth_url("google", "st")
    assert "calendar.events" in url and "redirect_uri=https%3A%2F%2Fapp.example.test%2Fapi%2Fautopilot%2Fcalendar%2Fgoogle%2Fcallback" in url
    with pytest.raises(cal.CalendarError):
        cal.oauth_url("zoom", "st")  # not configured
    assert cal._zoho_calendar_host("https://accounts.zoho.eu") == "https://calendar.zoho.eu"
    status = client.get("/api/autopilot/calendar/status").json()
    assert [p["provider"] for p in status["providers"]] == ["google", "zoom", "zoho"]
    assert status["providers"][0]["configured"] is True and status["providers"][1]["configured"] is False


# ------------------------------------------------------------------ Cal.com

def test_calcom_webhook_needs_valid_signature_and_books(brain, monkeypatch):
    monkeypatch.setattr(settings, "calcom_webhook_secret", "whsec")
    with SessionLocal() as db:
        mission = _launched(db, brain)
        message = _sent_message(db, mission)
        message.status = "sent"
        db.commit()
        mission_id = mission.id
    body = json.dumps({"triggerEvent": "BOOKING_CREATED", "payload": {
        "uid": "bk_1", "startTime": "2099-01-09T15:00:00Z", "endTime": "2099-01-09T15:30:00Z",
        "attendees": [{"email": "Carla@Sunline.test", "name": "Carla"}],
        "metadata": {"videoCallUrl": "https://app.cal.com/video/x"}}}).encode()
    bad = client.post("/api/autopilot/calcom/webhook", content=body, headers={"x-cal-signature-256": "nope"})
    assert bad.status_code == 401
    sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
    ok = client.post("/api/autopilot/calcom/webhook", content=body, headers={"x-cal-signature-256": sig})
    assert ok.status_code == 200 and ok.json()["mission_id"] == mission_id
    again = client.post("/api/autopilot/calcom/webhook", content=body, headers={"x-cal-signature-256": sig})
    assert again.json()["duplicate"] is True
    cancel = json.dumps({"triggerEvent": "BOOKING_CANCELLED", "payload": {"uid": "bk_1"}}).encode()
    client.post("/api/autopilot/calcom/webhook", content=cancel,
                headers={"x-cal-signature-256": hmac.new(b"whsec", cancel, hashlib.sha256).hexdigest()})
    with SessionLocal() as db:
        meeting = db.query(AutopilotMeeting).one()
        assert meeting.source == "calcom" and meeting.status == "cancelled"
        assert meeting.join_url == "https://app.cal.com/video/x"


def test_mission_api_flow(brain):
    with SessionLocal() as db:
        _mailboxes(db)
    draft = client.post("/api/autopilot/plan", json={"goal": "Book 10 meetings with roofers in Miami by Dec 31"}).json()
    created = client.post("/api/autopilot/missions", json={**draft, "launch": False})
    assert created.status_code == 201, created.text
    mission = created.json()
    assert mission["status"] == "draft" and mission["stats"]["funnel"]["found"] == 0
    edited = client.put(f"/api/autopilot/missions/{mission['id']}", json={"target_meetings": 12})
    assert edited.json()["target_meetings"] == 12
    assert client.post(f"/api/autopilot/missions/{mission['id']}/pause").status_code == 422
    listed = client.get("/api/autopilot/missions").json()
    assert listed[0]["id"] == mission["id"] and "needs" in listed[0]
    assert client.delete(f"/api/autopilot/missions/{mission['id']}").status_code == 204


def test_pause_and_resume_angle(brain):
    with SessionLocal() as db:
        mission = _launched(db, brain)
        mission_id, seq_b = mission.id, mission.angles[1]["sequence_id"]
    paused = client.post(f"/api/autopilot/missions/{mission_id}/angles/B", json={"paused": True})
    assert paused.status_code == 200, paused.text
    angles = {a["key"]: a for a in paused.json()["angles"]}
    assert angles["B"]["paused"] and angles["B"]["weight"] == 0 and abs(angles["A"]["weight"] + angles["C"]["weight"] - 1) < 0.01
    with SessionLocal() as db:
        assert db.get(OutreachSequence, seq_b).status == "paused"
    client.post(f"/api/autopilot/missions/{mission_id}/angles/A", json={"paused": True})
    last = client.post(f"/api/autopilot/missions/{mission_id}/angles/C", json={"paused": True})
    assert last.status_code == 422  # keep one running
    back = client.post(f"/api/autopilot/missions/{mission_id}/angles/B", json={"paused": False}).json()
    assert {a["key"]: a for a in back["angles"]}["B"]["weight"] > 0
