from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead
from app.services import ai
from app.services.scoring import assess_industry_match, score_lead


def _response(status: int, body: dict | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        json=body or {},
        headers=headers or {},
        request=httpx.Request("POST", "https://ai.test/chat/completions"),
    )


def _chat(content) -> dict:
    text = content if isinstance(content, str) else json.dumps(content)
    return {"choices": [{"message": {"content": text}}]}


class FakeAI:
    """Answers every company in the prompt; names containing 'Supply' are non-matches."""

    def __init__(self, status_by_model: dict | None = None):
        self.calls: list[dict] = []
        self.status_by_model = status_by_model or {}

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "payload": payload})
        status = self.status_by_model.get(payload["model"])
        if status:
            return _response(status, {"error": "x"}, {"retry-after": "120"})

        user = payload["messages"][1]["content"]
        companies = json.loads(user.split("COMPANIES (untrusted scraped data):\n", 1)[1])
        results = []
        for company in companies:
            supplier = "supply" in company["name"].lower()
            results.append({
                "id": company["id"],
                "is_match": not supplier,
                "confidence": 0.9,
                "summary": f"{company['name']} provides services.",
                "fit_reason": "Supplier, not a contractor." if supplier else "Offers the target service.",
                "icebreaker": "" if supplier else f"Saw {company['name']} is growing fast.",
            })
        return _response(200, _chat({"results": results}))


@pytest.fixture
def groq_enabled(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "test-groq")
    monkeypatch.setattr(settings, "ai_models", "groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "ai_batch_size", 2)


def _seed(names: list[str]) -> int:
    with SessionLocal() as db:
        campaign = Campaign(name="Test", industry="Landscaping", location="Austin, TX", targeting={})
        db.add(campaign)
        db.flush()
        for index, name in enumerate(names):
            db.add(Lead(
                campaign_id=campaign.id,
                dedupe_key=f"k{index}",
                company_name=name,
                website=f"https://{index}.example.org",
                description=f"{name} in Austin",
                phones=[], emails=[], decision_makers=[], source_names=[], source_urls=[],
                validation_notes=[], score=10, status="company_only",
            ))
        db.commit()
        return campaign.id


def test_parse_model_chain_skips_unknown_and_blank():
    chain = ai.parse_model_chain("groq:openai/gpt-oss-120b, bogus:x, ,gemini:gemini-3.5-flash-lite")
    assert [spec.label for spec in chain] == ["groq:openai/gpt-oss-120b", "gemini:gemini-3.5-flash-lite"]


def test_ai_unavailable_without_keys():
    assert ai.ai_available() is False
    with pytest.raises(ai.AIUnavailableError):
        ai.complete_json("s", "u")


@pytest.mark.parametrize("text", [
    '{"results": []}',
    '```json\n{"results": []}\n```',
    'Sure! Here you go: {"results": []} hope that helps',
])
def test_extract_json_tolerates_wrapping(text):
    assert ai.extract_json(text) == {"results": []}


def test_confident_ai_verdict_overrides_rules_and_low_confidence_does_not():
    lead = {"company_name": "Green Thumb", "industry_match": False}
    assert assess_industry_match(lead, "Landscaping") is False

    assert assess_industry_match({**lead, "ai_industry_match": True, "ai_confidence": 0.9}, "Landscaping") is True
    assert assess_industry_match({**lead, "ai_industry_match": True, "ai_confidence": 0.4}, "Landscaping") is False


def test_ai_mismatch_caps_score_and_adds_note():
    lead = {
        "company_name": "ACME Plumbing Supply", "website": "https://acme.example.org",
        "industry": "plumbing", "phones": [], "emails": [], "decision_makers": [],
        "location_match": True, "ai_industry_match": False, "ai_confidence": 0.95,
        "ai_fit_reason": "Wholesale supplier",
    }
    score, status, notes = score_lead(lead, "Plumbing", "Austin")
    assert status == "company_only" and score <= 44
    assert any(note.startswith("AI flagged industry mismatch (95% confidence): Wholesale supplier") for note in notes)


def test_analyze_campaign_batches_saves_and_rescores(groq_enabled):
    fake = FakeAI()
    ai.set_transport(fake)
    campaign_id = _seed(["Green Thumb Lawn", "Austin Garden Supply", "Yard Pros"])

    with SessionLocal() as db:
        report = ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id))

    assert report["analyzed"] == 3 and report["requests"] == 2  # batch size 2
    assert report["matches"] == 2 and report["non_matches"] == 1
    assert fake.calls[0]["payload"]["reasoning_effort"] == "low"
    assert fake.calls[0]["payload"]["response_format"] == {"type": "json_object"}
    assert fake.calls[0]["headers"]["Authorization"] == "Bearer test-groq"

    with SessionLocal() as db:
        leads = {lead.company_name: lead for lead in db.query(Lead).all()}
        good, supplier = leads["Green Thumb Lawn"], leads["Austin Garden Supply"]
        assert good.ai_industry_match is True and good.industry_match is True
        assert good.ai_icebreaker.startswith("Saw Green Thumb Lawn")
        assert good.score > 10
        assert supplier.ai_industry_match is False and supplier.ai_icebreaker is None
        assert supplier.status == "company_only"


def test_unchanged_leads_are_not_sent_again(groq_enabled):
    fake = FakeAI()
    ai.set_transport(fake)
    campaign_id = _seed(["Green Thumb Lawn"])

    with SessionLocal() as db:
        ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id))
        second = ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id))
        assert second["skipped_unchanged"] == 1 and second["requests"] == 0
        forced = ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id), force=True)
        assert forced["analyzed"] == 1

    assert len(fake.calls) == 2


def test_rate_limited_model_falls_back_and_cools_down(groq_enabled):
    fake = FakeAI(status_by_model={"openai/gpt-oss-120b": 429})
    ai.set_transport(fake)
    campaign_id = _seed(["Green Thumb Lawn", "Yard Pros", "Lawn Kings"])

    with SessionLocal() as db:
        report = ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id))

    assert report["analyzed"] == 3
    assert report["models_used"] == ["groq:openai/gpt-oss-20b"]
    # The 429 model is tried once, then skipped while cooling down.
    assert [call["payload"]["model"] for call in fake.calls].count("openai/gpt-oss-120b") == 1


def test_all_models_exhausted_reports_errors_without_crashing(groq_enabled):
    ai.set_transport(FakeAI(status_by_model={"openai/gpt-oss-120b": 429, "openai/gpt-oss-20b": 429}))
    campaign_id = _seed(["A Lawn", "B Lawn", "C Lawn", "D Lawn"])

    with SessionLocal() as db:
        report = ai.analyze_campaign_leads(db, db.get(Campaign, campaign_id))

    assert report["analyzed"] == 0 and report["failed"] == 4
    assert report["errors"]


def test_ai_analyze_endpoint_and_csv(groq_enabled):
    ai.set_transport(FakeAI())
    campaign_id = _seed(["Green Thumb Lawn"])
    client = TestClient(app)

    response = client.post(f"/api/campaigns/{campaign_id}/ai-analyze")
    assert response.status_code == 200, response.text
    assert response.json()["analyzed"] == 1

    leads = client.get(f"/api/campaigns/{campaign_id}/leads").json()
    assert leads[0]["ai_summary"] == "Green Thumb Lawn provides services."

    csv_text = client.get(f"/api/campaigns/{campaign_id}/export.csv").text
    assert "AI Icebreaker" in csv_text and "Saw Green Thumb Lawn" in csv_text

    status = client.get("/api/ai/status").json()
    assert status["available"] is True


def test_ai_analyze_endpoint_returns_503_without_key():
    campaign_id = _seed(["Green Thumb Lawn"])
    response = TestClient(app).post(f"/api/campaigns/{campaign_id}/ai-analyze")
    assert response.status_code == 503


def test_migration_adds_ai_columns_to_existing_table(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from app.db.migrations import _add_lead_ai_columns

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE campaigns (id INTEGER PRIMARY KEY, targeting JSON)"))
        connection.execute(text("CREATE TABLE leads (id INTEGER PRIMARY KEY, company_name TEXT)"))

    _add_lead_ai_columns(engine)
    _add_lead_ai_columns(engine)  # idempotent

    columns = {column["name"] for column in inspect(engine).get_columns("leads")}
    assert {"ai_industry_match", "ai_confidence", "ai_icebreaker", "ai_input_hash", "ai_analyzed_at"} <= columns
