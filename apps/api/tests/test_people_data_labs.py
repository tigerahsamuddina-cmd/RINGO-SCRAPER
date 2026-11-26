import json

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.session import Base
from app.services import people_data_labs


def candidate():
    return {
        "company_name": "Acme",
        "website": "https://www.acme.example/about",
        "decision_makers": [],
    }


def test_pdl_search_requests_only_profile_fields_and_matches_employer(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == "/v5/person/search"
        assert request.method == "POST"
        assert request.headers["X-Api-Key"] == "test-pdl-key"
        payload = json.loads(request.content)
        assert payload["size"] == 2
        assert payload["dataset"] == "resume"
        assert payload["data_include"] == (
            "full_name,job_title,job_company_name,job_company_website,linkedin_url,location_name"
        )
        assert "email" not in json.dumps(payload).casefold()
        assert "phone" not in json.dumps(payload).casefold()
        assert payload["query"]["query"]["bool"]["must"][0] == {
            "term": {"job_company_website": "acme.example"}
        }
        assert payload["query"]["query"]["bool"]["must"][1]["bool"]["minimum_should_match"] == 1
        return httpx.Response(200, json={
            "status": 200,
            "total": 1,
            "data": [{
                "full_name": "Ava Chen",
                "job_title": "Chief Executive Officer",
                "job_company_name": "Acme",
                "job_company_website": "acme.example",
                "linkedin_url": "https://www.linkedin.com/in/ava-chen",
                "location_name": "Houston, Texas, United States",
            }],
        }, request=request)

    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    leads = [candidate()]
    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates(
        leads, max_people_per_company=2
    )
    assert len(requests) == 1
    assert report["api_people_returned"] == 1
    assert report["estimated_credits"] == 1
    assert report["people_accepted_from_api"] == 1
    person = leads[0]["decision_makers"][0]
    assert person["name"] == "Ava Chen"
    assert person["title"] == "Chief Executive Officer"
    assert person["source_name"] == "People Data Labs"
    assert person["linkedin_url"] == "https://www.linkedin.com/in/ava-chen"
    assert person["location"] == "Houston, Texas, United States"
    assert "email" not in person
    assert "phone" not in person


def test_pdl_skips_without_key_and_caps_profiles_at_three(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "")
    no_key = people_data_labs.PeopleDataLabsProvider().enrich_candidates([candidate()])
    assert no_key["skipped"] == 1
    assert no_key["api_requests"] == 0

    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)
    def handler(request):
        assert json.loads(request.content)["size"] == 3
        return httpx.Response(200, json={"status": 200, "data": []}, request=request)
    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates(
        [candidate()], max_people_per_company=10
    )
    assert report["max_people_per_company"] == 3
    assert report["api_requests"] == 1


def test_pdl_cache_prevents_a_second_billable_search(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"status": 200, "data": [{
            "full_name": "Ava Chen",
            "job_title": "CEO",
            "job_company_name": "Acme",
            "job_company_website": "acme.example",
            "linkedin_url": "https://linkedin.com/in/ava-chen",
        }]}, request=request)
    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    try:
        with Session() as db:
            first = people_data_labs.PeopleDataLabsProvider().enrich_candidates([candidate()], db=db)
            second_candidates = [candidate()]
            second = people_data_labs.PeopleDataLabsProvider().enrich_candidates(second_candidates, db=db)
            assert first["estimated_credits"] == 1
            assert second["estimated_credits"] == 0
            assert second["cache_hits"] == 1
            assert len(requests) == 1
            assert second_candidates[0]["decision_makers"][0]["name"] == "Ava Chen"
    finally:
        engine.dispose()


def test_pdl_counts_returned_profiles_but_rejects_wrong_company(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)
    def handler(request):
        return httpx.Response(200, json={"status": 200, "data": [{
            "full_name": "Some Person",
            "job_title": "Owner",
            "job_company_name": "Different Company",
            "job_company_website": "other.example",
        }]}, request=request)
    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    leads = [candidate()]
    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates(leads)
    assert report["estimated_credits"] == 1
    assert report["people_rejected_company_domain_mismatch"] == 1
    assert leads[0]["decision_makers"] == []


def test_pdl_handles_rate_limit_errors_without_inventing_contacts(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)
    def handler(request):
        return httpx.Response(429, request=request)
    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    leads = [candidate()]
    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates(leads)
    assert report["errors"] == 1
    assert report["error_reasons"] == {"http_429_rate_limited": 1}
    assert report["people_found"] == 0
    assert leads[0]["decision_makers"] == []



def test_pdl_surfaces_unexpected_http_404_as_provider_error(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)

    def handler(request):
        assert request.method == "POST"
        return httpx.Response(404, json={"status": 404, "message": "Unexpected response"}, request=request)

    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates([candidate()])

    assert report["api_requests"] == 1
    assert report["errors"] == 1
    assert report["error_reasons"] == {"http_404_provider_error": 1}
    assert report["estimated_credits"] == 0



def test_pdl_includes_bounded_provider_error_message_without_api_key(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)

    def handler(request):
        return httpx.Response(
            400,
            json={
                "status": 400,
                "error": {
                    "type": "invalid_request_error",
                    "message": "Invalid query: test-pdl-key is not a valid token.",
                },
            },
            request=request,
        )

    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates([candidate()])

    assert report["errors"] == 1
    assert report["error_details"] == {
        "Invalid query: [redacted] is not a valid token.": 1
    }



def test_pdl_prefers_provider_message_to_generic_client_error(monkeypatch):
    monkeypatch.setattr(people_data_labs.settings, "peopledatalabs_api_key", "test-pdl-key")
    monkeypatch.setattr(people_data_labs, "_wait_for_rate_slot", lambda: None)

    def handler(request):
        return httpx.Response(
            400,
            json={
                "status": 400,
                "error": "Client Error",
                "message": "Request contained either missing or invalid parameters.",
            },
            request=request,
        )

    real_client = httpx.Client
    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)
    monkeypatch.setattr(people_data_labs.httpx, "Client", mock_client)

    report = people_data_labs.PeopleDataLabsProvider().enrich_candidates([candidate()])

    assert report["error_details"] == {
        "Request contained either missing or invalid parameters.": 1
    }
