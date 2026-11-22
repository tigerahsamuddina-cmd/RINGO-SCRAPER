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
