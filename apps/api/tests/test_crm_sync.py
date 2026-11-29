"""RINGO SCRAPER <-> RINGO CRM sync, against an in-memory fake of the CRM's ringo_* functions."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, CrmLink, Lead, OutreachMessage, OutreachSequence, Suppression
from app.services import crm_sync, outreach

client = TestClient(app)
CLIENT_ID = "11111111-1111-1111-1111-111111111111"
REP_ID = "22222222-2222-2222-2222-222222222222"


class FakeCrm:
    """Mimics apps/api/crm/supabase_ringo_sync.sql closely enough to test the scraper side."""

    def __init__(self):
        self.leads: dict[str, dict] = {}
        self.activities: list[dict] = []
        self.tasks: list[dict] = []
        self.calls: list[str] = []

    def __call__(self, name, params, client=None):
        self.calls.append(name)
        return getattr(self, name)(**params)

    def ringo_crm_options(self):
        return {"clients": [{"id": CLIENT_ID, "name": "Acme Roofing", "status": "active"}],
                "reps": [{"id": REP_ID, "name": "Ahsam", "role": "admin"}]}

    def ringo_receive_leads(self, p_client_id, p_assigned_to, p_batch_label, p_leads):
        results, created, updated, skipped = [], 0, 0, 0
        for row in p_leads:
            if not row.get("company_name") or not row.get("contact_name"):
                skipped += 1
                results.append({"ref": row["ref"], "action": "skipped", "reason": "Missing company or contact name"})
                continue
            match = next((l for l in self.leads.values() if row.get("email") and l.get("email") == row["email"]), None) or \
                next((l for l in self.leads.values() if l["company_name"] == row["company_name"]
                      and l["contact_name"].lower() == row["contact_name"].lower()), None)
            if match:
                updated += 1
                results.append({"ref": row["ref"], "action": "updated", "crm_id": match["id"],
                                "status": match["status"], "temperature": match["temperature"]})
                continue
            crm_id = str(uuid.uuid4())
            self.leads[crm_id] = {**row, "id": crm_id, "status": "new", "temperature": "cold", "client_id": p_client_id,
                                  "assigned_to": p_assigned_to, "do_not_call": False, "deleted": False}
            created += 1
            results.append({"ref": row["ref"], "action": "created", "crm_id": crm_id, "status": "new", "temperature": "cold"})
        return {"batch_id": "b1", "created": created, "updated": updated, "skipped": skipped, "results": results}

    def ringo_lead_updates(self, p_ids):
        return [{"id": i, "status": self.leads[i]["status"], "temperature": self.leads[i]["temperature"],
                 "do_not_call": self.leads[i]["do_not_call"], "deleted": self.leads[i]["deleted"],
                 "assigned_to": "Ahsam"} for i in p_ids if i in self.leads]

    def ringo_log_reply(self, p_lead_id, p_details):
        lead = self.leads[p_lead_id]
        self.activities.append({"lead_id": p_lead_id, "type": "email_reply", **p_details})
        self.tasks.append({"lead_id": p_lead_id, "title": "Reply to email", "due": "today"})
        if lead["temperature"] == "cold":
            lead["temperature"] = "warm"
        return {"activity_id": "a1", "task_id": "t1", "temperature": lead["temperature"]}


@pytest.fixture
def crm(monkeypatch):
    fake = FakeCrm()
    monkeypatch.setattr(settings, "crm_supabase_url", "https://crm.example.supabase.co")
    monkeypatch.setattr(settings, "crm_supabase_anon_key", "anon-test-key")
    monkeypatch.setattr(settings, "crm_sync_secret", "s" * 40)
    monkeypatch.setattr(crm_sync, "_rpc", fake)
    return fake


def _seed() -> tuple[int, int, int]:
    with SessionLocal() as db:
        campaign = Campaign(name="Dallas HVAC", industry="HVAC", location="Dallas, TX", targeting={})
        db.add(campaign)
        db.flush()
        with_people = Lead(campaign_id=campaign.id, dedupe_key="coolbreeze", company_name="CoolBreeze HVAC",
                           website="https://coolbreeze.com", city="Dallas", region="TX", country="US",
                           phones=["+1 214-555-0100"], emails=["info@coolbreeze.com"], score=82,
                           ai_summary="Family HVAC firm, 25 staff", decision_makers=[
                               {"name": "Dana Reyes", "title": "Owner", "email": "dana@coolbreeze.com",
                                "email_verification_status": "valid", "linkedin_url": "https://linkedin.com/in/dana"},
                               {"name": "Sam Lee", "title": "Office Manager"},
                               {"name": "Bad Mail", "title": "Tech", "email": "bad@coolbreeze.com",
                                "email_verification_status": "invalid"},
                           ])
        no_people = Lead(campaign_id=campaign.id, dedupe_key="lonestar", company_name="Lone Star Air", region="TX",
                         phones=["+1 512-555-0199"], emails=["hello@lonestarair.com"], decision_makers=[])
        db.add_all([with_people, no_people])
        db.commit()
        return campaign.id, with_people.id, no_people.id


def test_not_configured_says_which_variables_are_missing(monkeypatch):
    monkeypatch.setattr(settings, "crm_supabase_url", "")
    monkeypatch.setattr(settings, "crm_supabase_anon_key", "")
    monkeypatch.setattr(settings, "crm_sync_secret", "short")
    status = client.get("/api/crm/status").json()
    assert status["configured"] is False
    assert any("CRM_SYNC_SECRET" in m for m in status["missing"])
    response = client.get("/api/crm/options")
    assert response.status_code == 422 and "Railway" in response.json()["detail"]


def test_build_contacts_merges_people_into_one_crm_lead(crm):
    _, with_people, no_people = _seed()
    with SessionLocal() as db:
        rows = crm_sync.build_contacts(db, db.get(Lead, with_people), db.get(Campaign, db.get(Lead, with_people).campaign_id))
        assert len(rows) == 1  # one company = one CRM lead, never split per decision maker
        dana = rows[0]
        assert dana["contact_name"] == "Dana Reyes" and dana["job_title"] == "Owner"
        assert dana["email"] == "dana@coolbreeze.com" and dana["email_verified"] is True
        assert dana["phone"] == "+1 214-555-0100"
        cf = dana["custom_fields"]
        assert cf["ringo_decision_makers"] == "3"
        assert cf["ringo_other_contacts"] == "Sam Lee (Office Manager) | Bad Mail (Tech)"  # invalid address never sent
        assert "bad@coolbreeze.com" not in str(dana)
        assert cf["ringo_score"] == "82/100" and cf["ringo_ai_summary"].startswith("Family")
        assert cf["ringo_lead_id"] == str(with_people) and cf["ringo_campaign"] == "Dallas HVAC"
        assert all(k.startswith("ringo_") and isinstance(v, str) for k, v in cf.items())  # renders as text in the CRM
        assert dana["state"] == "TX" and dana["country"] == "United States" and dana["tags"] == ["Dallas HVAC"]
        assert dana["ref"] == f"{with_people}|dana@coolbreeze.com"
        assert [m["key"] for m in dana["_members"]] == ["dana@coolbreeze.com", "name:sam lee", "name:bad mail"]

        # an unknown reply address falls back to the best contact
        fallback = crm_sync.build_contacts(db, db.get(Lead, with_people), None, only_email="nobody@x.com")[0]
        assert fallback["contact_name"] == "Dana Reyes"

        main = crm_sync.build_contacts(db, db.get(Lead, no_people), None)
        assert len(main) == 1 and main[0]["contact_name"] == "Main line"
        assert main[0]["email"] == "hello@lonestarair.com" and main[0]["phone"] == "+1 512-555-0199"
        assert main[0]["ref"] == f"{no_people}|hello@lonestarair.com"


def test_options_and_push_campaign_creates_links(crm):
    campaign_id, with_people, no_people = _seed()
    opts = client.get("/api/crm/options").json()
    assert opts["clients"][0]["name"] == "Acme Roofing" and opts["reps"][0]["id"] == REP_ID

    response = client.post("/api/crm/push", json={"client_id": CLIENT_ID, "client_name": "Acme Roofing",
                                                  "assigned_to": REP_ID, "campaign_id": campaign_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created"] == 2 and body["companies"] == 2 and body["contacts"] == 2 and body["remaining"] == 0
    assert all(l["assigned_to"] == REP_ID and l["client_id"] == CLIENT_ID for l in crm.leads.values())

    links = client.get(f"/api/crm/links?campaign_id={campaign_id}").json()
    assert len(links) == 4 and {l["client"] for l in links} == {"Acme Roofing"}  # every person points at the CRM lead
    assert len({l["crm_lead_id"] for l in links if l["lead_id"] == with_people}) == 1
    scoped = client.get(f"/api/crm/links?lead_ids={no_people},999999").json()
    assert [l["lead_id"] for l in scoped] == [no_people]

    # by default companies already in the CRM are not sent again
    again = client.post("/api/crm/push", json={"client_id": CLIENT_ID, "lead_ids": [with_people]}).json()
    assert again["already_sent"] == 1 and again["created"] == 0 and again["updated"] == 0
    # campaign send again: nothing left
    rest = client.post("/api/crm/push", json={"client_id": CLIENT_ID, "campaign_id": campaign_id}).json()
    assert rest["companies"] == 0 and rest["remaining"] == 0
    # re-send on purpose updates instead of duplicating
    forced = client.post("/api/crm/push", json={"client_id": CLIENT_ID, "lead_ids": [with_people],
                                                "skip_sent": False}).json()
    assert forced["updated"] == 1 and forced["created"] == 0
    with SessionLocal() as db:
        assert db.query(CrmLink).count() == 4
    status = client.get("/api/crm/status").json()
    assert status["configured"] is True and status["companies_sent"] == 2

    # leads list can be filtered by the In CRM mark
    with SessionLocal() as db:
        db.add(Lead(campaign_id=campaign_id, dedupe_key="fresh", company_name="Fresh Air Co", region="TX",
                    phones=["+1 972-555-0101"], emails=["hi@freshair.com"], decision_makers=[]))
        db.commit()
    not_sent = client.get(f"/api/campaigns/{campaign_id}/leads?in_crm=false").json()
    assert [l["company_name"] for l in not_sent] == ["Fresh Air Co"]
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?in_crm=true").json()) == 2


def test_push_requires_client_and_selection(crm):
    _seed()
    assert client.post("/api/crm/push", json={"client_id": CLIENT_ID}).status_code == 422
    assert client.post("/api/crm/push", json={"client_id": "", "lead_ids": [1]}).status_code == 422


def test_pull_maps_crm_status_back(crm):
    campaign_id, with_people, no_people = _seed()
    client.post("/api/crm/push", json={"client_id": CLIENT_ID, "campaign_id": campaign_id})
    with SessionLocal() as db:
        seq = OutreachSequence(name="s", campaign_id=campaign_id, steps=[{"wait_days": 0}])
        db.add(seq)
        db.flush()
        db.add(OutreachMessage(sequence_id=seq.id, lead_id=with_people, to_email="dana@coolbreeze.com", step=2,
                               subject="x", body="y", status="approved"))
        db.add(OutreachMessage(sequence_id=seq.id, lead_id=no_people, to_email="hello@lonestarair.com", step=2,
                               subject="x", body="y", status="draft"))
        db.commit()
        dana_crm = db.query(CrmLink).filter_by(email="dana@coolbreeze.com").one().crm_lead_id
        main_crm = db.query(CrmLink).filter_by(email="hello@lonestarair.com").one().crm_lead_id

    crm.leads[dana_crm]["status"] = "meeting_booked"
    crm.leads[main_crm]["status"] = "not_interested"
    result = client.post("/api/crm/pull").json()
    assert result["checked"] == 2 and result["blocked"] == 1 and result["stopped_emails"] == 1

    with SessionLocal() as db:
        assert db.get(Lead, with_people).outreach_stage == "meeting"
        assert db.get(Lead, no_people).outreach_stage == "lost"  # its only contact said no
        assert db.query(Suppression).filter_by(value="hello@lonestarair.com").one().reason == "crm"
        statuses = {m.to_email: m.status for m in db.query(OutreachMessage).all()}
        assert statuses == {"dana@coolbreeze.com": "stopped", "hello@lonestarair.com": "stopped"}
        assert "dana@coolbreeze.com" in crm_sync.held_emails(db)
        # a won lead is never moved back
        db.get(Lead, with_people).outreach_stage = "won"
        db.commit()
    client.post("/api/crm/pull")
    with SessionLocal() as db:
        assert db.get(Lead, with_people).outreach_stage == "won"


def test_held_emails_are_not_drafted_again(crm):
    campaign_id, with_people, _ = _seed()
    client.post("/api/crm/push", json={"client_id": CLIENT_ID, "lead_ids": [with_people]})
    with SessionLocal() as db:
        seq = OutreachSequence(name="s", campaign_id=campaign_id, steps=[{"wait_days": 0}], use_company_emails=True)
        db.add(seq)
        db.commit()
        before = [r["email"] for r in outreach.candidate_recipients(db, seq)]
        link = db.query(CrmLink).filter_by(email="dana@coolbreeze.com").one()
        crm.leads[link.crm_lead_id]["status"] = "interested"
    assert "dana@coolbreeze.com" in before
    client.post("/api/crm/pull")
    with SessionLocal() as db:
        after = [r["email"] for r in outreach.candidate_recipients(db, db.query(OutreachSequence).one())]
    assert "dana@coolbreeze.com" not in after


def test_reply_pushes_lead_then_logs_once(crm):
    campaign_id, with_people, _ = _seed()
    with SessionLocal() as db:
        seq = OutreachSequence(name="s", campaign_id=campaign_id, steps=[{"wait_days": 0}])
        db.add(seq)
        db.flush()
        msg = OutreachMessage(sequence_id=seq.id, lead_id=with_people, to_email="dana@coolbreeze.com", step=1,
                              subject="quick idea", body="hi", status="replied",
                              replied_at=datetime.now(timezone.utc), reply_snippet="Call me Thursday")
        draft = OutreachMessage(sequence_id=seq.id, lead_id=with_people, to_email="sam@coolbreeze.com", step=1,
                                subject="x", body="y", status="sent")
        db.add_all([msg, draft])
        db.commit()
        msg_id, draft_id = msg.id, draft.id

    # not in CRM yet and no client chosen -> clear message
    response = client.post("/api/crm/push-reply", json={"message_id": msg_id})
    assert response.status_code == 422 and "Choose a CRM client" in response.json()["detail"]

    first = client.post("/api/crm/push-reply", json={"message_id": msg_id, "client_id": CLIENT_ID,
                                                     "assigned_to": REP_ID}).json()
    assert first["already_logged"] is False and first["temperature"] == "warm" and first["task_created"]
    assert first["pushed"]["contacts"] == 1  # only the person who replied was sent
    assert crm.activities[0]["snippet"] == "Call me Thursday" and len(crm.tasks) == 1
    assert crm.leads[first["crm_lead_id"]]["status"] == "new"  # status is left to the team

    second = client.post("/api/crm/push-reply", json={"message_id": msg_id}).json()
    assert second["already_logged"] is True and len(crm.tasks) == 1

    no_reply = client.post("/api/crm/push-reply", json={"message_id": draft_id, "client_id": CLIENT_ID})
    assert no_reply.status_code == 422


def test_rpc_error_messages_are_friendly(monkeypatch):
    monkeypatch.setattr(settings, "crm_supabase_url", "https://crm.example.supabase.co")
    monkeypatch.setattr(settings, "crm_supabase_anon_key", "anon-test-key")
    monkeypatch.setattr(settings, "crm_sync_secret", "s" * 40)
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["apikey"] = request.headers.get("apikey")
        seen["body"] = request.content
        return httpx.Response(400, json={"code": "42501", "message": "RINGO sync: not authorized"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(crm_sync.CrmError, match="refused the sync secret"):
            crm_sync._rpc("ringo_crm_options", {}, client=http)
    assert seen["url"] == "https://crm.example.supabase.co/rest/v1/rpc/ringo_crm_options"
    assert seen["apikey"] == "anon-test-key" and b"p_secret" in seen["body"]

    def missing(request):
        return httpx.Response(404, json={"message": "Could not find the function public.ringo_crm_options"})

    with httpx.Client(transport=httpx.MockTransport(missing)) as http:
        with pytest.raises(crm_sync.CrmError, match="not installed"):
            crm_sync._rpc("ringo_crm_options", {}, client=http)


def test_publishable_key_goes_in_apikey_header_only():
    from app.services.crm_sync import _auth_headers
    h = _auth_headers("sb_publishable_abc123")
    assert h["apikey"] == "sb_publishable_abc123" and "Authorization" not in h


def test_legacy_anon_jwt_also_sent_as_bearer():
    from app.services.crm_sync import _auth_headers
    h = _auth_headers("eyJhbGciOiJIUzI1NiJ9.x.y")
    assert h["Authorization"] == "Bearer eyJhbGciOiJIUzI1NiJ9.x.y"
