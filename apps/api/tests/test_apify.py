import httpx

from app.core.config import settings
from app.services.providers.apify import ApifyProvider, ApifyProviderError


def test_apify_account_info_uses_bearer_auth_and_returns_safe_summary(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "test-token")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/users/me"
        assert request.headers["authorization"] == "Bearer test-token"
        assert "token" not in request.url.params
        return httpx.Response(200, json={"data": {
            "id": "account-123",
            "username": "ringo-test",
            "email": "private@example.com",
            "isPaying": False,
            "plan": {"id": "FREE", "enabledPlatformFeatures": ["ACTORS"]},
        }}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().account_info()

    assert len(calls) == 1
    assert result == {
        "account_id": "account-123",
        "username": "ringo-test",
        "plan_name": "FREE",
        "is_paying": False,
        "actors_enabled": True,
    }
    assert "email" not in result


def test_apify_missing_token_and_invalid_token_are_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "")
    try:
        ApifyProvider().account_info()
        assert False
    except ApifyProviderError as exc:
        assert "not configured" in str(exc)

    monkeypatch.setattr(settings, "apify_api_token", "secret-test-token")

    def handler(request):
        return httpx.Response(401, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    try:
        ApifyProvider().account_info()
        assert False
    except ApifyProviderError as exc:
        assert exc.status_code == 401
        assert "secret-test-token" not in str(exc)

    
def test_apify_store_search_is_bounded_and_only_returns_safe_catalog_metadata(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/store"
        assert request.url.params["limit"] == "25"
        assert "sortBy" not in request.url.params
        assert request.url.params["search"] == "business directory"
        assert request.url.params["includeUnrunnableActors"] == "false"
        assert request.url.params["pricingModel"] == "FREE"
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"data": {
            "total": 1,
            "items": [{
                "id": "actor-123",
                "title": "Public business directory scraper",
                "name": "business-directory",
                "username": "trusted-builder",
                "description": "Find public company profile pages.",
                "url": "https://apify.com/trusted-builder/business-directory",
                "categories": ["LEAD_GENERATION", "BUSINESS"],
                "stats": {"totalUsers": 1200, "totalRuns": 0, "actorReviewRating": 4.8, "actorReviewCount": 42},
                "currentPricingInfo": {"pricingModel": "FREE"},
            }],
        }}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().store_search(
        search="business directory",
        limit=100,
        sort_by="popularity",
        free_only=True,
    )

    assert len(calls) == 1
    assert result["total"] == 1
    actor = result["actors"][0]
    assert actor["id"] == "actor-123"
    assert actor["pricing_model"] == "FREE"
    assert actor["total_users"] == 1200
    assert actor["url"].startswith("https://apify.com/")
    assert "email" not in actor
    assert "token" not in actor


def test_apify_store_rejects_unsafe_actor_urls_and_handles_rate_limits(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "test-token")

    def ok_handler(request):
        return httpx.Response(200, json={"data": {"total": 1, "items": [{
            "id": "actor-unsafe",
            "name": "unsafe",
            "username": "publisher",
            "url": "https://evil.example/steal",
        }]}}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(ok_handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().store_search()
    assert result["actors"][0]["url"] == "https://apify.com/publisher/unsafe"

    def rate_limit(request):
        return httpx.Response(429, request=request)

    def rate_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(rate_limit)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", rate_client)
    try:
        ApifyProvider().store_search()
        assert False
    except ApifyProviderError as exc:
        assert exc.status_code == 429
        assert "rate limit" in str(exc).lower()
        assert "test-token" not in str(exc)



def test_apify_actor_input_schema_uses_default_build_and_redacts_secret_defaults(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "apify-test-token")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/actors/publisher~business-directory/builds/default"
        assert request.headers["authorization"] == "Bearer apify-test-token"
        return httpx.Response(200, json={"data": {
            "actorDefinition": {
                "input": {
                    "title": "Business directory input",
                    "description": "Select public business search parameters.",
                    "type": "object",
                    "schemaVersion": 1,
                    "required": ["searchTerms"],
                    "additionalProperties": False,
                    "properties": {
                        "searchTerms": {
                            "title": "Search terms",
                            "type": "array",
                            "editor": "stringList",
                            "default": ["plumber"],
                        },
                        "apiToken": {
                            "title": "API token",
                            "type": "string",
                            "isSecret": True,
                            "default": "must-not-be-returned",
                            "prefill": "must-not-be-returned",
                        },
                    },
                }
            }
        }}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().actor_input_schema("publisher~business-directory")

    assert len(calls) == 1
    assert result["title"] == "Business directory input"
    assert result["required"] == ["searchTerms"]
    assert result["properties"]["searchTerms"]["default"] == ["plumber"]
    assert result["properties"]["apiToken"]["isSecret"] is True
    assert "default" not in result["properties"]["apiToken"]
    assert "prefill" not in result["properties"]["apiToken"]


def test_apify_actor_input_schema_supports_legacy_json_and_no_schema(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "")

    real = httpx.Client
    responses = [
        {"data": {"inputSchema": '{"type":"object","properties":{"query":{"type":"string"}}}'}},
        {"data": {"actorDefinition": {"input": None}}},
    ]

    def mock_client(*args, **kwargs):
        payload = responses.pop(0)
        def handler(request):
            assert "authorization" not in request.headers
            return httpx.Response(200, json=payload, request=request)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    provider = ApifyProvider()
    assert provider.actor_input_schema("1234567890")["properties"]["query"]["type"] == "string"
    assert provider.actor_input_schema("1234567890") is None


def test_apify_actor_input_schema_rejects_invalid_actor_ids_without_network(monkeypatch):
    def unexpected_client(*args, **kwargs):
        raise AssertionError("network must not be used for an invalid Actor ID")

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", unexpected_client)
    try:
        ApifyProvider().actor_input_schema("../../users/me")
        assert False
    except ApifyProviderError as exc:
        assert "Invalid Apify Actor ID" in str(exc)



def test_apify_account_limits_returns_sanitized_read_only_usage(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "limits-test-token")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/users/me/limits"
        assert request.headers["authorization"] == "Bearer limits-test-token"
        assert "token" not in request.url.params
        return httpx.Response(200, json={"data": {
            "monthlyUsageCycle": {
                "startAt": "2026-11-01T00:00:00.000Z",
                "endAt": "2026-12-01T00:00:00.000Z",
            },
            "limits": {
                "maxMonthlyUsageUsd": 5,
                "maxMonthlyActorComputeUnits": 20,
                "maxConcurrentActorJobs": 3,
                "maxActorMemoryGbytes": 4,
            },
            "current": {
                "monthlyUsageUsd": 1.25,
                "monthlyActorComputeUnits": 2.5,
                "activeActorJobCount": 1,
                "actorMemoryGbytes": 0.5,
            },
            "email": "private@example.com",
            "billingDetails": {"card": "must-not-leak"},
        }}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().account_limits()

    assert len(calls) == 1
    assert result["usage_cycle"]["start_at"].startswith("2026-11-01")
    assert result["limits"]["monthly_usage_usd"] == 5
    assert result["current"]["monthly_usage_usd"] == 1.25
    assert result["remaining_monthly_usage_usd"] == 3.75
    assert result["monthly_usage_percent"] == 25
    assert result["current"]["active_actor_job_count"] == 1
    assert "email" not in result
    assert "billingDetails" not in result


def test_apify_account_limits_missing_token_and_rate_limit_are_safe(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "")
    try:
        ApifyProvider().account_limits()
        assert False, "Missing token must be rejected"
    except ApifyProviderError as exc:
        assert exc.status_code is None
        assert "not configured" in str(exc)

    monkeypatch.setattr(settings, "apify_api_token", "secret-limit-token")

    def handler(request):
        return httpx.Response(429, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    try:
        ApifyProvider().account_limits()
        assert False, "Rate limits must be surfaced"
    except ApifyProviderError as exc:
        assert exc.status_code == 429
        assert "rate limit" in str(exc).lower()
        assert "secret-limit-token" not in str(exc)


def test_apify_account_limits_rejects_malformed_response_and_sanitizes_numbers(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "limits-test-token")
    real = httpx.Client

    def mock_client(*args, **kwargs):
        def handler(request):
            return httpx.Response(200, json={"data": {
                "limits": {"maxMonthlyUsageUsd": "Infinity"},
                "current": {"monthlyUsageUsd": -10},
            }}, request=request)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().account_limits()
    assert result["limits"]["monthly_usage_usd"] is None
    assert result["current"]["monthly_usage_usd"] is None
    assert result["remaining_monthly_usage_usd"] is None
    assert result["monthly_usage_percent"] is None



def test_apify_actor_run_info_is_read_only_authenticated_and_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "run-status-token")
    calls = []

    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/actor-runs/run-abc123"
        assert request.url.params["waitForFinish"] == "0"
        assert request.headers["authorization"] == "Bearer run-status-token"
        return httpx.Response(200, json={"data": {
            "id": "run-abc123",
            "actId": "trusted-builder~business-directory",
            "status": "SUCCEEDED",
            "statusMessage": "Finished safely.",
            "startedAt": "2026-11-22T22:00:00.000Z",
            "finishedAt": "2026-11-22T22:01:00.000Z",
            "usageTotalUsd": 1.2345,
            "stats": {"runTimeSecs": 60, "cpuCurrentUsage": 0},
            "options": {"maxItems": 100, "maxTotalChargeUsd": 2},
            "defaultDatasetId": "dataset-123",
            "userId": "private-user-id",
            "input": {"private": "must-not-be-returned"},
            "usageUsd": {"ACTOR_COMPUTE_UNITS": 1},
        }}, request=request)

    real = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    result = ApifyProvider().actor_run_info("run-abc123")

    assert len(calls) == 1
    assert result == {
        "run_id": "run-abc123",
        "actor_id": "trusted-builder~business-directory",
        "status": "SUCCEEDED",
        "status_message": "Finished safely.",
        "started_at": "2026-11-22T22:00:00.000Z",
        "finished_at": "2026-11-22T22:01:00.000Z",
        "usage_total_usd": 1.2345,
        "run_time_seconds": 60,
        "dataset_id": "dataset-123",
        "max_items": 100,
        "max_total_charge_usd": 2,
    }
    assert "input" not in result
    assert "usageUsd" not in result
    assert "userId" not in result


def test_apify_actor_run_info_rejects_invalid_ids_and_handles_auth_errors(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "run-status-token")

    def unexpected_client(*args, **kwargs):
        raise AssertionError("Invalid run IDs must be rejected before network access")

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", unexpected_client)
    try:
        ApifyProvider().actor_run_info("../users/me")
        assert False, "Invalid run ID must be rejected"
    except ApifyProviderError as exc:
        assert "Invalid Apify run ID" in str(exc)

    real = httpx.Client

    def unauthorized_client(*args, **kwargs):
        def handler(request):
            return httpx.Response(401, request=request)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", unauthorized_client)
    try:
        ApifyProvider().actor_run_info("run-abc123")
        assert False, "Unauthorized access must be rejected"
    except ApifyProviderError as exc:
        assert exc.status_code == 401
        assert "run-status-token" not in str(exc)


def test_apify_actor_run_info_rejects_non_finite_cost_and_unknown_status(monkeypatch):
    monkeypatch.setattr(settings, "apify_api_token", "run-status-token")
    real = httpx.Client
    payloads = [
        {"data": {"id": "run-abc123", "actId": "actor-123", "status": "SUCCEEDED", "usageTotalUsd": "Infinity"}},
        {"data": {"id": "run-abc123", "actId": "actor-123", "status": "UNKNOWN"}},
    ]

    def mock_client(*args, **kwargs):
        payload = payloads.pop(0)
        def handler(request):
            return httpx.Response(200, json=payload, request=request)
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr("app.services.providers.apify.httpx.Client", mock_client)
    provider = ApifyProvider()
    first = provider.actor_run_info("run-abc123")
    assert first["usage_total_usd"] is None
    try:
        provider.actor_run_info("run-abc123")
        assert False, "Unsupported statuses must not be accepted"
    except ApifyProviderError as exc:
        assert "unsupported run status" in str(exc).lower()
