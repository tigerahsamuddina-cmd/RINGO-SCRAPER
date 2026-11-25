"""RINGO AI assistant: lookups run automatically, changes need approval."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, DiscoveryJob, Lead
from app.services import ai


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
            prompts.append(payload["messages"][1]["content"])
            return _chat(queue.pop(0))

        ai.set_transport(transport)
        return prompts

    yield install
    ai.set_transport(None)


def _seed() -> tuple[int, list[int]]:
    with SessionLocal() as db:
        campaign = Campaign(name="Austin Plumbers", industry="Plumbing", location="Austin, TX", targeting={})
        db.add(campaign)
        db.flush()
        ids = []
        for index, (name, status, score) in enumerate([
            ("Lone Star Plumbing", "no_website_listed", 88),
            ("Capitol Pipes", "has_website", 72),
            ("Barton Drain Co", "broken_website", 65),
        ]):
            lead = Lead(
                campaign_id=campaign.id, dedupe_key=f"as{index}-{campaign.id}", company_name=name,
                city="Austin", region="TX", website_status=status, score=score, status="needs_review",
                phones=["+1 512 555 0100"] if index == 0 else [], emails=[], decision_makers=[],
                source_names=[], source_urls=[], validation_notes=[],
            )
            db.add(lead)
            db.flush()
            ids.append(lead.id)
        db.commit()
        return campaign.id, ids


def test_lookup_runs_then_answers_with_lead_cards(scripted_ai):
    campaign_id, ids = _seed()
    prompts = scripted_ai([
        {"reply": "", "calls": [{"tool": "search_leads", "args": {"campaign_id": campaign_id, "website": "issues"}}]},
        {"reply": "Two leads have website problems: **Lone Star Plumbing** and **Barton Drain Co**.", "calls": []},
    ])
    response = TestClient(app).post("/api/ai/assistant/chat", json={
        "messages": [{"role": "user", "content": "Which plumbers have website problems?"}],
        "campaign_id": campaign_id,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Lone Star Plumbing" in body["reply"]
    assert body["actions"] == []
    assert body["lookups"][0]["label"] == "Searched leads · 2 match(es)"
    assert {lead["company"] for lead in body["leads"]} == {"Lone Star Plumbing", "Barton Drain Co"}
    # The second prompt carries the real lookup result and the open-campaign context.
    assert "Barton Drain Co" in prompts[1] and "LOOKUP RESULTS" in prompts[1]


def test_write_actions_are_only_proposed_until_approved(scripted_ai, monkeypatch):
    started: list[int] = []
    monkeypatch.setattr("app.api.routes.campaigns.run_discovery_job", lambda job_id, *a, **k: started.append(job_id))
    scripted_ai([{
        "reply": "I prepared a Phoenix dentists campaign and a discovery run. Approve to start.",
        "calls": [
            {"tool": "create_campaign", "args": {
                "name": "Phoenix Dentists", "industry": "Dentists", "location": "Phoenix, AZ",
                "targeting": {"cities": ["Phoenix", "Mesa", "Phoenix"], "states": ["az"], "decision_maker_titles": ["Owner", "Practice Manager"]},
            }},
            {"tool": "start_discovery", "args": {"campaign_id": "new", "limit": 999, "providers": ["Geoapify", "OpenStreetMap / Overpass"]}},
            {"tool": "open_view", "args": {"view": "pipeline"}},
        ],
    }])
    client = TestClient(app)
    with SessionLocal() as db:
        before = db.query(Campaign).count()

    body = client.post("/api/ai/assistant/chat", json={"messages": [{"role": "user", "content": "Build a campaign for dentists in Phoenix and find them"}]}).json()
    assert [a["tool"] for a in body["actions"]] == ["create_campaign", "start_discovery"]
    assert body["actions"][0]["summary"].startswith("Create campaign “Phoenix Dentists” · Dentists · Phoenix, AZ · 2 cities")
    assert "up to 200 companies for the new campaign via OpenStreetMap / Overpass" in body["actions"][1]["summary"]
    assert body["client_actions"] == [{"tool": "open_view", "view": "pipeline"}]
    with SessionLocal() as db:
        assert db.query(Campaign).count() == before  # nothing saved yet

    result = client.post("/api/ai/assistant/execute", json={"actions": body["actions"]}).json()
    assert [r["ok"] for r in result["results"]] == [True, True], result
    new_id = result["created_campaign_id"]
    with SessionLocal() as db:
        campaign = db.get(Campaign, new_id)
        assert campaign.targeting["cities"] == ["Phoenix", "Mesa"]
        assert campaign.targeting["states"] == ["AZ"]
        job = db.query(DiscoveryJob).filter_by(campaign_id=new_id).one()
        assert job.requested_limit == 200
    assert started == [job.id]


def test_move_leads_and_invalid_targets(scripted_ai):
    campaign_id, ids = _seed()
    scripted_ai([{
        "reply": "Ready to move them.",
        "calls": [
            {"tool": "move_leads", "args": {"lead_ids": ids[:2], "stage": "contacted", "note": "Emailed"}},
            {"tool": "update_campaign", "args": {"campaign_id": 987654, "name": "Nope"}},
            {"tool": "delete_everything", "args": {}},
        ],
    }])
    client = TestClient(app)
    body = client.post("/api/ai/assistant/chat", json={"messages": [{"role": "user", "content": "mark the top two as contacted"}]}).json()
    assert len(body["actions"]) == 1
    assert body["actions"][0]["summary"] == "Move 2 lead(s) to Contacted: Lone Star Plumbing, Capitol Pipes"
    assert "Campaign 987654 does not exist" in body["reply"]

    result = client.post("/api/ai/assistant/execute", json={"actions": body["actions"]}).json()
    assert result["results"][0]["ok"] and result["results"][0]["message"] == "Moved 2 lead(s) to Contacted."
    with SessionLocal() as db:
        assert db.get(Lead, ids[0]).outreach_stage == "contacted"
        assert db.get(Lead, ids[0]).outreach_note == "Emailed"
        assert db.get(Lead, ids[2]).outreach_stage == "new"

    unknown = client.post("/api/ai/assistant/execute", json={"actions": [{"tool": "delete_campaign", "args": {"campaign_id": campaign_id}}]}).json()
    assert unknown["results"][0]["ok"] is False


def test_assistant_requires_ai_key(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    response = TestClient(app).post("/api/ai/assistant/chat", json={"messages": [{"role": "user", "content": "hello"}]})
    assert response.status_code == 503


def test_campaign_can_be_referenced_as_this_or_by_name(scripted_ai):
    campaign_id, _ = _seed()
    scripted_ai([
        {"reply": "", "calls": [
            {"tool": "search_leads", "args": {"campaign_id": "this campaign", "has_phone": True}},
            {"tool": "campaign_details", "args": {"campaign_id": "Austin Plumbers"}},
        ]},
        {"reply": "Lone Star Plumbing is the only one with a phone.", "calls": []},
    ])
    body = TestClient(app).post("/api/ai/assistant/chat", json={
        "messages": [{"role": "user", "content": "who has a phone number?"}], "campaign_id": campaign_id,
    }).json()
    assert [lookup["status"] for lookup in body["lookups"]] == ["ok", "ok"]
    assert body["lookups"][0]["label"] == "Searched leads · 1 match(es)"
