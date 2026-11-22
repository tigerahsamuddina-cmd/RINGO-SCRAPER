from fastapi.testclient import TestClient

from app.main import app


ACTOR_PAYLOAD = {
    "actor_id": "trusted-builder~business-directory",
    "title": "Business Directory Extractor",
    "name": "business-directory",
    "username": "trusted-builder",
    "actor_url": "https://apify.com/trusted-builder/business-directory",
    "description": "Extract public business directory records.",
    "categories": ["LEAD_GENERATION", "BUSINESS"],
    "pricing_model": "FREE",
    "total_runs": 0,
    "total_users": 1200,
    "modified_at": "2026-11-20T10:00:00Z",
    "rating": 4.8,
    "review_count": 42,
}


def _create_campaign(client):
    response = client.post("/api/campaigns", json={
        "name": "Actor shortlist test",
        "industry": "Business Services",
        "location": "United States",
    })
    assert response.status_code == 201
    return response.json()["id"]


def test_campaign_actor_shortlist_is_persistent_idempotent_and_campaign_scoped():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        other_campaign_id = _create_campaign(client)

        created = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        )
        assert created.status_code == 201
        first = created.json()
        assert first["campaign_id"] == campaign_id
        assert first["actor_id"] == ACTOR_PAYLOAD["actor_id"]
        assert first["selected_by_email"] == "test-owner@example.test"
        assert first["total_users"] == 1200

        listed = client.get(f"/api/campaigns/{campaign_id}/apify-actors")
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["id"] == first["id"]

        # Re-saving the same Actor refreshes its snapshot rather than duplicating it.
        updated_payload = {**ACTOR_PAYLOAD, "title": "Updated Actor title"}
        updated = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=updated_payload,
        )
        assert updated.status_code == 201
        assert updated.json()["id"] == first["id"]
        assert updated.json()["title"] == "Updated Actor title"
        assert len(client.get(f"/api/campaigns/{campaign_id}/apify-actors").json()) == 1

        # A shortlist belongs to one campaign only.
        assert client.get(f"/api/campaigns/{other_campaign_id}/apify-actors").json() == []

        deleted = client.delete(
            f"/api/campaigns/{campaign_id}/apify-actors/{ACTOR_PAYLOAD['actor_id']}"
        )
        assert deleted.status_code == 204
        assert client.get(f"/api/campaigns/{campaign_id}/apify-actors").json() == []


def test_campaign_actor_shortlist_rejects_non_apify_urls_and_limits_missing_campaign():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        unsafe_payload = {**ACTOR_PAYLOAD, "actor_url": "https://example.com/not-an-apify-actor"}
        rejected = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=unsafe_payload,
        )
        assert rejected.status_code == 422

        missing = client.get("/api/campaigns/999999/apify-actors")
        assert missing.status_code == 404



def test_campaign_actor_input_schema_and_non_secret_config_are_persisted(monkeypatch):
    from app.services.providers.apify import ApifyProvider

    schema = {
        "title": "Business directory input",
        "type": "object",
        "required": ["searchTerms"],
        "additionalProperties": False,
        "properties": {
            "searchTerms": {"type": "array", "items": {"type": "string"}},
            "maxItems": {"type": "integer", "minimum": 1, "maximum": 100},
            "apiToken": {"type": "string", "isSecret": True},
        },
    }
    monkeypatch.setattr(ApifyProvider, "actor_input_schema", lambda self, actor_id: schema)

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        saved = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        )
        assert saved.status_code == 201

        fetched = client.get(
            f"/api/campaigns/{campaign_id}/apify-actors/"
            f"{ACTOR_PAYLOAD['actor_id']}/input-schema"
        )
        assert fetched.status_code == 200
        assert fetched.json()["schema_available"] is True
        assert fetched.json()["input_schema"]["title"] == "Business directory input"

        valid_config = {"searchTerms": ["HVAC", "plumbing"], "maxItems": 25}
        configured = client.put(
            f"/api/campaigns/{campaign_id}/apify-actors/"
            f"{ACTOR_PAYLOAD['actor_id']}/input-config",
            json={"input_config": valid_config},
        )
        assert configured.status_code == 200
        assert configured.json()["input_config"] == valid_config

        # Secret Actor values are never persisted by RINGO.
        secret_config = {**valid_config, "apiToken": "private-secret"}
        rejected_secret = client.put(
            f"/api/campaigns/{campaign_id}/apify-actors/"
            f"{ACTOR_PAYLOAD['actor_id']}/input-config",
            json={"input_config": secret_config},
        )
        assert rejected_secret.status_code == 422
        assert "secret fields" in str(rejected_secret.json()).lower()

        rejected_required = client.put(
            f"/api/campaigns/{campaign_id}/apify-actors/"
            f"{ACTOR_PAYLOAD['actor_id']}/input-config",
            json={"input_config": {"maxItems": 25}},
        )
        assert rejected_required.status_code == 422

        listed = client.get(f"/api/campaigns/{campaign_id}/apify-actors")
        assert listed.status_code == 200
        stored = listed.json()[0]
        assert stored["input_config"] == valid_config
        assert stored["input_schema_fetched_at"] is not None
        assert "private-secret" not in str(stored)


def test_campaign_actor_config_requires_schema_before_saving():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        saved = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        )
        assert saved.status_code == 201
        response = client.put(
            f"/api/campaigns/{campaign_id}/apify-actors/"
            f"{ACTOR_PAYLOAD['actor_id']}/input-config",
            json={"input_config": {"searchTerms": ["HVAC"]}},
        )
        assert response.status_code == 409



def test_apify_execution_policy_defaults_are_disabled_and_zero_spend():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        result = client.get(f"/api/campaigns/{campaign_id}/apify-execution-policy")
        assert result.status_code == 200
        policy = result.json()
        assert policy["free_only"] is True
        assert policy["max_cost_usd"] == 0
        assert policy["campaign_budget_usd"] == 0
        assert policy["spent_to_date_usd"] == 0
        assert policy["allowed_actor_ids"] == []
        assert policy["allowed_pricing_models"] == ["FREE"]
        assert policy["execution_enabled"] is False
        assert policy["requires_explicit_approval"] is True


def test_apify_execution_policy_is_owner_managed_and_allowlist_is_campaign_scoped():
    from types import SimpleNamespace
    from app.services.auth import get_current_user

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        saved = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        )
        assert saved.status_code == 201

        payload = {
            "free_only": True,
            "max_cost_usd": 0,
            "campaign_budget_usd": 0,
            "max_concurrent_runs": 1,
            "max_runtime_seconds": 600,
            "max_memory_mb": 2048,
            "max_result_items": 500,
            "allowed_actor_ids": [ACTOR_PAYLOAD["actor_id"]],
            "allowed_pricing_models": ["FREE"],
        }
        updated = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=payload,
        )
        assert updated.status_code == 200
        assert updated.json()["allowed_actor_ids"] == [ACTOR_PAYLOAD["actor_id"]]
        assert updated.json()["execution_enabled"] is False
        assert updated.json()["updated_by_email"] == "test-owner@example.test"

        not_shortlisted = {**payload, "allowed_actor_ids": ["someone~else"]}
        rejected = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=not_shortlisted,
        )
        assert rejected.status_code == 422

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=10001, email="admin@example.test", role="admin", is_active=True
        )
        forbidden = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=payload,
        )
        assert forbidden.status_code == 403
        app.dependency_overrides.pop(get_current_user, None)


def test_apify_execution_policy_rejects_unbounded_paid_pricing_and_invalid_memory():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        base = {
            "free_only": False,
            "max_cost_usd": 0,
            "campaign_budget_usd": 10,
            "max_concurrent_runs": 1,
            "max_runtime_seconds": 300,
            "max_memory_mb": 1024,
            "max_result_items": 1000,
            "allowed_actor_ids": [],
            "allowed_pricing_models": ["PAY_PER_EVENT"],
        }
        no_spend_ceiling = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=base,
        )
        assert no_spend_ceiling.status_code == 422

        invalid_memory = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={**base, "max_cost_usd": 1.5, "max_memory_mb": 1000},
        )
        assert invalid_memory.status_code == 422

        paid_capped = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={**base, "max_cost_usd": 1.5},
        )
        assert paid_capped.status_code == 200
        assert paid_capped.json()["free_only"] is False
        assert paid_capped.json()["max_cost_usd"] == 1.5
        assert paid_capped.json()["campaign_budget_usd"] == 10
        assert paid_capped.json()["spent_to_date_usd"] == 0
        assert paid_capped.json()["execution_enabled"] is False

        excessive_run_cap = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={**base, "max_cost_usd": 12, "campaign_budget_usd": 10},
        )
        assert excessive_run_cap.status_code == 422



def test_removing_shortlisted_actor_also_revokes_its_policy_allowlist_entry():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        assert client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        ).status_code == 201
        payload = {
            "free_only": True,
            "max_cost_usd": 0,
            "campaign_budget_usd": 0,
            "max_concurrent_runs": 1,
            "max_runtime_seconds": 300,
            "max_memory_mb": 1024,
            "max_result_items": 1000,
            "allowed_actor_ids": [ACTOR_PAYLOAD["actor_id"]],
            "allowed_pricing_models": ["FREE"],
        }
        saved = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=payload,
        )
        assert saved.status_code == 200

        deleted = client.delete(
            f"/api/campaigns/{campaign_id}/apify-actors/{ACTOR_PAYLOAD['actor_id']}"
        )
        assert deleted.status_code == 204
        after = client.get(f"/api/campaigns/{campaign_id}/apify-execution-policy")
        assert after.status_code == 200
        assert after.json()["allowed_actor_ids"] == []


def test_apify_execution_policy_rejects_uncontrolled_monthly_subscription_pricing():
    from app.schemas.entities import ApifyExecutionPolicyUpdate
    from pydantic import ValidationError

    payload = {
        "free_only": False,
        "max_cost_usd": 5,
        "campaign_budget_usd": 10,
        "max_concurrent_runs": 1,
        "max_runtime_seconds": 300,
        "max_memory_mb": 1024,
        "max_result_items": 1000,
        "allowed_actor_ids": [],
        "allowed_pricing_models": ["FLAT_PRICE_PER_MONTH"],
    }
    try:
        ApifyExecutionPolicyUpdate.model_validate(payload)
        assert False, "Monthly subscription pricing must remain blocked"
    except ValidationError:
        pass



def test_campaign_budget_cannot_be_reduced_below_recorded_spend():
    from app.db.session import SessionLocal
    from app.models import CampaignApifyExecutionPolicy

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        payload = {
            "free_only": False,
            "max_cost_usd": 1.5,
            "campaign_budget_usd": 10,
            "max_concurrent_runs": 1,
            "max_runtime_seconds": 300,
            "max_memory_mb": 1024,
            "max_result_items": 1000,
            "allowed_actor_ids": [],
            "allowed_pricing_models": ["PAY_PER_EVENT"],
        }
        saved = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json=payload,
        )
        assert saved.status_code == 200

        db = SessionLocal()
        try:
            policy = db.query(CampaignApifyExecutionPolicy).filter_by(
                campaign_id=campaign_id
            ).one()
            policy.spent_to_date_usd = 2.0
            db.commit()
        finally:
            db.close()

        below_recorded_spend = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={**payload, "campaign_budget_usd": 1.5},
        )
        assert below_recorded_spend.status_code == 422

        above_recorded_spend = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={**payload, "campaign_budget_usd": 2.5},
        )
        assert above_recorded_spend.status_code == 200
        assert above_recorded_spend.json()["spent_to_date_usd"] == 2.0



def _prepare_apify_approval(
    client,
    monkeypatch,
    campaign_id,
    pricing_model="FREE",
    max_cost_usd=1.5,
    campaign_budget_usd=3,
    max_concurrent_runs=1,
):
    from app.services.providers.apify import ApifyProvider

    actor_payload = {**ACTOR_PAYLOAD, "pricing_model": pricing_model}
    saved = client.post(
        f"/api/campaigns/{campaign_id}/apify-actors",
        json=actor_payload,
    )
    assert saved.status_code == 201

    schema = {
        "title": "Safe test Actor input",
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }
    monkeypatch.setattr(
        ApifyProvider,
        "actor_input_schema",
        lambda self, actor_id: schema,
    )
    fetched = client.get(
        f"/api/campaigns/{campaign_id}/apify-actors/"
        f"{actor_payload['actor_id']}/input-schema"
    )
    assert fetched.status_code == 200
    assert fetched.json()["schema_available"] is True

    free_only = pricing_model == "FREE"
    policy = client.put(
        f"/api/campaigns/{campaign_id}/apify-execution-policy",
        json={
            "free_only": free_only,
            "max_cost_usd": max_cost_usd,
            "campaign_budget_usd": campaign_budget_usd,
            "max_concurrent_runs": max_concurrent_runs,
            "max_runtime_seconds": 300,
            "max_memory_mb": 1024,
            "max_result_items": 1000,
            "allowed_actor_ids": [actor_payload["actor_id"]],
            "allowed_pricing_models": [pricing_model],
        },
    )
    assert policy.status_code == 200, policy.text
    return actor_payload["actor_id"]


def _create_apify_run_request(client, campaign_id, actor_id, key):
    return client.post(
        f"/api/campaigns/{campaign_id}/apify-run-requests",
        json={
            "actor_id": actor_id,
            "idempotency_key": key,
            "request_note": "Prepare public business discovery.",
        },
    )


def test_apify_run_request_is_idempotent_and_owner_approval_reserves_concurrency(
    monkeypatch,
):
    from app.models import CampaignApifySpendLedger, CampaignApifyExecutionPolicy
    from app.db.session import SessionLocal

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(client, monkeypatch, campaign_id)

        key = "free-actor-request-key-0001"
        created = _create_apify_run_request(client, campaign_id, actor_id, key)
        assert created.status_code == 201
        request_id = created.json()["id"]
        assert created.json()["status"] == "PENDING_APPROVAL"
        assert created.json()["requested_cost_cap_usd"] == 1.5
        assert created.json()["apify_run_id"] is None

        retry = _create_apify_run_request(client, campaign_id, actor_id, key)
        assert retry.status_code == 201
        assert retry.json()["id"] == request_id

        approved = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/approve",
            json={"approval_note": "Approved for staged review."},
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "APPROVED_STAGED"
        assert approved.json()["approved_by_email"] == "test-owner@example.test"
        assert approved.json()["reserved_cost_usd"] == 1.5
        assert approved.json()["apify_run_id"] is None

        approved_retry = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/approve",
            json={},
        )
        assert approved_retry.status_code == 200
        assert approved_retry.json()["id"] == request_id

        policy = client.get(
            f"/api/campaigns/{campaign_id}/apify-execution-policy"
        ).json()
        assert policy["reserved_spend_usd"] == 1.5
        assert policy["reserved_run_count"] == 1
        assert policy["execution_enabled"] is False

        ledger = client.get(
            f"/api/campaigns/{campaign_id}/apify-spend-ledger"
        )
        assert ledger.status_code == 200
        assert len(ledger.json()) == 1
        assert ledger.json()[0]["entry_type"] == "RESERVE"
        assert ledger.json()[0]["amount_usd"] == 1.5

        cancelled = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/cancel"
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCELLED"
        policy = client.get(
            f"/api/campaigns/{campaign_id}/apify-execution-policy"
        ).json()
        assert policy["reserved_run_count"] == 0
        assert policy["reserved_spend_usd"] == 0

        ledger_after = client.get(
            f"/api/campaigns/{campaign_id}/apify-spend-ledger"
        ).json()
        assert [entry["entry_type"] for entry in ledger_after] == ["RELEASE", "RESERVE"]


def test_free_actor_requires_platform_usage_budget_and_reserves_it(monkeypatch):
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(
            client,
            monkeypatch,
            campaign_id,
            pricing_model="FREE",
            max_cost_usd=0,
            campaign_budget_usd=0,
        )

        unbudgeted = _create_apify_run_request(
            client, campaign_id, actor_id, "free-actor-no-platform-budget-01"
        )
        assert unbudgeted.status_code == 409
        assert "platform-usage" in unbudgeted.json()["detail"].lower()

        # Free-only means no Actor-publisher pricing, not zero Apify platform usage.
        saved_policy = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={
                "free_only": True,
                "max_cost_usd": 0.5,
                "campaign_budget_usd": 2,
                "max_concurrent_runs": 1,
                "max_runtime_seconds": 300,
                "max_memory_mb": 1024,
                "max_result_items": 1000,
                "allowed_actor_ids": [actor_id],
                "allowed_pricing_models": ["FREE"],
            },
        )
        assert saved_policy.status_code == 200
        assert saved_policy.json()["free_only"] is True
        assert saved_policy.json()["max_cost_usd"] == 0.5

        request = _create_apify_run_request(
            client, campaign_id, actor_id, "free-actor-platform-budgeted-01"
        )
        assert request.status_code == 201
        assert request.json()["requested_cost_cap_usd"] == 0.5

        approved = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request.json()['id']}/approve",
            json={},
        )
        assert approved.status_code == 200
        assert approved.json()["reserved_cost_usd"] == 0.5
        policy = client.get(
            f"/api/campaigns/{campaign_id}/apify-execution-policy"
        ).json()
        assert policy["reserved_spend_usd"] == 0.5


def test_apify_paid_approval_reserves_campaign_budget_and_blocks_overbooking(
    monkeypatch,
):
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(
            client,
            monkeypatch,
            campaign_id,
            pricing_model="PAY_PER_EVENT",
            max_cost_usd=1.5,
            campaign_budget_usd=2.5,
            max_concurrent_runs=2,
        )

        first = _create_apify_run_request(
            client, campaign_id, actor_id, "paid-actor-request-key-0001"
        )
        second = _create_apify_run_request(
            client, campaign_id, actor_id, "paid-actor-request-key-0002"
        )
        assert first.status_code == 201
        assert second.status_code == 201

        first_approval = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{first.json()['id']}/approve",
            json={},
        )
        assert first_approval.status_code == 200
        assert first_approval.json()["reserved_cost_usd"] == 1.5

        second_approval = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{second.json()['id']}/approve",
            json={},
        )
        assert second_approval.status_code == 409
        assert "budget" in second_approval.json()["detail"].lower()

        # Owner cannot lower the total budget beneath already reserved campaign spend.
        rejected_update = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={
                "free_only": False,
                "max_cost_usd": 1,
                "campaign_budget_usd": 1,
                "max_concurrent_runs": 2,
                "max_runtime_seconds": 300,
                "max_memory_mb": 1024,
                "max_result_items": 1000,
                "allowed_actor_ids": [actor_id],
                "allowed_pricing_models": ["PAY_PER_EVENT"],
            },
        )
        # The staged run's approved cost cap also prevents lowering the policy beneath it.
        assert rejected_update.status_code == 409

        policy = client.get(
            f"/api/campaigns/{campaign_id}/apify-execution-policy"
        ).json()
        assert policy["reserved_spend_usd"] == 1.5
        assert policy["reserved_run_count"] == 1


def test_apify_run_accounting_reconciles_actual_cost_once_and_flags_budget_overrun(
    monkeypatch,
):
    from app.db.session import SessionLocal
    from app.models import CampaignApifyExecutionPolicy, CampaignApifySpendLedger
    from app.services.apify_accounting import (
        ApifyAccountingError,
        mark_apify_run_started,
        settle_apify_run,
    )

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(
            client,
            monkeypatch,
            campaign_id,
            pricing_model="PAY_PER_EVENT",
            max_cost_usd=1.5,
            campaign_budget_usd=2.5,
        )
        created = _create_apify_run_request(
            client, campaign_id, actor_id, "paid-actor-settlement-key-001"
        )
        assert created.status_code == 201
        request_id = created.json()["id"]
        approved = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/approve",
            json={},
        )
        assert approved.status_code == 200

        with SessionLocal() as db:
            try:
                mark_apify_run_started(db, request_id, "apify-run-abc123")
                assert False, "Execution must remain locked until the owner-controlled latch is enabled."
            except ApifyAccountingError as exc:
                assert "disabled" in str(exc).lower()

            policy = db.query(CampaignApifyExecutionPolicy).filter_by(
                campaign_id=campaign_id
            ).one()
            policy.execution_enabled = True  # Test-only simulation of the future owner enable flow.
            db.commit()

            started = mark_apify_run_started(
                db, request_id, "apify-run-abc123"
            )
            assert started.status == "RUNNING"

            settled = settle_apify_run(
                db,
                request_id,
                "apify-run-abc123",
                actual_cost_usd="3.000000",
                final_status="SUCCEEDED",
                actor_email="test-owner@example.test",
            )
            assert settled.status == "SUCCEEDED"
            assert settled.actual_cost_usd == 3
            assert settled.reserved_cost_usd == 0
            assert settled.budget_overrun is True

            retry = settle_apify_run(
                db,
                request_id,
                "apify-run-abc123",
                actual_cost_usd="3.000000",
                final_status="SUCCEEDED",
                actor_email="test-owner@example.test",
            )
            assert retry.id == request_id

            db.refresh(policy)
            assert policy.spent_to_date_usd == 3
            assert policy.reserved_spend_usd == 0
            assert policy.reserved_run_count == 0

            ledger = db.query(CampaignApifySpendLedger).filter_by(
                run_request_id=request_id
            ).all()
            assert sorted(entry.entry_type for entry in ledger) == [
                "ACTUAL_CHARGE",
                "RELEASE",
                "RESERVE",
            ]
            assert len(ledger) == 3



def test_removing_actor_cancels_staged_approvals_and_releases_reservation(monkeypatch):
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(
            client,
            monkeypatch,
            campaign_id,
            pricing_model="PAY_PER_EVENT",
            max_cost_usd=1.5,
            campaign_budget_usd=3,
        )
        created = _create_apify_run_request(
            client, campaign_id, actor_id, "paid-actor-removal-key-001"
        )
        assert created.status_code == 201
        request_id = created.json()["id"]

        approved = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/approve",
            json={},
        )
        assert approved.status_code == 200

        removed = client.delete(
            f"/api/campaigns/{campaign_id}/apify-actors/{actor_id}"
        )
        assert removed.status_code == 204

        request_after = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests"
        ).json()[0]
        assert request_after["status"] == "CANCELLED"
        assert request_after["reserved_cost_usd"] == 0

        policy = client.get(
            f"/api/campaigns/{campaign_id}/apify-execution-policy"
        ).json()
        assert actor_id not in policy["allowed_actor_ids"]
        assert policy["reserved_spend_usd"] == 0
        assert policy["reserved_run_count"] == 0

        entries = client.get(
            f"/api/campaigns/{campaign_id}/apify-spend-ledger"
        ).json()
        assert sorted(item["entry_type"] for item in entries) == ["RELEASE", "RESERVE"]


def test_policy_cannot_remove_pricing_or_actor_permission_while_approval_is_staged(
    monkeypatch,
):
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        actor_id = _prepare_apify_approval(
            client,
            monkeypatch,
            campaign_id,
            pricing_model="PAY_PER_EVENT",
            max_cost_usd=1,
            campaign_budget_usd=2,
        )
        created = _create_apify_run_request(
            client, campaign_id, actor_id, "paid-actor-policy-change-key-01"
        )
        assert created.status_code == 201
        approved = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{created.json()['id']}/approve",
            json={},
        )
        assert approved.status_code == 200

        blocked = client.put(
            f"/api/campaigns/{campaign_id}/apify-execution-policy",
            json={
                "free_only": True,
                "max_cost_usd": 0,
                "campaign_budget_usd": 0,
                "max_concurrent_runs": 1,
                "max_runtime_seconds": 300,
                "max_memory_mb": 1024,
                "max_result_items": 1000,
                "allowed_actor_ids": [],
                "allowed_pricing_models": ["FREE"],
            },
        )
        assert blocked.status_code == 409



def _start_test_apify_run(client, campaign_id, monkeypatch, idempotency_key):
    from app.db.session import SessionLocal
    from app.models import CampaignApifyExecutionPolicy
    from app.services.apify_accounting import mark_apify_run_started

    actor_id = _prepare_apify_approval(
        client,
        monkeypatch,
        campaign_id,
        pricing_model="PAY_PER_EVENT",
        max_cost_usd=1.5,
        campaign_budget_usd=3,
    )
    created = _create_apify_run_request(
        client, campaign_id, actor_id, idempotency_key
    )
    assert created.status_code == 201
    request_id = created.json()["id"]

    approved = client.post(
        f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/approve",
        json={},
    )
    assert approved.status_code == 200

    with SessionLocal() as db:
        policy = db.query(CampaignApifyExecutionPolicy).filter_by(
            campaign_id=campaign_id
        ).one()
        # Test-only simulation of an already released, explicitly enabled execution worker.
        policy.execution_enabled = True
        db.commit()
        started = mark_apify_run_started(db, request_id, "run-abc123")
        assert started.status == "RUNNING"

    return actor_id, request_id


def test_apify_run_status_refresh_is_read_only_and_owner_only(monkeypatch):
    from app.services.providers.apify import ApifyProvider
    from app.services.auth import get_current_user
    from app.db.session import SessionLocal
    from app.models import CampaignApifyExecutionPolicy, CampaignApifySpendLedger
    from types import SimpleNamespace
    from datetime import datetime, timezone

    run_info = {
        "run_id": "run-abc123",
        "actor_id": ACTOR_PAYLOAD["actor_id"],
        "status": "RUNNING",
        "status_message": "Still processing.",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "usage_total_usd": 0.75,
        "run_time_seconds": 30,
        "dataset_id": "dataset-123",
        "max_items": 100,
        "max_total_charge_usd": 1.5,
    }

    monkeypatch.setattr(ApifyProvider, "actor_run_info", lambda self, run_id: run_info)

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        _, request_id = _start_test_apify_run(
            client, campaign_id, monkeypatch, "run-status-readonly-key-01"
        )

        refreshed = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/status"
        )
        assert refreshed.status_code == 200
        assert refreshed.json()["apify_run"]["status"] == "RUNNING"
        assert refreshed.json()["terminal"] is False
        assert refreshed.json()["reconciliation_ready"] is False

        with SessionLocal() as db:
            policy = db.query(CampaignApifyExecutionPolicy).filter_by(
                campaign_id=campaign_id
            ).one()
            assert policy.spent_to_date_usd == 0
            assert policy.reserved_spend_usd == 1.5
            assert policy.reserved_run_count == 1
            ledger = db.query(CampaignApifySpendLedger).filter_by(
                campaign_id=campaign_id
            ).all()
            assert [entry.entry_type for entry in ledger] == ["RESERVE"]

        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=10002, email="admin@example.test", role="admin", is_active=True
        )
        forbidden = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/status"
        )
        assert forbidden.status_code == 403
        app.dependency_overrides.pop(get_current_user, None)


def test_apify_run_reconciliation_waits_for_stable_cost_then_records_once(monkeypatch):
    from app.services.providers.apify import ApifyProvider
    from app.db.session import SessionLocal
    from app.models import CampaignApifyExecutionPolicy, CampaignApifySpendLedger
    from datetime import datetime, timedelta, timezone

    finished_at = (datetime.now(timezone.utc) - timedelta(seconds=20)).isoformat()
    run_info = {
        "run_id": "run-abc123",
        "actor_id": ACTOR_PAYLOAD["actor_id"],
        "status": "SUCCEEDED",
        "status_message": "Finished.",
        "started_at": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
        "finished_at": finished_at,
        "usage_total_usd": 1.25,
        "run_time_seconds": 60,
        "dataset_id": "dataset-123",
        "max_items": 100,
        "max_total_charge_usd": 1.5,
    }
    monkeypatch.setattr(ApifyProvider, "actor_run_info", lambda self, run_id: run_info)

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        _, request_id = _start_test_apify_run(
            client, campaign_id, monkeypatch, "run-reconcile-stable-key-01"
        )

        reconciled = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/reconcile"
        )
        assert reconciled.status_code == 200
        assert reconciled.json()["reconciled"] is True
        assert reconciled.json()["request"]["status"] == "SUCCEEDED"
        assert reconciled.json()["request"]["actual_cost_usd"] == 1.25

        # Repeated reconciliation sees the existing idempotent charge and adds no rows.
        second = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/reconcile"
        )
        assert second.status_code == 200
        assert second.json()["request"]["status"] == "SUCCEEDED"

        with SessionLocal() as db:
            policy = db.query(CampaignApifyExecutionPolicy).filter_by(
                campaign_id=campaign_id
            ).one()
            assert policy.spent_to_date_usd == 1.25
            assert policy.reserved_spend_usd == 0
            assert policy.reserved_run_count == 0

            ledger = db.query(CampaignApifySpendLedger).filter_by(
                run_request_id=request_id
            ).all()
            assert sorted(entry.entry_type for entry in ledger) == [
                "ACTUAL_CHARGE",
                "RELEASE",
                "RESERVE",
            ]
            assert len(ledger) == 3


def test_apify_run_reconciliation_does_not_settle_preliminary_or_missing_usage(monkeypatch):
    from app.services.providers.apify import ApifyProvider
    from datetime import datetime, timedelta, timezone

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        _, request_id = _start_test_apify_run(
            client, campaign_id, monkeypatch, "run-reconcile-prelim-key-01"
        )

        preliminary = {
            "run_id": "run-abc123",
            "actor_id": ACTOR_PAYLOAD["actor_id"],
            "status": "SUCCEEDED",
            "status_message": "Just finished.",
            "started_at": None,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "usage_total_usd": 1.25,
            "run_time_seconds": 60,
            "dataset_id": "dataset-123",
            "max_items": 100,
            "max_total_charge_usd": 1.5,
        }
        monkeypatch.setattr(ApifyProvider, "actor_run_info", lambda self, run_id: preliminary)
        live_status = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/status"
        )
        assert live_status.status_code == 200
        assert live_status.json()["terminal"] is True
        assert live_status.json()["reconciliation_ready"] is False

        too_early = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/reconcile"
        )
        assert too_early.status_code == 409
        assert "preliminary" in too_early.json()["detail"].lower()

        missing_cost = {**preliminary, "finished_at": (
            datetime.now(timezone.utc) - timedelta(seconds=30)
        ).isoformat(), "usage_total_usd": None}
        monkeypatch.setattr(ApifyProvider, "actor_run_info", lambda self, run_id: missing_cost)
        no_cost = client.post(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/reconcile"
        )
        assert no_cost.status_code == 409
        assert "trusted total run cost" in no_cost.json()["detail"].lower()

        pending = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests"
        ).json()[0]
        assert pending["status"] == "RUNNING"
        assert pending["actual_cost_usd"] is None


def test_apify_run_status_rejects_actor_id_mismatch(monkeypatch):
    from app.services.providers.apify import ApifyProvider

    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        _, request_id = _start_test_apify_run(
            client, campaign_id, monkeypatch, "run-actor-mismatch-key-01"
        )
        mismatch = {
            "run_id": "run-abc123",
            "actor_id": "another~actor",
            "status": "RUNNING",
            "status_message": None,
            "started_at": None,
            "finished_at": None,
            "usage_total_usd": 0.1,
            "run_time_seconds": None,
            "dataset_id": None,
            "max_items": None,
            "max_total_charge_usd": None,
        }
        monkeypatch.setattr(ApifyProvider, "actor_run_info", lambda self, run_id: mismatch)
        response = client.get(
            f"/api/campaigns/{campaign_id}/apify-run-requests/{request_id}/status"
        )
        assert response.status_code == 409
        assert "Actor ID does not match" in response.json()["detail"]
