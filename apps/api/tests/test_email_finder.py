from __future__ import annotations

import httpx

from app.core.config import settings
from app.services import email_finder


class EmptyHunter:
    def email_finder(self, domain: str, full_name: str, linkedin_url: str | None = None):
        return {
            "domain": domain,
            "requested_name": full_name,
            "email": None,
            "verification_status": "not_found",
            "provenance": None,
            "confidence": 0,
            "source_urls": [],
        }


def test_waterfall_skips_exhausted_prospeo_and_uses_findymail(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "hunter-test-key")
    monkeypatch.setattr(settings, "prospeo_api_key", "prospeo-test-key")
    monkeypatch.setattr(settings, "findymail_api_key", "findymail-test-key")
    monkeypatch.setattr(settings, "dropcontact_api_key", "")
    monkeypatch.setattr(settings, "snov_client_id", "")
    monkeypatch.setattr(settings, "snov_client_secret", "")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    monkeypatch.setattr(
        settings,
        "email_finder_provider_order",
        "hunter,prospeo,findymail,dropcontact,snov,apollo",
    )

    calls = []

    def handler(request):
        calls.append(request)
        if request.url.host == "api.prospeo.io":
            assert request.method == "POST"
            assert request.headers["x-key"] == "prospeo-test-key"
            return httpx.Response(
                400,
                json={"error": True, "error_code": "INSUFFICIENT_CREDITS"},
                request=request,
            )
        if request.url.host == "app.findymail.com":
            assert request.method == "POST"
            assert request.headers["authorization"] == "Bearer findymail-test-key"
            assert request.url.path == "/api/search/name"
            return httpx.Response(
                200,
                json={
                    "contact": {
                        "name": "Alex Smith",
                        "domain": "acme-test.com",
                        "email": "alex.smith@acme-test.com",
                    }
                },
                request=request,
            )
        raise AssertionError(f"Unexpected provider request: {request.url}")

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(email_finder.httpx, "Client", mock_client)

    result = email_finder.find_person_work_email(
        "https://www.acme-test.com/about",
        "Alex Smith",
        hunter_provider_cls=EmptyHunter,
    )

    assert result["email"] == "alex.smith@acme-test.com"
    assert result["provider"] == "Findymail"
    assert [item["provider"] for item in result["provider_attempts"]] == [
        "Hunter.io",
        "Prospeo",
        "Findymail",
    ]
    assert [item["status"] for item in result["provider_attempts"]] == [
        "not_found",
        "exhausted",
        "found",
    ]
    assert result["estimated_credits"] == 1
    assert len(calls) == 2


def test_waterfall_resumes_dropcontact_task_without_submitting_duplicate(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "")
    monkeypatch.setattr(settings, "prospeo_api_key", "")
    monkeypatch.setattr(settings, "findymail_api_key", "")
    monkeypatch.setattr(settings, "dropcontact_api_key", "dropcontact-test-key")
    monkeypatch.setattr(settings, "snov_client_id", "")
    monkeypatch.setattr(settings, "snov_client_secret", "")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    monkeypatch.setattr(settings, "email_finder_provider_order", "dropcontact")

    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path.endswith("/request-123")
        assert request.headers["x-access-token"] == "dropcontact-test-key"
        return httpx.Response(
            200,
            json={
                "success": True,
                "error": False,
                "data": [{
                    "full_name": "Alex Smith",
                    "first_name": "Alex",
                    "last_name": "Smith",
                    "email": [{
                        "email": "alex.smith@acme-test.com",
                        "qualification": "nominative@pro",
                    }],
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(email_finder.httpx, "Client", mock_client)

    result = email_finder.find_person_work_email(
        "acme-test.com",
        "Alex Smith",
        pending_tasks=[{"provider": "dropcontact", "request_id": "request-123"}],
    )

    assert result["email"] == "alex.smith@acme-test.com"
    assert result["provider"] == "Dropcontact"
    assert result["verification_status"] == "unknown"
    assert len(calls) == 1


def test_person_email_validation_rejects_foreign_domain_and_wrong_name(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "")
    monkeypatch.setattr(settings, "prospeo_api_key", "prospeo-test-key")
    monkeypatch.setattr(settings, "findymail_api_key", "")
    monkeypatch.setattr(settings, "dropcontact_api_key", "")
    monkeypatch.setattr(settings, "snov_client_id", "")
    monkeypatch.setattr(settings, "snov_client_secret", "")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    monkeypatch.setattr(settings, "email_finder_provider_order", "prospeo")

    def handler(request):
        return httpx.Response(
            200,
            json={
                "error": False,
                "person": {
                    "full_name": "Alex Other",
                    "email": {
                        "email": "alex@outside-test.com",
                        "status": "VERIFIED",
                    },
                },
                "company": {"domain": "acme-test.com"},
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(email_finder.httpx, "Client", mock_client)
    result = email_finder.find_person_work_email("acme-test.com", "Alex Smith")

    assert result["email"] is None
    assert result["status"] == "not_found"
    assert result["provider_attempts"][0]["status"] == "rejected"


def test_provider_order_lists_only_configured_integrations(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "")
    monkeypatch.setattr(settings, "prospeo_api_key", "prospeo-test-key")
    monkeypatch.setattr(settings, "findymail_api_key", "")
    monkeypatch.setattr(settings, "dropcontact_api_key", "dropcontact-test-key")
    monkeypatch.setattr(settings, "snov_client_id", "snov-client")
    monkeypatch.setattr(settings, "snov_client_secret", "snov-secret")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    monkeypatch.setattr(settings, "email_finder_provider_order", "hunter,prospeo,findymail,dropcontact,snov,apollo")

    assert email_finder.configured_email_provider_names() == [
        "Prospeo",
        "Dropcontact",
        "Snov.io",
    ]


def test_user_selected_provider_does_not_fall_through_to_other_providers(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "hunter-test-key")
    monkeypatch.setattr(settings, "prospeo_api_key", "prospeo-test-key")
    monkeypatch.setattr(settings, "findymail_api_key", "")
    monkeypatch.setattr(settings, "dropcontact_api_key", "")
    monkeypatch.setattr(settings, "snov_client_id", "")
    monkeypatch.setattr(settings, "snov_client_secret", "")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    # The preferred legacy order lists only Hunter, but an explicitly
    # selected, configured Prospeo adapter must remain manually available.
    monkeypatch.setattr(settings, "email_finder_provider_order", "hunter")

    calls = []

    def hunter_must_not_run(*args, **kwargs):
        calls.append("hunter")
        raise AssertionError("A provider the user did not select must not be called.")

    def prospeo_no_match(*args, **kwargs):
        calls.append("prospeo")
        return {"status": "not_found", "reason": "No matching profile."}

    monkeypatch.setattr(email_finder, "_hunter_find", hunter_must_not_run)
    monkeypatch.setattr(email_finder, "_prospeo_find", prospeo_no_match)

    result = email_finder.find_person_work_email(
        "acme-test.com",
        "Alex Smith",
        provider_slugs=["prospeo"],
    )

    assert calls == ["prospeo"]
    assert result["email"] is None
    assert [attempt["provider"] for attempt in result["provider_attempts"]] == ["Prospeo"]
    assert result["provider_attempts"][0]["status"] == "not_found"


def test_pending_provider_resume_skips_previously_completed_providers(monkeypatch):
    monkeypatch.setattr(settings, "hunter_api_key", "hunter-test-key")
    monkeypatch.setattr(settings, "prospeo_api_key", "")
    monkeypatch.setattr(settings, "findymail_api_key", "")
    monkeypatch.setattr(settings, "dropcontact_api_key", "dropcontact-test-key")
    monkeypatch.setattr(settings, "snov_client_id", "")
    monkeypatch.setattr(settings, "snov_client_secret", "")
    monkeypatch.setattr(settings, "apollo_api_key", "")
    monkeypatch.setattr(settings, "email_finder_provider_order", "hunter,dropcontact")

    class HunterMustNotRun:
        calls = 0

        def email_finder(self, domain: str, full_name: str, linkedin_url: str | None = None):
            type(self).calls += 1
            raise AssertionError("The already exhausted Hunter provider must not be called again.")

    def handler(request):
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Alex Smith",
                    "email": [{
                        "email": "alex.smith@acme-test.com",
                        "qualification": "nominative@pro",
                    }],
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(email_finder.httpx, "Client", mock_client)
    result = email_finder.find_person_work_email(
        "acme-test.com",
        "Alex Smith",
        pending_tasks=[{"provider": "dropcontact", "request_id": "request-123"}],
        prior_attempts=[{
            "provider": "Hunter.io",
            "status": "exhausted",
            "message": "Credits are exhausted.",
            "estimated_credits": 0,
            "estimated_credits_max": 0,
        }],
        hunter_provider_cls=HunterMustNotRun,
    )

    assert result["email"] == "alex.smith@acme-test.com"
    assert [attempt["provider"] for attempt in result["provider_attempts"]] == [
        "Hunter.io",
        "Dropcontact",
    ]
    assert HunterMustNotRun.calls == 0


def test_invalid_provider_email_is_rejected_even_when_domain_matches():
    result = email_finder._candidate(
        "snov", "Alex Smith", "acme-test.com",
        person={"full_name": "Alex Smith", "email": "alex.smith@acme-test.com"},
        email_value="alex.smith@acme-test.com",
        verification_value="not_valid",
    )

    assert result["status"] == "rejected"
    assert "invalid" in result["reason"].casefold()
