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


def test_hunter_email_finder_returns_named_domain_matched_email(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")

    def handler(request):
        assert request.url.path == "/v2/email-finder"
        assert request.url.params["domain"] == "acme.example"
        assert request.url.params["full_name"] == "Alex Smith"
        assert request.url.params["max_duration"] == "10"
        assert request.url.params["linkedin_handle"] == "https://www.linkedin.com/in/alex-smith"
        assert request.headers["x-api-key"] == "unit-test-key"
        return httpx.Response(200, json={"data": {
            "first_name": "Alex",
            "last_name": "Smith",
            "email": "alex.smith@acme.example",
            "score": 97,
            "provenance": "found",
            "verification": {"status": "valid"},
            "sources": [{"uri": "https://acme.example/team"}],
        }}, request=request)

    real = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    monkeypatch.setattr("app.services.providers.hunter.httpx.Client", mock_client)

    result = HunterProvider().email_finder(
        "https://www.acme.example/about",
        "Alex Smith",
        "https://www.linkedin.com/in/alex-smith",
    )
    assert result["email"] == "alex.smith@acme.example"
    assert result["verification_status"] == "valid"
    assert result["provenance"] == "found"
    assert result["confidence"] == 97
    assert result["source_urls"] == ["https://acme.example/team"]


def test_hunter_email_finder_rejects_person_and_domain_mismatches(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    responses = [
        {"data": {
            "first_name": "Alex", "last_name": "Other",
            "email": "alex@acme.example", "score": 95,
            "provenance": "inferred",
        }},
        {"data": {
            "first_name": "Alex", "last_name": "Smith",
            "email": "alex@other.example", "score": 95,
            "provenance": "inferred",
        }},
    ]

    def handler(request):
        return httpx.Response(200, json=responses.pop(0), request=request)

    real = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    monkeypatch.setattr("app.services.providers.hunter.httpx.Client", mock_client)

    provider = HunterProvider()
    person_mismatch = provider.email_finder("acme.example", "Alex Smith")
    domain_mismatch = provider.email_finder("acme.example", "Alex Smith")
    assert person_mismatch["email"] is None
    assert "person name" in person_mismatch["rejection_reason"].lower()
    assert domain_mismatch["email"] is None
    assert "company domain" in domain_mismatch["rejection_reason"].lower()


def test_hunter_email_finder_handles_opt_out_without_exposing_key(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")

    def handler(request):
        return httpx.Response(451, request=request)

    real = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)
    monkeypatch.setattr("app.services.providers.hunter.httpx.Client", mock_client)

    try:
        HunterProvider().email_finder("acme.example", "Alex Smith")
        assert False
    except HunterProviderError as exc:
        assert exc.status_code == 451
        assert "opted out" in str(exc).lower()
        assert "unit-test-key" not in str(exc)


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
