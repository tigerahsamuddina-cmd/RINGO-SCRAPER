"""Signals: client profiles, live-web hunting, company checks and assistant tools."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, ClientProfile, Lead, Signal
from app.services import ai, signals as svc, web_search


def _chat(content: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": json.dumps(content)}}]},
        request=httpx.Request("POST", "https://ai.test/chat/completions"),
    )


@pytest.fixture
def scripted_ai(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-groq")
    monkeypatch.setattr(settings, "ai_models", "groq:openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "ai_min_interval_seconds", 0)
    ai.reset_ai_state()
    prompts: list[str] = []

    def install(replies: list[dict]):
        queue = list(replies)

        def transport(url, headers, payload, timeout):
            prompts.append(payload["messages"][0]["content"] + "\n---\n" + payload["messages"][1]["content"])
            return _chat(queue.pop(0))

        ai.set_transport(transport)
        return prompts

    yield install
    ai.set_transport(None)


@pytest.fixture
def fake_web():
    queries: list[tuple] = []

    def backend(query, news, days, max_results, include_domains):
        queries.append((query, news, days, include_domains))
        if include_domains and "jobs.lever.co" in include_domains:
            rows = [{"title": "Sales Development Representative - Acme Cloud", "url": "https://jobs.lever.co/acmecloud/1",
                     "snippet": "Acme Cloud is hiring its first SDR team in Austin.", "published": "2026-11-20",
                     "source": "jobs.lever.co"}]
        else:
            rows = [{"title": "Beta Analytics raises $12M Series A", "url": "https://news.example.com/beta",
                     "snippet": "Beta Analytics, a B2B SaaS startup, raised $12M to grow its sales team.",
                     "published": "2026-11-18", "source": "news.example.com"}]
        return {"query": query, "provider": "Fake", "results": rows, "errors": []}

    web_search.set_backend(backend)
    yield queries
    web_search.set_backend(None)


HUNT_PLAN = {"queries": [
    {"type": "hiring", "query": "SDR B2B SaaS Austin", "news": False},
    {"type": "funding", "query": "B2B SaaS raises Series A", "news": True},
]}
HUNT_EXTRACT = {"signals": [
    {"result": 1, "company": "Acme Cloud", "domain": "acmecloud.io", "location": "Austin, TX", "signal_type": "hiring",
     "title": "Hiring first SDR team", "summary": "Acme Cloud posted an SDR role.",
     "why_relevant": "Building outbound from scratch: RINGO can supply SDRs now.", "published": "2026-11-20", "strength": 88},
    {"result": 2, "company": "Beta Analytics", "domain": "betaanalytics.com", "signal_type": "funding",
     "title": "Raised $12M Series A", "summary": "New money to grow sales.", "why_relevant": "Fresh budget for pipeline.",
     "strength": 80},
    {"result": 99, "company": "Ghost Co", "signal_type": "funding", "title": "Invented", "strength": 90},
]}


def test_self_profile_is_created_and_cannot_be_deleted():
    client = TestClient(app)
    clients = client.get("/api/signals/clients").json()
    assert clients[0]["is_self"] is True and clients[0]["name"] == "RINGO"
    assert "hiring" in clients[0]["signal_types"]
    assert client.delete(f"/api/signals/clients/{clients[0]['id']}").status_code == 422

    created = client.post("/api/signals/clients", json={
        "name": "Acme Roofing Supply", "offer": "Roofing materials", "icp": "Roofing contractors",
        "signal_types": ["Funding", "jobs", "bogus"], "keywords": "roofers, contractors",
    })
    assert created.status_code == 201
    body = created.json()
    assert body["signal_types"] == ["funding", "hiring"]
    assert body["keywords"] == ["roofers", "contractors"]
    assert len(client.get("/api/signals/clients").json()) == 2
    assert client.post("/api/signals/clients", json={"name": "acme roofing supply"}).status_code == 422


def test_hunt_saves_only_grounded_signals_and_dedupes(scripted_ai, fake_web):
    prompts = scripted_ai([HUNT_PLAN, HUNT_EXTRACT, HUNT_PLAN, HUNT_EXTRACT])
    client = TestClient(app)
    first = client.post("/api/signals/hunt", json={"signal_types": ["hiring", "funding"], "location": "Austin"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["client"] == "RINGO"
    assert body["new"] == 2  # the invented result #99 is dropped
    companies = {s["company"] for s in body["signals"]}
    assert companies == {"Acme Cloud", "Beta Analytics"}
    hiring = next(s for s in body["signals"] if s["signal_type"] == "hiring")
    assert hiring["url"] == "https://jobs.lever.co/acmecloud/1" and hiring["strength"] == 88
    # hiring searches are restricted to job boards
    assert any(q[3] and "jobs.lever.co" in q[3] for q in fake_web)
    assert "RINGO" in prompts[1] and "Beta Analytics raises" in prompts[1]

    second = client.post("/api/signals/hunt", json={"signal_types": ["hiring", "funding"]}).json()
    assert second["new"] == 0 and second["duplicates"] == 2
    assert all(item.get("already_known") for item in second["signals"]) and len(second["signals"]) == 2

    listed = client.get("/api/signals").json()
    assert len(listed) == 2
    client.patch(f"/api/signals/{listed[0]['id']}", json={"status": "dismissed"})
    assert len(client.get("/api/signals").json()) == 1
    assert len(client.get("/api/signals?status=all").json()) == 2


def test_add_signals_to_campaign_creates_and_links_leads():
    with SessionLocal() as db:
        campaign = Campaign(name="SaaS Pipeline", industry="SaaS", location="United States", targeting={})
        db.add(campaign)
        db.flush()
        db.add(Lead(campaign_id=campaign.id, dedupe_key="domain:betaanalytics.com", company_name="Beta Analytics",
                    domain="betaanalytics.com", score=40, status="needs_review", phones=[], emails=[],
                    decision_makers=[], source_names=[], source_urls=[], validation_notes=[]))
        me = svc.ensure_self_profile(db)
        saved = svc.save_signals(db, me.id, [
            {"company": "Acme Cloud", "domain": "acmecloud.io", "signal_type": "hiring", "title": "Hiring SDRs",
             "url": "https://jobs.lever.co/acmecloud/1", "strength": 85, "why_relevant": "Needs pipeline"},
            {"company": "Beta Analytics", "domain": "betaanalytics.com", "signal_type": "funding",
             "title": "Raised $12M", "url": "https://news.example.com/beta", "strength": 80},
        ], found_by="test")
        ids = [s.id for s in saved]
        campaign_id = campaign.id

    response = TestClient(app).post("/api/signals/add-to-campaign", json={"signal_ids": ids, "campaign_id": campaign_id})
    assert response.status_code == 200
    assert response.json()["added"] == 1 and response.json()["linked"] == 1
    with SessionLocal() as db:
        acme = db.query(Lead).filter_by(company_name="Acme Cloud").one()
        assert acme.score == 85 and acme.source_names == ["RINGO Signals"] and acme.ai_fit_reason == "Needs pipeline"
        beta = db.query(Lead).filter_by(company_name="Beta Analytics").one()
        assert any("Raised $12M" in note for note in beta.validation_notes)
        assert {s.status for s in db.query(Signal).all()} == {"added"}


def test_check_company_combines_free_sources(monkeypatch, fake_web):
    monkeypatch.setattr(svc, "_dns_facts", lambda domain: {
        "email_provider": "Google Workspace", "spf": True, "dmarc": False, "dmarc_policy": None, "mx": ["aspmx.l.google.com"]})
    monkeypatch.setattr(svc, "fetch_text", lambda url, n=3000: ("Acme", '<script src="https://js.hs-scripts.com/1.js"></script><a href="/careers">'))
    monkeypatch.setattr(svc, "_job_board", lambda slugs, company=None: {
        "board": "Lever", "url": "https://jobs.lever.co/acmecloud",
        "jobs": [("Sales Development Representative", "u1"), ("Backend Engineer", "u2")]})
    monkeypatch.setattr(svc, "_sec_form_d", lambda company: None)

    result = svc.check_company("Acme Cloud", "https://www.acmecloud.io", include_news=False)
    kinds = {s["signal_type"]: s for s in result["signals"]}
    assert result["domain"] == "acmecloud.io"
    assert kinds["hiring"]["strength"] == 85 and "Sales Development Representative" in kinds["hiring"]["title"]
    assert "DMARC" in kinds["email_setup"]["title"]
    assert "HubSpot" in kinds["tech_stack"]["title"]
    assert result["facts"]["email_provider"] == "Google Workspace"
    assert result["signals"][0]["signal_type"] == "hiring"  # strongest first


def test_assistant_hunts_signals_and_proposes_adding_them(scripted_ai, fake_web):
    with SessionLocal() as db:
        campaign = Campaign(name="SaaS Pipeline", industry="SaaS", location="United States", targeting={})
        db.add(campaign)
        db.commit()
        campaign_id = campaign.id

    scripted_ai([
        {"reply": "", "calls": [{"tool": "find_signals", "args": {"client": "my company", "signal_types": ["hiring", "funding"]}}]},
        HUNT_PLAN,
        HUNT_EXTRACT,
        {"reply": "I found 2 signals: **Acme Cloud** is hiring SDRs and **Beta Analytics** raised $12M.", "calls": []},
    ])
    client = TestClient(app)
    response = client.post("/api/ai/assistant/chat", json={
        "messages": [{"role": "user", "content": "Find companies that need RINGO right now"}]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["lookups"][0]["tool"] == "find_signals" and body["lookups"][0]["status"] == "ok"
    assert "2 new" in body["lookups"][0]["label"]
    assert [s["company"] for s in body["signals"]] == ["Acme Cloud", "Beta Analytics"]
    ids = [s["id"] for s in body["signals"]]

    scripted_ai([
        {"reply": "Ready to add them.", "calls": [{"tool": "add_signals_to_campaign",
                                                  "args": {"signal_ids": ids, "campaign_id": "SaaS Pipeline"}}]},
    ])
    proposal = client.post("/api/ai/assistant/chat", json={
        "messages": [{"role": "user", "content": "Add them to SaaS Pipeline"}]}).json()
    action = proposal["actions"][0]
    assert action["tool"] == "add_signals_to_campaign" and action["args"]["campaign_id"] == campaign_id
    assert "Acme Cloud" in action["summary"]
    with SessionLocal() as db:
        assert db.query(Lead).count() == 0  # nothing happens before approval

    done = client.post("/api/ai/assistant/execute", json={"actions": [action]}).json()
    assert done["results"][0]["ok"] is True and "Added 2 new lead" in done["results"][0]["message"]


def test_assistant_web_search_and_client_creation(scripted_ai, fake_web):
    scripted_ai([
        {"reply": "", "calls": [{"tool": "web_search", "args": {"query": "Beta Analytics funding", "news": True}}]},
        {"reply": "Beta Analytics raised a $12M Series A on 18 Nov.",
         "calls": [{"tool": "create_client", "args": {"name": "CloudFix IT", "offer": "Managed IT", "icp": "Clinics",
                                                      "signal_types": ["expansion", "hiring"]}}]},
    ])
    client = TestClient(app)
    body = client.post("/api/ai/assistant/chat", json={
        "messages": [{"role": "user", "content": "Did Beta Analytics raise money? Also set up my client CloudFix IT"}]}).json()
    assert body["lookups"][0]["label"].startswith("Searched the web")
    assert body["actions"][0]["summary"].startswith("Create client profile “CloudFix IT”")
    with SessionLocal() as db:
        assert db.query(ClientProfile).filter_by(name="CloudFix IT").count() == 0
    result = client.post("/api/ai/assistant/execute", json={"actions": body["actions"]}).json()
    assert result["results"][0]["ok"] is True
    with SessionLocal() as db:
        saved = db.query(ClientProfile).filter_by(name="CloudFix IT").one()
        assert saved.signal_types == ["expansion", "hiring"]
