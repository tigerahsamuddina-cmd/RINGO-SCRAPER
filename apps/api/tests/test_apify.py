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
