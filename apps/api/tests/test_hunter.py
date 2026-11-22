import httpx
from app.core.config import settings
from app.services.providers.hunter import HunterProvider, HunterProviderError


def test_hunter_domain_search_filters_foreign_and_invalid_addresses(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    calls = []
    def handler(request):
        calls.append(request)
        assert request.url.path == "/v2/domain-search"
        assert request.url.params["domain"] == "acme.example"
        assert request.url.params["limit"] == "10"
        assert request.headers["x-api-key"] == "unit-test-key"
        return httpx.Response(200, json={"data": {"total": 3, "emails": [
            {"value": "alex@acme.example", "confidence": 96, "verification": {"status": "valid"}, "sources": [{"uri": "https://acme.example/team"}]},
            {"value": "outsider@other.example", "confidence": 99},
            {"value": "not-an-email", "confidence": 100},
        ]}}, request=request)
    real = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    monkeypatch.setattr("app.services.providers.hunter.httpx.Client", mock_client)
    result = HunterProvider().domain_search("https://www.acme.example/contact", limit=50)
    assert len(calls) == 1
    assert [x["email"] for x in result["emails"]] == ["alex@acme.example"]
    assert result["emails"][0]["verification_status"] == "valid"
    assert result["emails"][0]["source_urls"] == ["https://acme.example/team"]


def test_hunter_missing_key_and_rate_limit_errors_are_sanitized(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "")
    try:
        HunterProvider().domain_search("acme.example")
        assert False
    except HunterProviderError as exc:
        assert "not configured" in str(exc)
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    def handler(request):
        return httpx.Response(429, request=request)
    real = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    monkeypatch.setattr("app.services.providers.hunter.httpx.Client", mock_client)
    try:
        HunterProvider().domain_search("acme.example")
        assert False
    except HunterProviderError as exc:
        assert exc.status_code == 429
        assert "usage limit" in str(exc).lower()
        assert "unit-test-key" not in str(exc)
