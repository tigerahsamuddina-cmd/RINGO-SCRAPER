import json
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.session import Base
from app.models.entities import GetProspectSearchCache
from app.services import getprospect


def test_home_services_search_includes_owners_and_operations_leaders():
    default_titles = getprospect.resolve_job_titles()
    executive_titles = getprospect.resolve_job_titles(departments=["executive"])
    operations_titles = getprospect.resolve_job_titles(departments=["operations"])

    assert {"Owner", "Business Owner", "General Manager"}.issubset(set(default_titles))
    assert {"Owner", "Business Owner", "General Manager"}.issubset(set(executive_titles))
    assert {
        "Operations Manager",
        "Service Manager",
        "Field Operations Manager",
    }.issubset(set(operations_titles))


def test_people_search_uses_only_free_search_endpoint(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    requests = []

    def handler(request):
        requests.append(request)

        assert request.url.path == "/v2/people/search"
        assert request.headers["x-api-key"] == "test-key"

        body = json.loads(request.content)

        assert "enrich_email" not in body
        assert "enrich_phone" not in body
        assert body["filters"]["company"]["domain"]["include"] == [
            "acme.example"
        ]
        assert "name" not in body["filters"]["company"]

        assert body["filters"]["max_person_per_company"] == 3
        assert body["filters"]["person_job_title"]["match_mode"] == "SMART"
        assert body["filters"]["person_job_title"]["smart_level"] == "SIMILAR"
        assert "CEO" in body["filters"]["person_job_title"]["include"]
        assert "CTO" in body["filters"]["person_job_title"]["include"]
        assert body["filters"]["company"]["domain"]["match_mode"] == "ORGANIZATION"

        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [
                    {
                        "full_name": "Ava Chen",
                        "linkedin_url": "https://linkedin.com/in/ava-chen",
                        "primary_position": {
                            "job_title": "Chief Executive Officer",
                            "company": {
                                "name": "Acme",
                                "website": "acme.example",
                            },
                        },
                        "location": {
                            "city": "Houston",
                            "state": "Texas",
                            "country": "United States",
                        },
                    }
                ],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://www.acme.example/about",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert len(requests) == 1
    assert report["people_found"] == 1
    assert report["companies_matched"] == 1

    person = candidates[0]["decision_makers"][0]

    assert person["name"] == "Ava Chen"
    assert person["title"] == "Chief Executive Officer"
    assert person["linkedin_url"] == "https://www.linkedin.com/in/ava-chen"
    assert person["location"] == "Houston, Texas, United States"
    assert "email" not in person


def test_getprospect_skips_requests_without_api_key(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "",
    )

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert report["attempted"] == 0
    assert report["skipped"] == 1
    assert report["people_found"] == 0


def test_getprospect_deduplicates_linkedin_profiles(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Ava Chen",
                    "linkedin_url": "https://linkedin.com/in/ava-chen/",
                    "primary_position": {
                        "job_title": "CEO",
                        "company": {"name": "Acme", "website": "acme.example"},
                    },
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [{
            "name": "Ava Chen",
            "title": "CEO",
            "linkedin_url": "https://linkedin.com/in/ava-chen",
        }],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert len(candidates[0]["decision_makers"]) == 1
    assert report["people_found"] == 0


def test_getprospect_handles_api_errors(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        return httpx.Response(429, request=request)

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert report["errors"] == 1
    assert report["people_found"] == 0



def test_unrelated_employer_on_same_domain_is_rejected(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Example Person",
                    "linkedin_url": "https://linkedin.com/in/example",
                    "primary_position": {
                        "job_title": "Owner",
                        "company": {
                            "name": "Acme Student Community",
                            "website": "acme.example",
                        },
                    },
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert report["people_found"] == 0
    assert report["companies_matched"] == 0
    assert report["people_rejected_company_mismatch"] == 1
    assert report["people_rejected_company_name_mismatch"] == 1
    assert report["people_rejected_company_domain_mismatch"] == 0
    assert candidates[0]["decision_makers"] == []


def test_getprospect_classifies_company_domain_mismatch(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Example Person",
                    "linkedin_url": "https://linkedin.com/in/example-person",
                    "primary_position": {
                        "job_title": "Owner",
                        "company": {
                            "name": "Acme",
                            "domain": "unrelated.example",
                        },
                    },
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert report["people_rejected_company_mismatch"] == 1
    assert report["people_rejected_company_domain_mismatch"] == 1
    assert report["people_rejected_company_name_mismatch"] == 0
    assert candidates[0]["decision_makers"] == []


def test_custom_job_titles_and_contact_limit(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        body = json.loads(request.content)

        assert body["filters"]["person_job_title"]["include"] == [
            "Chief Technology Officer",
            "IT Director",
        ]
        assert body["filters"]["max_person_per_company"] == 2

        return httpx.Response(
            200,
            json={"success": True, "data": []},
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(
        candidates,
        job_titles=["Chief Technology Officer", "IT Director"],
        max_people_per_company=2,
    )

    assert report["attempted"] == 1
    assert report["people_found"] == 0


def _getprospect_cache_session_factory():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def test_getprospect_persistent_cache_reuses_people(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Ava Chen",
                    "linkedin_url": "https://linkedin.com/in/ava-chen",
                    "primary_position": {
                        "job_title": "CEO",
                        "company": {
                            "name": "Acme",
                            "website": "acme.example",
                        },
                    },
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    engine, session_factory = _getprospect_cache_session_factory()

    first_candidate = {
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }

    with session_factory() as db:
        first_report = getprospect.GetProspectProvider().enrich_candidates(
            [first_candidate],
            db=db,
        )
        db.commit()

    assert first_report["api_requests"] == 1
    assert first_report["cache_misses"] == 1
    assert first_report["people_found"] == 1

    second_candidate = {
        "company_name": "Acme",
        "website": "https://www.acme.example/about",
        "decision_makers": [],
    }

    # A new database session demonstrates that the cache is persistent.
    with session_factory() as db:
        second_report = getprospect.GetProspectProvider().enrich_candidates(
            [second_candidate],
            db=db,
        )

    assert len(requests) == 1
    assert second_report["cache_hits"] == 1
    assert second_report["api_requests"] == 0
    assert second_candidate["decision_makers"][0]["name"] == "Ava Chen"

    engine.dispose()


def test_getprospect_caches_empty_search_results(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"success": True, "data": []},
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    engine, session_factory = _getprospect_cache_session_factory()

    for _ in range(2):
        candidate = {
            "company_name": "Acme",
            "website": "https://acme.example",
            "decision_makers": [],
        }

        with session_factory() as db:
            report = getprospect.GetProspectProvider().enrich_candidates(
                [candidate],
                db=db,
            )
            db.commit()

    assert len(requests) == 1
    assert report["cache_hits"] == 1
    assert report["api_requests"] == 0
    assert candidate["decision_makers"] == []

    engine.dispose()


def test_getprospect_force_refresh_bypasses_empty_cache_and_replaces_it(monkeypatch):
    monkeypatch.setattr(getprospect.settings, "getprospect_api_key", "test-key")
    monkeypatch.setattr(getprospect.settings, "getprospect_cache_ttl_days", 30)

    responses = [
        {"success": True, "data": []},
        {
            "success": True,
            "data": [{
                "full_name": "Ava Chen",
                "linkedin_url": "https://linkedin.com/in/ava-chen",
                "primary_position": {
                    "job_title": "CEO",
                    "company": {
                        "name": "Acme",
                        "website": "acme.example",
                    },
                },
            }],
        },
    ]
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=responses.pop(0), request=request)

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    engine, session_factory = _getprospect_cache_session_factory()
    first_candidate = {
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }
    with session_factory() as db:
        initial_report = getprospect.GetProspectProvider().enrich_candidates(
            [first_candidate],
            db=db,
        )
        db.commit()

    assert initial_report["api_requests"] == 1
    assert initial_report["people_found"] == 0

    refreshed_candidate = {
        "company_name": "Acme",
        "website": "https://www.acme.example/about",
        "decision_makers": [],
    }
    with session_factory() as db:
        refreshed_report = getprospect.GetProspectProvider().enrich_candidates(
            [refreshed_candidate],
            db=db,
            force_refresh=True,
        )
        db.commit()

        cached = db.scalar(select(GetProspectSearchCache))
        assert cached is not None
        assert cached.people[0]["name"] == "Ava Chen"

    assert len(requests) == 2
    assert refreshed_report["force_refresh"] is True
    assert refreshed_report["cache_hits"] == 0
    assert refreshed_report["cache_misses"] == 1
    assert refreshed_report["api_requests"] == 1
    assert refreshed_report["api_people_returned"] == 1
    assert refreshed_report["people_accepted_from_api"] == 1
    assert refreshed_report["people_found"] == 1
    assert refreshed_candidate["decision_makers"][0]["name"] == "Ava Chen"

    engine.dispose()


def test_getprospect_refreshes_expired_cache(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"success": True, "data": []},
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    engine, session_factory = _getprospect_cache_session_factory()

    candidate = {
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }

    with session_factory() as db:
        getprospect.GetProspectProvider().enrich_candidates(
            [candidate],
            db=db,
        )
        db.commit()

    with session_factory() as db:
        record = db.scalar(
            select(GetProspectSearchCache)
        )
        assert record is not None

        record.expires_at = (
            datetime.now(timezone.utc) - timedelta(days=1)
        )
        db.commit()

    refreshed_candidate = {
        "company_name": "Acme",
        "website": "https://acme.example",
        "decision_makers": [],
    }

    with session_factory() as db:
        report = getprospect.GetProspectProvider().enrich_candidates(
            [refreshed_candidate],
            db=db,
        )
        db.commit()

    assert len(requests) == 2
    assert report["cache_misses"] == 1
    assert report["api_requests"] == 1

    engine.dispose()

def test_company_alias_on_same_domain_is_accepted(monkeypatch):
    monkeypatch.setattr(
        getprospect.settings,
        "getprospect_api_key",
        "test-key",
    )

    def handler(request):
        body = json.loads(request.content)

        assert body["filters"]["company"]["domain"]["match_mode"] == "ORGANIZATION"

        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{
                    "full_name": "Jordan Smith",
                    "linkedin_url": "https://linkedin.com/in/jordan-smith",
                    "primary_position": {
                        "job_title": "Owner",
                        "company": {
                            "name": "CSG Compressors",
                            "website": "https://csgcompressors.com",
                        },
                    },
                }],
            },
            request=request,
        )

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(getprospect.httpx, "Client", mock_client)

    candidates = [{
        "company_name": "American Hermetics (CSG Compressors)",
        "website": "https://csgcompressors.com",
        "decision_makers": [],
    }]

    report = getprospect.GetProspectProvider().enrich_candidates(candidates)

    assert report["api_people_returned"] == 1
    assert report["people_accepted_from_api"] == 1
    assert report["people_rejected_company_mismatch"] == 0
    assert report["people_found"] == 1
    assert report["companies_matched"] == 1
    assert candidates[0]["decision_makers"][0]["name"] == "Jordan Smith"
