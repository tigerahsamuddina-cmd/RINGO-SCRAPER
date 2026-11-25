"""Outreach pipeline, campaign insights, AI usage meter and AI campaign drafts."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead
from app.services import ai


def _seed() -> tuple[int, list[int]]:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        campaign = Campaign(name="Dallas HVAC", industry="HVAC", location="Dallas, TX", targeting={})
        db.add(campaign)
        db.flush()
        ids = []
        for index, (city, status, days_ago) in enumerate([
            ("Dallas", "broken_website", 0),
            ("Dallas", "has_website", 1),
            ("Plano", "no_website_listed", 3),
            (None, "not_checked", 40),
        ]):
            lead = Lead(
                campaign_id=campaign.id, dedupe_key=f"k{index}", company_name=f"Company {index}",
                website=None, city=city, region="TX" if city else None, website_status=status,
                phones=[], emails=[], decision_makers=[], source_names=[], source_urls=[],
                validation_notes=[], score=50, status="needs_review",
                created_at=now - timedelta(days=days_ago),
            )
            db.add(lead)
            db.flush()
            ids.append(lead.id)
        db.commit()
        return campaign.id, ids


def test_outreach_stage_update_and_insights():
    campaign_id, ids = _seed()
    client = TestClient(app)

    leads = client.get(f"/api/campaigns/{campaign_id}/leads").json()
    assert {lead["outreach_stage"] for lead in leads} == {"new"}

    response = client.patch(
        f"/api/campaigns/{campaign_id}/leads/{ids[0]}/outreach",
        json={"stage": "contacted", "note": "  Called the owner  "},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outreach_stage"] == "contacted"
    assert body["outreach_note"] == "Called the owner"
    assert body["outreach_updated_at"]

    client.patch(f"/api/campaigns/{campaign_id}/leads/{ids[1]}/outreach", json={"stage": "replied"})

    insights = client.get(f"/api/campaigns/{campaign_id}/insights").json()
    assert insights["total"] == 4
    assert insights["pipeline"]["contacted"] == 1 and insights["pipeline"]["replied"] == 1
    assert insights["pipeline"]["new"] == 2
    assert insights["contacted"] == 2 and insights["replied"] == 1
    assert insights["reply_rate"] == 50.0
    assert insights["top_cities"][0] == {"label": "Dallas, TX", "count": 2}
    assert insights["website_issues"] == 2
    assert insights["added_today"] == 1
    assert len(insights["momentum"]["current"]) == 30
    assert sum(insights["momentum"]["current"]) == 3
    assert sum(insights["momentum"]["previous"]) == 1


def test_outreach_rejects_unknown_stage_and_wrong_campaign():
    campaign_id, ids = _seed()
    client = TestClient(app)
    bad = client.patch(f"/api/campaigns/{campaign_id}/leads/{ids[0]}/outreach", json={"stage": "maybe"})
    assert bad.status_code == 422
    missing = client.patch(f"/api/campaigns/{campaign_id + 999}/leads/{ids[0]}/outreach", json={"stage": "won"})
    assert missing.status_code == 404


def test_migration_adds_outreach_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from app.db.migrations import _add_lead_outreach_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE leads (id INTEGER PRIMARY KEY, company_name TEXT)"))
        connection.execute(text("INSERT INTO leads (company_name) VALUES ('Old Co')"))
    _add_lead_outreach_columns(engine)
    _add_lead_outreach_columns(engine)  # idempotent

    columns = {column["name"] for column in inspect(engine).get_columns("leads")}
    assert {"outreach_stage", "outreach_note", "outreach_updated_at"} <= columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT outreach_stage FROM leads")).scalar() == "new"


def _chat(content: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": json.dumps(content)}}]},
        request=httpx.Request("POST", "https://ai.test/chat/completions"),
    )


@pytest.fixture
def groq_enabled(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-groq")
    monkeypatch.setattr(settings, "ai_models", "groq:openai/gpt-oss-120b")
    monkeypatch.setattr(settings, "ai_min_interval_seconds", 0)
    ai.reset_ai_state()
    yield
    ai.set_transport(None)


def test_ai_campaign_draft_and_usage_meter(groq_enabled):
    ai.set_transport(lambda url, headers, payload, timeout: _chat({
        "name": "Houston Roofing Contractors",
        "industry": "Roofing",
        "location": "Houston, TX",
        "description": "Residential roofers in Houston with slow websites.",
        "country": "United States",
        "states": ["tx"],
        "cities": ["Houston", "Houston"],
        "keywords": ["roofing", "roof repair"],
        "excluded_keywords": [],
        "decision_maker_titles": ["Owner", "President"],
        "require_website": True,
        "website_focus": "weak_website",
    }))
    client = TestClient(app)

    response = client.post("/api/ai/campaign-draft", json={"prompt": "Roofing companies in Houston with slow websites"})
    assert response.status_code == 200, response.text
    draft = response.json()["draft"]
    assert draft["name"] == "Houston Roofing Contractors"
    assert draft["industry"] == "Roofing"
    assert draft["website_focus"] == "weak_website"
    assert draft["targeting"]["states"] == ["TX"]
    assert draft["targeting"]["cities"] == ["Houston"]
    assert draft["targeting"]["require_website"] is True

    status = client.get("/api/ai/status").json()
    groq = next(item for item in status["usage_today"] if item["provider"] == "groq")
    assert groq["requests"] == 1
    assert groq["daily_limit"] == 1000


def test_ai_campaign_draft_without_key_is_503(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    response = TestClient(app).post("/api/ai/campaign-draft", json={"prompt": "Dentists in Phoenix"})
    assert response.status_code == 503
    assert "GROQ_API_KEY" in response.json()["detail"]


def test_campaign_list_includes_lead_counts():
    campaign_id, _ = _seed()
    campaigns = TestClient(app).get("/api/campaigns").json()
    assert next(item for item in campaigns if item["id"] == campaign_id)["lead_count"] == 4
