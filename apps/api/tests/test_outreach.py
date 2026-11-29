"""Lead import + email outreach (fake Gmail, scripted AI: nothing leaves the machine)."""
from __future__ import annotations

import base64
import io
import json
import time
from datetime import timedelta
from email import message_from_bytes

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead, Mailbox, OutreachMessage, Suppression
from app.services import ai, email_verify, lead_import, mail_providers as mp, outreach as svc

client = TestClient(app)

APOLLO_CSV = """First Name,Last Name,Title,Company,Email,Email Status,Website,City,State,# Employees,Person Linkedin Url
Dana,Reyes,Owner,CoolBreeze HVAC,dana@coolbreeze.com,Verified,www.coolbreeze.com,Dallas,TX,25,https://linkedin.com/in/dana
Sam,Lee,Office Manager,CoolBreeze HVAC,sam@coolbreeze.com,Verified,coolbreeze.com,Dallas,TX,25,
Priya,Shah,CEO,Lone Star Air,priya@lonestarair.com,Unverified,lonestarair.com,Austin,TX,11-50,
,,,,,,,,,,
"""


def _chat(content: dict) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]},
                          request=httpx.Request("POST", "https://ai.test/chat/completions"))


@pytest.fixture
def scripted_ai(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-groq")
    monkeypatch.setattr(settings, "ai_models", "groq:openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "ai_min_interval_seconds", 0)
    ai.reset_ai_state()
    prompts: list[str] = []

    def transport(url, headers, payload, timeout):
        user = json.loads(payload["messages"][1]["content"])
        prompts.append(payload["messages"][1]["content"])
        emails = [{"key": p["key"], "subject": "quick question" if "previous_subject" not in p else "Re: quick question",
                   "body": f"Hi {p.get('first_name') or 'there'},\n\nNoticed {p.get('company')} is growing. Worth a chat?"}
                  for p in user["prospects"]]
        return _chat({"emails": emails})

    ai.set_transport(transport)
    yield prompts
    ai.set_transport(None)
    ai.reset_ai_state()


@pytest.fixture(autouse=True)
def offline_dns(monkeypatch):
    email_verify._mx_cache.clear()
    monkeypatch.setattr(email_verify, "_has_mx", lambda domain: domain != "deadmail.test")
    monkeypatch.setattr(settings, "ringo_secret_key", "test-secret-key-0123456789")
    monkeypatch.setattr(settings, "public_app_url", "https://app.example.test")
    monkeypatch.setattr(settings, "reoon_api_key", "")


class FakeGmail:
    def __init__(self):
        self.sent: list[dict] = []
        self.threads: dict[str, list[dict]] = {}

    def __call__(self, method, url, **kwargs):
        req = httpx.Request(method, url)
        if url.endswith("/messages/send"):
            raw = base64.urlsafe_b64decode(kwargs["json"]["raw"])
            n = len(self.sent) + 1
            thread = kwargs["json"].get("threadId") or f"t{n}"
            self.sent.append({"raw": raw, "thread": thread, "mime": message_from_bytes(raw)})
            self.threads.setdefault(thread, []).append(
                {"id": f"m{n}", "labelIds": ["SENT"], "snippet": "", "payload": {"headers": [
                    {"name": "From", "value": "me@ringo.test"}, {"name": "Subject", "value": "x"}]}})
            return httpx.Response(200, json={"id": f"m{n}", "threadId": thread}, request=req)
        if "/threads/" in url:
            thread = url.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"messages": self.threads.get(thread, [])}, request=req)
        if url.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "me@ringo.test"}, request=req)
        if "oauth2.googleapis.com/token" in url:
            return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600}, request=req)
        return httpx.Response(404, json={}, request=req)

    def reply(self, thread: str, sender: str, snippet: str, subject: str = "Re: quick question"):
        self.threads[thread].append({"id": "r", "labelIds": ["INBOX"], "snippet": snippet, "payload": {"headers": [
            {"name": "From", "value": sender}, {"name": "Subject", "value": subject}]}})


@pytest.fixture
def gmail():
    fake = FakeGmail()
    mp.set_http(fake)
    yield fake
    mp.set_http(None)


def _campaign() -> int:
    with SessionLocal() as db:
        campaign = Campaign(name="Texas HVAC", industry="HVAC", location="Texas", targeting={})
        db.add(campaign)
        db.commit()
        return campaign.id


def _import(campaign_id: int, csv_text: str = APOLLO_CSV) -> dict:
    preview = client.post("/api/imports/preview", json={"kind": "paste", "text": csv_text}).json()
    return client.post("/api/imports/commit", json={
        "campaign_id": campaign_id, "headers": preview["headers"], "rows": preview["rows"],
        "mapping": preview["mapping"], "source_label": "apollo.csv"}).json()


# ======================================================================= import

def test_mapping_guesses_common_export_headers():
    mapping = lead_import.suggest_mapping(
        ["First Name", "Last Name", "Title", "Company", "Email", "Email Status", "Website", "Person Linkedin Url",
         "Company Linkedin Url", "# Employees", "Work Direct Phone"])
    assert mapping["first_name"] == "First Name" and mapping["company_name"] == "Company"
    assert mapping["email"] == "Email" and mapping["email_status"] == "Email Status"
    assert mapping["linkedin_url"] == "Person Linkedin Url" and mapping["company_linkedin"] == "Company Linkedin Url"
    assert mapping["employees"] == "# Employees" and mapping["phone"] == "Work Direct Phone"


def test_import_groups_people_by_company_and_merges_on_reimport():
    campaign_id = _campaign()
    result = _import(campaign_id)
    assert result["created"] == 2 and result["people_added"] == 3 and result["skipped_rows"] == 0
    with SessionLocal() as db:
        cool = db.query(Lead).filter_by(campaign_id=campaign_id, domain="coolbreeze.com").one()
        assert {p["name"] for p in cool.decision_makers} == {"Dana Reyes", "Sam Lee"}
        dana = next(p for p in cool.decision_makers if p["name"] == "Dana Reyes")
        assert dana["title"] == "Owner" and dana["email_verification_status"] == "valid"
        assert cool.city == "Dallas" and cool.employee_count == 25
        lone = db.query(Lead).filter_by(campaign_id=campaign_id, domain="lonestarair.com").one()
        assert lone.employee_range == "11-50"
        assert lone.decision_makers[0]["email_verification_status"] == "risky"
    again = _import(campaign_id, APOLLO_CSV + "Kim,Ng,Sales Director,CoolBreeze HVAC,kim@coolbreeze.com,,coolbreeze.com,Dallas,TX,,\n")
    assert again["created"] == 0 and again["merged"] == 2 and again["people_added"] == 1


def test_import_into_new_campaign_from_excel_and_tab_paste():
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["Business Name", "Domain", "Contact", "Job Title", "Work Email"])
    sheet.append(["Acme Roofing", "acmeroof.com", "Jo Park", "Founder", "jo@acmeroof.com"])
    buffer = io.BytesIO()
    book.save(buffer)
    preview = client.post("/api/imports/preview", json={
        "kind": "file", "filename": "leads.xlsx", "content_base64": base64.b64encode(buffer.getvalue()).decode()}).json()
    assert preview["mapping"]["company_name"] == "Business Name" and preview["mapping"]["full_name"] == "Contact"
    result = client.post("/api/imports/commit", json={
        "new_campaign": {"name": "Imported roofers"}, "headers": preview["headers"], "rows": preview["rows"],
        "mapping": preview["mapping"], "source_label": "leads.xlsx"}).json()
    assert result["created"] == 1 and result["campaign_name"] == "Imported roofers"

    pasted = client.post("/api/imports/preview", json={"kind": "paste", "text": "Company\tEmail\nZed Plumbing\tinfo@zed.com\n"}).json()
    assert pasted["mapping"] == {"company_name": "Company", "email": "Email"}


def test_isp_and_shared_mailboxes_never_merge_different_companies():
    campaign_id = _campaign()
    csv_text = (
        "Company,Contact Name,Email,Phone,City,State\n"
        "Patch Heating,Jeremy Patch,jeremypatch@ymail.com,+15592409471,Fresno,XX\n"
        "Sanborn Air,James Sanborn,james_sanborn@ymail.com,+15305102621,Chico,XX\n"
        "Daly Plumbing,Tom Daly,daly.thomas@sbcglobal.net,+12485051130,Troy,XX\n"
        "Morin Roofing,Rene Morin,renemorin@sbcglobal.net,+12146421979,Dallas,XX\n"
        "Alpha Dental,Ann Alpha,ann@smallisp.net,+12125550101,Albany,XX\n"
        "Beta Dental,Bo Beta,bo@smallisp.net,+12125550102,Buffalo,XX\n"
        "Gamma Dental,Gil Gamma,gil@smallisp.net,+12125550103,Utica,XX\n"
        "Real Co,Rae Real,rae@realco.com,+12125550104,Rome,NY\n"
        "Real Co,Ray Real,ray@realco.com,+12125550105,Rome,NY\n"
        "Greenfield Vet,,,+14137749919,Greenfield,MA\n"
        "Greenfield Vet,,,+19379813169,Greenfield,OH\n"
    )
    result = _import(campaign_id, csv_text)
    assert result["created"] == 10  # only the two Real Co rows (same company domain) become one lead
    again = _import(campaign_id, "Company,Phone,City,State\nGreenfield Vet,+19379813169,Greenfield,OH\n")
    assert again["merged"] == 1 and again["created"] == 0  # matched to the Ohio clinic, not the Massachusetts one
    with SessionLocal() as db:
        leads = {l.company_name: l for l in db.query(Lead).filter_by(campaign_id=campaign_id).all()}
        assert leads["Patch Heating"].website is None and leads["Patch Heating"].domain is None
        assert len(leads["Patch Heating"].decision_makers) == 1
        assert leads["Alpha Dental"].domain is None  # smallisp.net is shared by 3 companies in this file
        assert leads["Real Co"].domain == "realco.com" and len(leads["Real Co"].decision_makers) == 2


def test_import_errors_are_friendly():
    assert client.post("/api/imports/preview", json={"kind": "paste", "text": "only a header"}).status_code == 422
    url = lead_import.google_sheet_csv_url("https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/edit#gid=77")
    assert url.endswith("/export?format=csv&gid=77")
    response = client.post("/api/imports/commit", json={"campaign_id": _campaign(), "headers": ["Foo"], "rows": [["x"]],
                                                        "mapping": {"notes": "Foo"}})
    assert response.status_code == 422 and "Company name" in response.json()["detail"]


# ======================================================================= outreach

def _mailbox(limit: int = 30) -> int:
    with SessionLocal() as db:
        box = Mailbox(provider="gmail", email="me@ringo.test", display_name="Ahsam", settings={}, daily_limit=limit,
                      min_gap_seconds=30, secret=mp.encrypt_secret({"access_token": "a", "refresh_token": "r",
                                                                     "expires_at": time.time() + 3000}))
        db.add(box)
        db.commit()
        return box.id


def _sequence(campaign_id: int, mailbox_id: int, **extra) -> dict:
    return client.post("/api/outreach/sequences", json={
        "name": "Texas HVAC owners", "campaign_id": campaign_id, "mailbox_ids": [mailbox_id],
        "title_keywords": "owner, ceo", "footer": "RINGO, 123 Main St, Dallas TX", **extra}).json()


def test_recipients_follow_title_filter_and_suppression():
    campaign_id = _campaign()
    _import(campaign_id)
    sequence = _sequence(campaign_id, _mailbox())
    people = client.get(f"/api/outreach/sequences/{sequence['id']}/recipients").json()
    assert {p["email"] for p in people["sample"]} == {"dana@coolbreeze.com", "priya@lonestarair.com"}
    client.post("/api/outreach/suppressions", json={"values": "lonestarair.com"})
    people = client.get(f"/api/outreach/sequences/{sequence['id']}/recipients").json()
    assert [p["email"] for p in people["sample"]] == ["dana@coolbreeze.com"]


def test_draft_review_approve_send_reply_flow(scripted_ai, gmail):
    campaign_id = _campaign()
    _import(campaign_id)
    box_id = _mailbox()
    sequence = _sequence(campaign_id, box_id)
    drafted = client.post(f"/api/outreach/sequences/{sequence['id']}/draft", json={"limit": 10}).json()
    assert drafted["drafted"] == 2
    assert "CoolBreeze HVAC" in scripted_ai[0] and "RINGO" in scripted_ai[0]
    drafts = client.get("/api/outreach/messages", params={"sequence_id": sequence["id"], "status": "draft"}).json()
    assert {d["to_email"] for d in drafts} == {"dana@coolbreeze.com", "priya@lonestarair.com"}
    dana = next(d for d in drafts if d["to_email"] == "dana@coolbreeze.com")
    assert dana["body"].startswith("Hi Dana")

    # Nothing goes out until approved.
    with SessionLocal() as db:
        assert svc.send_due(db) == 0
    edited = client.patch(f"/api/outreach/messages/{dana['id']}", json={"subject": "hvac in dallas"}).json()
    assert edited["subject"] == "hvac in dallas"
    assert client.post("/api/outreach/messages/approve", json={"ids": [dana["id"]]}).json()["approved"] == 1
    with SessionLocal() as db:
        assert svc.send_due(db) == 1
    mime = gmail.sent[0]["mime"]
    assert mime["To"].endswith("<dana@coolbreeze.com>") and mime["Subject"] == "hvac in dallas"
    assert "List-Unsubscribe" in mime and "One-Click" in mime["List-Unsubscribe-Post"]
    text = mime.get_payload(decode=True).decode()
    assert "123 Main St" in text and "https://app.example.test/api/outreach/u/" in text
    with SessionLocal() as db:
        lead = db.query(Lead).filter_by(domain="coolbreeze.com").one()
        assert lead.outreach_stage == "contacted"

    # Follow-up is drafted for review after the wait and stays in the same thread.
    with SessionLocal() as db:
        message = db.get(OutreachMessage, dana["id"])
        message.sent_at = message.sent_at - timedelta(days=4)
        db.commit()
        assert svc.draft_follow_ups(db) == 1
        follow = db.query(OutreachMessage).filter_by(to_email="dana@coolbreeze.com", step=2).one()
        assert follow.status == "draft" and follow.subject.startswith("Re: ")
        follow_id = follow.id
    client.post("/api/outreach/messages/approve", json={"ids": [follow_id]})
    with SessionLocal() as db:
        db.get(Mailbox, box_id).last_sent_at = None
        db.commit()
        assert svc.send_due(db) == 1
    assert gmail.sent[1]["thread"] == gmail.sent[0]["thread"]
    assert gmail.sent[1]["mime"]["In-Reply-To"] == gmail.sent[0]["mime"]["Message-ID"]

    # A reply stops the sequence and moves the lead to Replied.
    gmail.reply(gmail.sent[0]["thread"], "Dana Reyes <dana@coolbreeze.com>", "Sure, Tuesday works")
    with SessionLocal() as db:
        found = svc.check_replies(db, force=True)
        assert found["replies"] == 1
        lead = db.query(Lead).filter_by(domain="coolbreeze.com").one()
        assert lead.outreach_stage == "replied" and "Tuesday" in lead.outreach_note
        statuses = {m.step: m.status for m in db.query(OutreachMessage).filter_by(to_email="dana@coolbreeze.com")}
        assert statuses[2] == "replied"


def test_daily_limit_bounce_and_unsubscribe(scripted_ai, gmail):
    campaign_id = _campaign()
    _import(campaign_id)
    box_id = _mailbox(limit=1)
    sequence = _sequence(campaign_id, box_id)
    client.post(f"/api/outreach/sequences/{sequence['id']}/draft", json={"limit": 10})
    ids = [d["id"] for d in client.get("/api/outreach/messages", params={"status": "draft"}).json()]
    client.post("/api/outreach/messages/approve", json={"ids": ids})
    with SessionLocal() as db:
        assert svc.send_due(db) == 1
        db.get(Mailbox, box_id).last_sent_at = None
        db.commit()
        assert svc.send_due(db) == 0  # daily limit of 1 reached
    first = gmail.sent[0]
    gmail.reply(first["thread"], "Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "Address not found",
                subject="Delivery Status Notification (Failure)")
    with SessionLocal() as db:
        assert svc.check_replies(db, force=True)["bounces"] == 1
        bounced_to = first["mime"]["To"].split("<")[-1].rstrip(">")
        assert db.query(Suppression).filter_by(value=bounced_to, reason="bounced").count() == 1
        queued = db.query(OutreachMessage).filter_by(status="approved").one()
        token = svc.unsubscribe_token(queued.id)
    assert "Unsubscribe" in client.get(f"/api/outreach/u/{token}").text
    page = client.post(f"/api/outreach/u/{token}")
    assert page.status_code == 200 and "unsubscribed" in page.text
    with SessionLocal() as db:
        assert db.query(OutreachMessage).filter_by(status="approved").count() == 0
    assert client.post("/api/outreach/u/1.bad").status_code == 400


def test_invalid_addresses_are_skipped_and_cannot_be_approved(scripted_ai, gmail):
    campaign_id = _campaign()
    _import(campaign_id, "Company,Email,Title,Name\nGhost Co,owner@deadmail.test,Owner,Al Ghost\n")
    sequence = _sequence(campaign_id, _mailbox())
    result = client.post(f"/api/outreach/sequences/{sequence['id']}/draft", json={"limit": 5}).json()
    assert result["skipped_invalid"] == 1 and result["drafted"] == 0
    message = client.get("/api/outreach/messages", params={"status": "skipped"}).json()[0]
    assert message["verification"] == "invalid"
    assert client.post("/api/outreach/messages/approve", json={"ids": [message["id"]]}).json()["approved"] == 0
    assert client.patch(f"/api/outreach/messages/{message['id']}", json={"status": "draft"}).status_code == 422


def test_secrets_encrypted_and_oauth_state_signed(monkeypatch):
    token = mp.encrypt_secret({"refresh_token": "super-secret"})
    assert "super-secret" not in token and mp.decrypt_secret(token)["refresh_token"] == "super-secret"
    state = mp.make_state("gmail", 7)
    assert mp.read_state(state, "gmail") == 7
    with pytest.raises(mp.MailboxError):
        mp.read_state(state, "outlook")
    monkeypatch.setattr(settings, "google_oauth_client_id", "cid")
    monkeypatch.setattr(settings, "google_oauth_client_secret", "csecret")
    url = client.post("/api/outreach/oauth/gmail/start").json()["url"]
    assert "gmail.send" in url and "access_type=offline" in url
    assert "redirect_uri=https%3A%2F%2Fapp.example.test%2Fapi%2Foutreach%2Foauth%2Fgmail%2Fcallback" in url
    monkeypatch.setattr(settings, "ringo_secret_key", "")
    assert client.post("/api/outreach/oauth/gmail/start").status_code == 422


def test_made_up_claims_are_rewritten_for_thin_prospects(monkeypatch):
    """When we know nothing about a company, "I saw your blog post" style lines trigger one rewrite."""
    calls: list[dict] = []

    def fake_complete(system, user, max_tokens=2000):
        payload = json.loads(user)
        calls.append(payload)
        key = payload["prospects"][0]["key"]
        if len(calls) == 1:
            return {"emails": [{"key": key, "subject": "quick idea", "body": "Hi Ana,\n\nI saw your recent blog post about expansion. Worth a chat?"}]}, "test"
        return {"emails": [{"key": key, "subject": "quick idea", "body": "Hi Ana,\n\nRoofers in Miami get slammed before storms. Worth a chat?"}]}, "test"

    monkeypatch.setattr(svc, "complete_json", fake_complete)
    with SessionLocal() as db:
        sequence = svc.OutreachSequence(name="t", steps=svc.DEFAULT_STEPS, title_keywords=[], mailbox_ids=[])
        results, _ = svc._write(db, sequence, [{"key": "k1", "name": "Ana Diaz", "title": "Owner"}], 1)
    assert len(calls) == 2 and "warning" in calls[1] and calls[1]["today"]
    assert "blog" not in results["k1"]["body"] and "slammed" in results["k1"]["body"]


def test_change_recipient_to_another_person_or_any_address(scripted_ai, gmail):
    campaign_id = _campaign()
    _import(campaign_id)
    with SessionLocal() as db:
        lead = db.query(Lead).filter_by(domain="coolbreeze.com").one()
        lead.emails = ["info@coolbreeze.com"]
        db.commit()
    sequence = _sequence(campaign_id, _mailbox())
    client.post(f"/api/outreach/sequences/{sequence['id']}/draft", json={"limit": 10})
    drafts = client.get("/api/outreach/messages", params={"sequence_id": sequence["id"], "status": "draft"}).json()
    dana = next(d for d in drafts if d["to_email"] == "dana@coolbreeze.com")
    priya = next(d for d in drafts if d["to_email"] == "priya@lonestarair.com")

    # Every known address for the company is offered, current one first.
    options = client.get(f"/api/outreach/messages/{dana['id']}/addresses").json()
    assert options["can_change"] is True
    emails = [o["email"] for o in options["options"]]
    assert emails == ["dana@coolbreeze.com", "sam@coolbreeze.com", "info@coolbreeze.com"]
    assert options["options"][0]["current"] and options["options"][0]["kind"] == "person"
    assert {o["email"]: o["kind"] for o in options["options"]}["info@coolbreeze.com"] == "company"

    # Pick another decision-maker: name, title and greeting follow; verification resets.
    client.post("/api/outreach/messages/verify", json={"ids": [dana["id"]]})
    moved = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": "sam@coolbreeze.com"}).json()
    assert moved["to_email"] == "sam@coolbreeze.com" and moved["to_name"] == "Sam Lee"
    assert moved["to_title"] == "Office Manager" and moved["body"].startswith("Hi Sam,")
    assert moved["verification"] is None

    # Type any other address (with or without a name).
    custom = client.patch(f"/api/outreach/messages/{dana['id']}",
                          json={"to_email": "  Ops@Partner-Firm.com ", "to_name": ""}).json()
    assert custom["to_email"] == "ops@partner-firm.com" and custom["to_name"] is None
    assert custom["body"].startswith("Hi there,")
    named = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_name": "Jordan Blake"}).json()
    assert named["to_name"] == "Jordan Blake" and named["body"].startswith("Hi Jordan,")

    # Bad, blocked or already-used addresses are refused with a clear reason.
    bad = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": "jordan at partner"})
    assert bad.status_code == 422 and "email address" in bad.json()["detail"]
    client.post("/api/outreach/suppressions", json={"values": "stop@partner-firm.com"})
    blocked = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": "stop@partner-firm.com"})
    assert blocked.status_code == 422 and "do-not-contact" in blocked.json()["detail"]
    used = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": priya["to_email"]})
    assert used.status_code == 422 and "already has an email" in used.json()["detail"]

    # A hand-written greeting is never touched.
    client.patch(f"/api/outreach/messages/{dana['id']}", json={"body": "Hey team!\n\nQuick one."})
    kept = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": "ceo@partner-firm.com"}).json()
    assert kept["body"].startswith("Hey team!")

    # It really goes to the chosen address.
    assert client.post("/api/outreach/messages/approve", json={"ids": [dana["id"]]}).json()["approved"] == 1
    with SessionLocal() as db:
        assert svc.send_due(db) == 1
    assert gmail.sent[0]["mime"]["To"].endswith("<ceo@partner-firm.com>") or gmail.sent[0]["mime"]["To"] == "ceo@partner-firm.com"

    # Sent emails and follow-ups keep their address.
    sent = client.patch(f"/api/outreach/messages/{dana['id']}", json={"to_email": "x@partner-firm.com"})
    assert sent.status_code == 422
    with SessionLocal() as db:
        message = db.get(OutreachMessage, dana["id"])
        message.sent_at = message.sent_at - timedelta(days=4)
        db.commit()
        assert svc.draft_follow_ups(db) == 1
        follow = db.query(OutreachMessage).filter_by(to_email="ceo@partner-firm.com", step=2).one()
        follow_id = follow.id
    info = client.get(f"/api/outreach/messages/{follow_id}/addresses").json()
    assert info["can_change"] is False and "same address" in info["reason"]
    refused = client.patch(f"/api/outreach/messages/{follow_id}", json={"to_email": "other@partner-firm.com"})
    assert refused.status_code == 422 and "same address" in refused.json()["detail"]


def test_approved_email_goes_back_to_review_when_recipient_changes(scripted_ai, gmail):
    campaign_id = _campaign()
    _import(campaign_id)
    sequence = _sequence(campaign_id, _mailbox())
    client.post(f"/api/outreach/sequences/{sequence['id']}/draft", json={"limit": 10})
    drafts = client.get("/api/outreach/messages", params={"sequence_id": sequence["id"], "status": "draft"}).json()
    first = drafts[0]
    client.post("/api/outreach/messages/approve", json={"ids": [first["id"]]})
    moved = client.patch(f"/api/outreach/messages/{first['id']}", json={"to_email": "new.person@example.org"}).json()
    assert moved["status"] == "draft" and moved["scheduled_at"] is None
