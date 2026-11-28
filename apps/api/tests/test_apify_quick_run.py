from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import (
    ApifyWorkerHeartbeat,
    Campaign,
    CampaignApifyActor,
    CampaignApifyExecutionPolicy,
    CampaignApifyRunRequest,
    CampaignApifySpendLedger,
)
from app.services import apify_execution
from app.services.apify_execution import run_worker_once


def _seed(pricing="PRICE_PER_DATASET_ITEM", heartbeat=True):
    with SessionLocal() as db:
        campaign = Campaign(name="Quick run QA", industry="Dental", location="Austin, TX")
        db.add(campaign)
        db.flush()
        db.add(CampaignApifyActor(
            campaign_id=campaign.id,
            actor_id="compass~crawler-google-places",
            title="Google Maps Scraper",
            name="crawler-google-places",
            username="compass",
            actor_url="https://apify.com/compass/crawler-google-places",
            pricing_model=pricing,
            selected_by_email="owner@example.test",
            input_schema={"type": "object", "properties": {"searchStringsArray": {"type": "array"}, "maxCrawledPlacesPerSearch": {"type": "integer"}}, "required": ["searchStringsArray"]},
            input_schema_fetched_at=datetime.now(timezone.utc).isoformat(),
        ))
        if heartbeat:
            db.add(ApifyWorkerHeartbeat(id=1, last_seen_at=datetime.now(timezone.utc), execution_enabled=True, api_token_configured=True, last_result={}))
        db.commit()
        return campaign.id


def _gates(monkeypatch, on=True):
    monkeypatch.setattr(settings, "apify_api_token", "apify_api_test" if on else "")
    monkeypatch.setattr(settings, "apify_execution_master_switch", on)


def _body(**kw):
    body = {
        "input_config": {"searchStringsArray": ["dentist austin"], "maxCrawledPlacesPerSearch": 50},
        "max_cost_usd": 1.5,
        "max_result_items": 50,
        "campaign_budget_usd": 10,
        "idempotency_key": uuid.uuid4().hex,
    }
    body.update(kw)
    return body


URL = "/api/campaigns/{}/apify-actors/compass~crawler-google-places/run"


def test_quick_run_queues_approved_request_and_reserves_cap(monkeypatch):
    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        body = _body()
        res = client.post(URL.format(cid), json=body)
        assert res.status_code == 201, res.text
        data = res.json()
        assert data["status"] == "APPROVED_STAGED"
        assert data["reserved_cost_usd"] == 1.5
        ready = client.get(f"/api/campaigns/{cid}/apify-ready").json()
        assert ready["ready"] is True and ready["budget_left_usd"] == 8.5 and ready["active_runs"] == 1
        # same key is idempotent
        again = client.post(URL.format(cid), json=_body(idempotency_key=body["idempotency_key"]))
        assert again.json()["id"] == data["id"]
        # concurrency 1: a second run is refused while the first is active
        second = client.post(URL.format(cid), json=_body())
        assert second.status_code == 409 and "still active" in second.json()["detail"]
    with SessionLocal() as db:
        policy = db.query(CampaignApifyExecutionPolicy).filter_by(campaign_id=cid).one()
        assert policy.execution_enabled is True
        assert policy.free_only is False
        assert "compass~crawler-google-places" in policy.allowed_actor_ids
        assert "PRICE_PER_DATASET_ITEM" in policy.allowed_pricing_models
        assert policy.max_result_items == 50 and policy.campaign_budget_usd == 10
        assert db.query(CampaignApifySpendLedger).filter_by(campaign_id=cid, entry_type="RESERVE").count() == 1


def test_quick_run_is_dispatched_by_worker_with_limits(monkeypatch):
    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        rid = client.post(URL.format(cid), json=_body()).json()["id"]
    calls = {}

    class FakeProvider:
        def actor_run_info(self, run_id):
            return {"actor_id": "compass~crawler-google-places", "status": "RUNNING", "started_at": datetime.now(timezone.utc).isoformat()}

        def start_actor(self, **kw):
            calls.update(kw)
            return {"run_id": "RunQuick123456", "actor_id": kw["actor_id"]}

    result = run_worker_once(provider=FakeProvider())
    assert result["started"] is True
    assert calls["max_total_charge_usd"] == 1.5 and calls["max_items"] == 50
    assert calls["memory_mb"] == 4096  # browser scrapers need 4 GB; 1 GB starves them
    assert calls["input_config"]["searchStringsArray"] == ["dentist austin"]
    with SessionLocal() as db:
        assert db.get(CampaignApifyRunRequest, rid).status == "RUNNING"


def test_quick_run_blocks_with_plain_reasons(monkeypatch):
    cid = _seed(heartbeat=False)
    with TestClient(app) as client:
        _gates(monkeypatch, on=False)
        r = client.post(URL.format(cid), json=_body())
        assert r.status_code == 409 and "APIFY_API_TOKEN" in r.json()["detail"]
        monkeypatch.setattr(settings, "apify_api_token", "apify_api_test")
        r = client.post(URL.format(cid), json=_body())
        assert r.status_code == 409 and "APIFY_EXECUTION_MASTER_SWITCH" in r.json()["detail"]
        monkeypatch.setattr(settings, "apify_execution_master_switch", True)
        r = client.post(URL.format(cid), json=_body())
        assert r.status_code == 409 and "worker is not running" in r.json()["detail"]
        assert client.get(f"/api/campaigns/{cid}/apify-ready").json()["ready"] is False


def test_quick_run_budget_and_input_validation(monkeypatch):
    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        r = client.post(URL.format(cid), json=_body(campaign_budget_usd=None))
        assert r.status_code == 409 and "budget" in r.json()["detail"]
        r = client.post(URL.format(cid), json=_body(campaign_budget_usd=1, max_cost_usd=2))
        assert r.status_code == 422
        r = client.post(URL.format(cid), json=_body(input_config={"maxCrawledPlacesPerSearch": 5}))
        assert r.status_code == 422
        assert client.post(URL.format(cid), json=_body(max_cost_usd=0)).status_code == 422


def test_rental_actors_are_refused(monkeypatch):
    _gates(monkeypatch)
    cid = _seed(pricing="FLAT_PRICE_PER_MONTH")
    with TestClient(app) as client:
        r = client.post(URL.format(cid), json=_body())
        assert r.status_code == 422 and "rent" in r.json()["detail"].lower()


def test_embedded_worker_respects_setting(monkeypatch):
    monkeypatch.setattr(settings, "apify_worker_in_api", False)
    monkeypatch.setattr(settings, "apify_api_token", "x")
    assert apify_execution.start_embedded_worker() is False
    monkeypatch.setattr(settings, "apify_worker_in_api", True)
    monkeypatch.setattr(settings, "apify_api_token", "")
    assert apify_execution.start_embedded_worker() is False


def test_google_maps_style_records_become_leads():
    from app.services.apify_execution import normalize_dataset_record

    place = {
        "title": "Austin Smile Studio", "categoryName": "Dentist", "street": "100 Congress Ave",
        "city": "Austin", "state": "Texas", "countryCode": "US", "website": "https://austinsmile.com/",
        "phone": "(512) 555-0101", "placeId": "abc", "totalScore": 4.8,
        "url": "https://www.google.com/maps/place/?q=place_id:abc",
    }
    lead = normalize_dataset_record(place)
    assert lead["company_name"] == "Austin Smile Studio"
    assert lead["domain"] == "austinsmile.com"
    assert lead["industry"] == "Dentist" and lead["address"] == "100 Congress Ave" and lead["country"] == "US"
    assert "https://www.google.com/maps/place/?q=place_id:abc" in lead["source_urls"]

    no_site = normalize_dataset_record({"title": "Phone Only Dental", "categoryName": "Dentist",
                                        "phoneUnformatted": "+15125550199", "placeId": "x",
                                        "url": "https://www.google.com/maps/place/x"})
    assert no_site["company_name"] == "Phone Only Dental"
    assert no_site["domain"] is None and no_site["website"] is None

    # A person's job title must never be used as a company name, and a Maps link is not a website.
    assert normalize_dataset_record({"title": "CEO", "fullName": "Jane Doe", "website": "https://x.com"}) is None
    assert normalize_dataset_record({"name": "Maps only", "url": "https://maps.google.com/?cid=1"}) is None


def test_bad_apify_token_never_looks_like_an_expired_ringo_session(monkeypatch):
    """A rejected Apify token must not return 401/403: the web app signs the user out on 401."""
    import httpx

    monkeypatch.setattr(settings, "apify_api_token", "apify_api_short")
    real = httpx.Client

    def unauthorized_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(401, request=request))
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", unauthorized_client)
    with TestClient(app) as client:
        for res in (
            client.get("/api/integrations/apify/usage"),
            client.post("/api/integrations/apify/connection"),
        ):
            assert res.status_code == 502, res.text
            assert "APIFY_API_TOKEN" in res.json()["detail"]
            assert "apify_api_short" not in res.text


def test_full_permission_actor_refusal_explains_one_time_approval(monkeypatch):
    import httpx
    from app.services.providers.apify import ApifyProvider, ApifyProviderError

    monkeypatch.setattr(settings, "apify_api_token", "apify_api_test_token_value")
    body = {"error": {
        "type": "full-permission-actor-not-approved",
        "message": "This Actor requires full access to your account.",
        "data": {"approvalUrl": "https://console.apify.com/actors/Uk8ZlE4NVYccUvpHw?approvePermissions=true"},
    }}
    real = httpx.Client

    def refusing_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(403, json=body, request=request))
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", refusing_client)
    try:
        ApifyProvider().start_actor(
            actor_id="Uk8ZlE4NVYccUvpHw", input_config={}, timeout_seconds=300,
            memory_mb=1024, max_items=10, max_total_charge_usd=1.0,
        )
        assert False, "403 must raise"
    except ApifyProviderError as exc:
        assert exc.status_code == 403
        assert "approve it once" in str(exc)
        assert "https://console.apify.com/actors/Uk8ZlE4NVYccUvpHw?approvePermissions=true" in str(exc)
        assert "apify_api_test_token_value" not in str(exc)


def test_failed_run_keeps_apifys_reason(monkeypatch):
    from datetime import timedelta

    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        rid = client.post(URL.format(cid), json=_body()).json()["id"]
    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()

    class StartProvider:
        def actor_run_info(self, run_id):
            return {"actor_id": "compass~crawler-google-places", "status": "RUNNING", "started_at": long_ago}

        def start_actor(self, **kw):
            return {"run_id": "RunFail1234567", "actor_id": kw["actor_id"]}

    class FailedProvider(StartProvider):
        def actor_run_info(self, run_id):
            return {
                "run_id": run_id, "actor_id": "compass~crawler-google-places", "status": "FAILED",
                "status_message": "Could not find user provided task: RECEVA AI.",
                "started_at": long_ago, "finished_at": long_ago, "usage_total_usd": 0.0001, "dataset_id": None,
            }

        def abort_actor_run(self, run_id):
            return {"status": "ABORTED"}

    run_worker_once(provider=StartProvider())
    run_worker_once(provider=FailedProvider())
    with SessionLocal() as db:
        record = db.get(CampaignApifyRunRequest, rid)
        assert record.status == "FAILED"
        assert record.approval_note == "Apify says: Could not find user provided task: RECEVA AI."


def test_saving_limits_is_refused_while_a_run_is_active(monkeypatch):
    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        client.post(URL.format(cid), json=_body(memory_mb=2048))

        class StartProvider:
            def actor_run_info(self, run_id):
                return {"actor_id": "compass~crawler-google-places", "status": "RUNNING", "started_at": datetime.now(timezone.utc).isoformat()}

            def start_actor(self, **kw):
                assert kw["memory_mb"] == 2048
                return {"run_id": "RunGuard123456", "actor_id": kw["actor_id"]}

        run_worker_once(provider=StartProvider())
        policy = client.get(f"/api/campaigns/{cid}/apify-execution-policy").json()
        payload = {key: policy[key] for key in (
            "free_only", "max_cost_usd", "campaign_budget_usd", "max_concurrent_runs", "max_runtime_seconds",
            "max_memory_mb", "max_result_items", "allowed_actor_ids", "allowed_pricing_models",
        )}
        res = client.put(f"/api/campaigns/{cid}/apify-execution-policy", json=payload)
        assert res.status_code == 409 and "running" in res.json()["detail"]
    with SessionLocal() as db:
        assert db.query(CampaignApifyExecutionPolicy).filter_by(campaign_id=cid).one().execution_enabled is True


def test_aborted_run_keeps_partial_results_as_leads(monkeypatch):
    from datetime import timedelta
    from app.models import Lead

    _gates(monkeypatch)
    cid = _seed()
    with TestClient(app) as client:
        rid = client.post(URL.format(cid), json=_body()).json()["id"]
    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()

    class StartProvider:
        def actor_run_info(self, run_id):
            return {"actor_id": "compass~crawler-google-places", "status": "RUNNING", "started_at": long_ago}

        def start_actor(self, **kw):
            return {"run_id": "RunPartial12345", "actor_id": kw["actor_id"]}

    class AbortedProvider(StartProvider):
        def actor_run_info(self, run_id):
            return {"run_id": run_id, "actor_id": "compass~crawler-google-places", "status": "ABORTED",
                    "status_message": "Crawled 1/24 pages", "started_at": long_ago, "finished_at": long_ago,
                    "usage_total_usd": 0.07, "dataset_id": "dsPartial"}

        def dataset_items(self, dataset_id, limit=250, offset=0):
            if offset:
                return []
            return [{"title": "Tampa Cool Air", "categoryName": "HVAC contractor", "placeId": "p1",
                     "website": "https://tampacoolair.com", "phone": "(813) 555-0101"}]

        def abort_actor_run(self, run_id):
            return {"status": "ABORTED"}

    run_worker_once(provider=StartProvider())
    run_worker_once(provider=AbortedProvider())
    with SessionLocal() as db:
        record = db.get(CampaignApifyRunRequest, rid)
        assert record.status == "FAILED"
        assert "the 1 result it found was added to leads" in record.approval_note
        assert db.query(Lead).filter_by(campaign_id=cid, company_name="Tampa Cool Air").count() == 1
