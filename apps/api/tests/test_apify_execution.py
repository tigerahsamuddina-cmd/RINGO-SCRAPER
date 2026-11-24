from __future__ import annotations

from app.core.config import settings
from app.db.session import SessionLocal
from fastapi.testclient import TestClient
from app.main import app
from app.models import (
    Campaign,
    CampaignApifyActor,
    CampaignApifyDatasetItem,
    CampaignApifyExecutionPolicy,
    ApifyWorkerHeartbeat,
    CampaignApifyRunRequest,
    Lead,
)
from app.services.apify_execution import import_dataset_items, import_run_dataset, normalize_dataset_record, run_worker_once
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
        assert lead.status == "needs_review"
        assert lead.score < 75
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
    with SessionLocal() as db:
        heartbeat = db.get(ApifyWorkerHeartbeat, 1)
        assert heartbeat is not None
        assert heartbeat.execution_enabled is False
        assert heartbeat.api_token_configured is True
        assert heartbeat.last_result["reason"] == "Deployment execution latch is disabled."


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


def test_campaign_execution_gate_requires_deployment_switch_and_owner_confirmation(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "apify_execution_master_switch", False)
    with SessionLocal() as db:
        campaign, actor, _request = _seed_completed_request(db)
        policy = CampaignApifyExecutionPolicy(
            campaign_id=campaign.id,
            free_only=True,
            max_cost_usd=2,
            campaign_budget_usd=10,
            spent_to_date_usd=0,
            reserved_spend_usd=0,
            reserved_run_count=0,
            max_concurrent_runs=1,
            max_runtime_seconds=300,
            max_memory_mb=1024,
            max_result_items=50,
            allowed_actor_ids=[actor.actor_id],
            allowed_pricing_models=["FREE"],
            execution_enabled=False,
        )
        db.add(policy)
        db.commit()
        campaign_id = campaign.id

    with TestClient(app) as client:
        status = client.get(f"/api/campaigns/{campaign_id}/apify-execution")
        assert status.status_code == 200
        assert status.json()["deployment_master_switch"] is False
        assert status.json()["worker_dispatch_ready"] is False
        assert status.json()["worker_online"] is False

        wrong_phrase = client.post(
            f"/api/campaigns/{campaign_id}/apify-execution",
            json={
                "enabled": True,
                "confirmation": "yes",
                "note": "Enable the campaign run controls.",
            },
        )
        assert wrong_phrase.status_code == 422

        blocked = client.post(
            f"/api/campaigns/{campaign_id}/apify-execution",
            json={
                "enabled": True,
                "confirmation": "ENABLE RINGO APIFY EXECUTION",
                "note": "Enable the campaign run controls.",
            },
        )
        assert blocked.status_code == 409
        assert "deployment-level safety switch is OFF" in blocked.json()["detail"]

        # Even after the API-side gate and token are configured, no campaign
        # may be enabled until the separately deployed worker has checked in.
        monkeypatch.setattr(settings, "apify_execution_master_switch", True)
        monkeypatch.setattr(settings, "apify_api_token", "test-token")
        worker_missing = client.post(
            f"/api/campaigns/{campaign_id}/apify-execution",
            json={
                "enabled": True,
                "confirmation": "ENABLE RINGO APIFY EXECUTION",
                "note": "Enable the campaign run controls.",
            },
        )
        assert worker_missing.status_code == 409
        assert "dedicated Apify worker has no recent heartbeat" in worker_missing.json()["detail"]

    with SessionLocal() as db:
        policy = db.query(CampaignApifyExecutionPolicy).filter_by(campaign_id=campaign_id).one()
        assert policy.execution_enabled is False


def test_campaign_cannot_remove_actor_while_external_start_is_in_flight():
    with SessionLocal() as db:
        campaign = Campaign(name="Actor removal in-flight test", industry="HVAC", location="Austin, TX")
        db.add(campaign)
        db.flush()
        actor = CampaignApifyActor(
            campaign_id=campaign.id,
            actor_id="publisher~inflight-actor",
            title="In-flight Actor",
            name="inflight-actor",
            username="publisher",
            actor_url="https://apify.com/publisher/inflight-actor",
            pricing_model="FREE",
        )
        policy = CampaignApifyExecutionPolicy(
            campaign_id=campaign.id,
            free_only=True,
            max_cost_usd=2,
            campaign_budget_usd=10,
            spent_to_date_usd=0,
            reserved_spend_usd=2,
            reserved_run_count=1,
            max_concurrent_runs=1,
            max_runtime_seconds=300,
            max_memory_mb=1024,
            max_result_items=50,
            allowed_actor_ids=["publisher~inflight-actor"],
            allowed_pricing_models=["FREE"],
            execution_enabled=True,
        )
        request = CampaignApifyRunRequest(
            campaign_id=campaign.id,
            actor_id=actor.actor_id,
            actor_title=actor.title,
            pricing_model="FREE",
            input_config={},
            idempotency_key="inflight-start-unique-001",
            status="STARTING",
            requested_cost_cap_usd=2,
            reserved_cost_usd=2,
            requested_by_email="owner@example.test",
            approved_by_email="owner@example.test",
        )
        db.add_all([actor, policy, request])
        db.commit()
        campaign_id = campaign.id
        actor_id = actor.actor_id
        request_id = request.id

    with TestClient(app) as client:
        response = client.delete(
            f"/api/campaigns/{campaign_id}/apify-actors/{actor_id}"
        )
        assert response.status_code == 409

    with SessionLocal() as db:
        assert db.query(CampaignApifyActor).filter_by(
            campaign_id=campaign_id, actor_id=actor_id
        ).one_or_none() is not None
        request = db.get(CampaignApifyRunRequest, request_id)
        assert request.status == "STARTING"
        assert float(request.reserved_cost_usd) == 2


def test_dataset_import_paginates_with_bounded_pages_and_retries_safely(monkeypatch):
    import app.services.apify_execution as worker

    monkeypatch.setattr(worker, "APIFY_DATASET_PAGE_SIZE", 2)
    with SessionLocal() as db:
        campaign = Campaign(name="Paged Actor import", industry="HVAC", location="Austin, TX")
        db.add(campaign)
        db.flush()
        actor = CampaignApifyActor(
            campaign_id=campaign.id,
            actor_id="publisher~paged-actor",
            title="Paged Actor",
            name="paged-actor",
            username="publisher",
            actor_url="https://apify.com/publisher/paged-actor",
            pricing_model="FREE",
        )
        request = CampaignApifyRunRequest(
            campaign_id=campaign.id,
            actor_id=actor.actor_id,
            actor_title=actor.title,
            pricing_model="FREE",
            input_config={},
            idempotency_key="paged-import-request-unique-1",
            status="SUCCEEDED",
            requested_cost_cap_usd=2,
            reserved_cost_usd=0,
            requested_by_email="owner@example.test",
            approved_by_email="owner@example.test",
            apify_run_id="PagedRunId123456",
        )
        db.add_all([actor, request])
        db.commit()
        db.refresh(request)
        db.refresh(actor)

        source_items = [
            {
                "company_name": f"HVAC company {number}",
                "website": f"https://company-{number}.example",
                "email": f"info@company-{number}.example",
            }
            for number in range(3)
        ]

        class PagedProvider:
            def __init__(self):
                self.offsets = []

            def dataset_items(self, dataset_id, limit=250, offset=0):
                self.offsets.append((dataset_id, limit, offset))
                return source_items[offset:offset + limit]

        provider = PagedProvider()
        heartbeat_events = []
        result = import_run_dataset(
            db,
            request,
            actor,
            provider,
            "DatasetAbc12345",
            max_items=3,
            heartbeat_callback=lambda: heartbeat_events.append("page"),
        )
        assert result == {"seen": 3, "inserted": 3, "updated": 0, "skipped": 0}
        assert [call[2] for call in provider.offsets] == [0, 2]
        assert heartbeat_events == ["page", "page"]
        assert db.query(Lead).filter_by(campaign_id=campaign.id).count() == 3

        # Re-running pagination with the same source payload creates no new leads.
        replay = import_run_dataset(
            db, request, actor, provider, "DatasetAbc12345", max_items=3
        )
        assert replay["inserted"] == 0
        assert db.query(Lead).filter_by(campaign_id=campaign.id).count() == 3
