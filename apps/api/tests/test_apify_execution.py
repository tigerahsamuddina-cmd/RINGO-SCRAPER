from __future__ import annotations

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import (
    Campaign,
    CampaignApifyActor,
    CampaignApifyDatasetItem,
    CampaignApifyRunRequest,
    Lead,
)
from app.services.apify_execution import import_dataset_items, normalize_dataset_record, run_worker_once
from app.services.providers.apify import ApifyProvider


def _seed_completed_request(db):
    campaign = Campaign(name="Apify import QA", industry="HVAC", location="Austin, TX")
    db.add(campaign)
    db.flush()
    actor = CampaignApifyActor(
        campaign_id=campaign.id,
        actor_id="verified-publisher~business-list",
        title="Business list extractor",
        name="business-list",
        username="verified-publisher",
        actor_url="https://apify.com/verified-publisher/business-list",
        pricing_model="FREE",
        selected_by_email="owner@example.test",
    )
    db.add(actor)
    request = CampaignApifyRunRequest(
        campaign_id=campaign.id,
        actor_id=actor.actor_id,
        actor_title=actor.title,
        pricing_model="FREE",
        input_config={"search": "HVAC"},
        idempotency_key="test-import-request-0001",
        status="SUCCEEDED",
        requested_cost_cap_usd=2,
        reserved_cost_usd=0,
        requested_by_email="owner@example.test",
        approved_by_email="owner@example.test",
        apify_run_id="RunIdAbc12345",
    )
    db.add(request)
    db.commit()
    db.refresh(request)
    db.refresh(actor)
    return campaign, actor, request


def test_normalize_apify_dataset_requires_company_and_a_business_identifier():
    assert normalize_dataset_record({"name": "A person", "email": "person@example.com"}) is None
    normalized = normalize_dataset_record({
        "companyName": "Austin Cooling Company",
        "website": "https://www.austincooling.example/about",
        "email": "hello@austincooling.example",
        "phone": "+1 512 555 0182",
        "city": "Austin",
        "state": "Texas",
        "contact": {"name": "Jane Doe"},
        "contacts": [{"name": "Jane Doe", "title": "President", "email": "jane@austincooling.example"}],
    })
    assert normalized is not None
    assert normalized["company_name"] == "Austin Cooling Company"
    assert normalized["domain"] == "austincooling.example"
    assert normalized["emails"] == ["hello@austincooling.example"]
    assert normalized["phones"] == ["+1 512 555 0182"]
    assert normalized["decision_makers"][0]["name"] == "Jane Doe"


def test_dataset_import_is_idempotent_and_keeps_provenance_and_review_status():
    with SessionLocal() as db:
        campaign, actor, request = _seed_completed_request(db)
        first_item = {
            "companyName": "Austin Cooling Company",
            "website": "https://austincooling.example",
            "email": "hello@austincooling.example",
            "phone": "+1 512 555 0182",
            "city": "Austin",
            "state": "Texas",
            "contactName": "Jane Doe",
            "contactTitle": "President",
            "contactEmail": "jane@austincooling.example",
        }
        imported = import_dataset_items(db, request, actor, [first_item])
        assert imported == {"seen": 1, "inserted": 1, "updated": 0, "skipped": 0}

        lead = db.query(Lead).filter_by(campaign_id=campaign.id).one()
        assert lead.company_name == "Austin Cooling Company"
        assert lead.domain == "austincooling.example"
        assert "hello@austincooling.example" in lead.emails
        assert lead.decision_makers[0]["name"] == "Jane Doe"
        assert lead.status != "qualified"
        assert lead.source_names == ["Apify Actor: Business list extractor"]
        assert db.query(CampaignApifyDatasetItem).filter_by(run_request_id=request.id).count() == 1

        # Replaying the same provider payload does not duplicate the Lead or audit item.
        again = import_dataset_items(db, request, actor, [first_item])
        assert db.query(Lead).filter_by(campaign_id=campaign.id).count() == 1
        assert db.query(CampaignApifyDatasetItem).filter_by(run_request_id=request.id).count() == 1
        assert again["inserted"] == 0

        # A new source row for the same domain merges into the same company record.
        second_item = {
            "company_name": "Austin Cooling Company",
            "domain": "austincooling.example",
            "business_phone": "(512) 555-0199",
            "business_email": "sales@austincooling.example",
        }
        merged = import_dataset_items(db, request, actor, [second_item])
        assert merged == {"seen": 1, "inserted": 0, "updated": 1, "skipped": 0}
        lead = db.query(Lead).filter_by(campaign_id=campaign.id).one()
        assert "sales@austincooling.example" in lead.emails
        assert "(512) 555-0199" in lead.phones
        assert db.query(CampaignApifyDatasetItem).filter_by(run_request_id=request.id).count() == 2


def test_apify_worker_default_latch_never_dispatches_approved_requests(monkeypatch):
    class NoStartProvider:
        def start_actor(self, **kwargs):
            raise AssertionError("Actor start must not be called while the deployment latch is disabled.")

        def actor_run_info(self, run_id):
            raise AssertionError("No tracked runs exist in this test.")

    monkeypatch.setattr(settings, "apify_api_token", "test-token")
    monkeypatch.setattr(settings, "apify_execution_master_switch", False)
    result = run_worker_once(provider=NoStartProvider())
    assert result["enabled"] is False
    assert result["started"] is False
    assert result["reason"] == "Deployment execution latch is disabled."


def test_apify_provider_start_actor_sends_all_resource_and_cost_ceilings(monkeypatch):
    observed = {}

    class FakeResponse:
        status_code = 201

        def json(self):
            return {"data": {
                "id": "RunIdAbc12345",
                "actId": "verified-publisher~business-list",
                "status": "RUNNING",
                "defaultDatasetId": "DatasetAbc12345",
                "startedAt": "2026-11-22T20:00:00Z",
            }}

    class FakeClient:
        def __init__(self, **kwargs):
            observed["headers"] = kwargs.get("headers")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, params=None, json=None):
            observed.update({"url": url, "params": params, "json": json})
            return FakeResponse()

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", FakeClient)
    monkeypatch.setattr(settings, "apify_api_token", "fake-token")
    started = ApifyProvider().start_actor(
        actor_id="verified-publisher~business-list",
        input_config={"search": "Austin HVAC"},
        timeout_seconds=600,
        memory_mb=2048,
        max_items=250,
        max_total_charge_usd=3.5,
    )
    assert started["run_id"] == "RunIdAbc12345"
    assert started["status"] == "RUNNING"
    assert observed["headers"]["Authorization"] == "Bearer fake-token"
    assert observed["params"]["timeout"] == 600
    assert observed["params"]["memory"] == 2048
    assert observed["params"]["maxItems"] == 250
    assert observed["params"]["maxTotalChargeUsd"] == "3.500000"
    assert observed["params"]["restartOnError"] == "false"
    assert observed["params"]["waitForFinish"] == 0
    assert observed["json"] == {"search": "Austin HVAC"}
