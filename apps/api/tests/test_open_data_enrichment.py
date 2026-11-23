from datetime import datetime, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.session import Base
from app.models.entities import PublicCompanyDataCache
import app.services.open_data_enrichment as open_data


def _database():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _mock_public_sources(monkeypatch, payloads):
    calls = []

    def make_provider(name):
        def provider(candidate):
            calls.append((name, candidate["company_name"]))
            return payloads.get(name, {})
        return provider

    monkeypatch.setattr(open_data, "_wikidata_company", make_provider("wikidata"))
    monkeypatch.setattr(open_data, "_sec_company", make_provider("sec"))
    monkeypatch.setattr(open_data, "_gleif_company", make_provider("gleif"))
    monkeypatch.setattr(open_data, "_usaspending_company", make_provider("usaspending"))
    monkeypatch.setattr(open_data.settings, "open_data_enrichment_enabled", True)
    monkeypatch.setattr(open_data.settings, "open_data_enrichment_max_leads", 50)
    monkeypatch.setattr(open_data.settings, "open_data_enrichment_cache_ttl_days", 30)
    return calls


def test_public_company_enrichment_merges_sources_without_guessing(monkeypatch):
    calls = _mock_public_sources(monkeypatch, {
        "wikidata": {
            "employee_count": 24,
            "employee_range": "11–50",
            "annual_revenue": "USD 2,500,000",
            "founded_year": 2009,
            "firmographic_confidence": 0.90,
            "public_data": {"wikidata": {"qid": "Q123", "url": "https://www.wikidata.org/wiki/Q123"}},
            "source_names": ["Wikidata"],
            "source_urls": ["https://www.wikidata.org/wiki/Q123"],
        },
        "sec": {
            "employee_count": 30,
            "employee_range": "11–50",
            "firmographic_confidence": 0.98,
            "public_data": {"sec_edgar": {"cik": "0000000123", "url": "https://www.sec.gov/edgar/browse/?CIK=123"}},
            "source_names": ["SEC EDGAR"],
            "source_urls": ["https://www.sec.gov/edgar/browse/?CIK=123"],
        },
        "gleif": {
            "headquarters": "Registered address: 1 Main St, Houston, TX, US",
            "firmographic_confidence": 0.95,
            "public_data": {"gleif": {"lei": "549300TEST", "entity_status": "ACTIVE"}},
            "source_names": ["GLEIF LEI"],
            "source_urls": ["https://search.gleif.org/#/record/549300TEST"],
        },
        "usaspending": {
            "public_data": {"usaspending": {"uei": "ABC123"}},
            "source_names": ["USAspending.gov"],
            "source_urls": ["https://www.usaspending.gov/"],
        },
    })
    engine, factory = _database()
    candidate = {
        "company_name": "Acme HVAC LLC",
        "website": "https://acme-hvac.example",
        "city": "Houston",
        "region": "TX",
        "country": "US",
        "employee_count": None,
        "employee_range": None,
        "annual_revenue": None,
        "founded_year": None,
        "company_type": None,
        "headquarters": None,
        "firmographic_source": None,
        "firmographic_confidence": None,
        "source_names": ["OpenStreetMap / Overpass"],
        "source_urls": [],
        "public_data": {},
    }

    with factory() as db:
        report = open_data.enrich_public_company_data([candidate], db=db)
        db.commit()

    assert candidate["employee_count"] == 24
    assert candidate["employee_range"] == "11–50"
    assert candidate["annual_revenue"] == "USD 2,500,000"
    assert candidate["founded_year"] == 2009
    assert "Wikidata" in candidate["firmographic_source"]
    assert "SEC EDGAR" not in candidate["firmographic_source"]  # Existing published facts are not overwritten.
    assert candidate["public_data"]["sec_edgar"]["cik"] == "0000000123"
    assert candidate["public_data"]["gleif"]["lei"] == "549300TEST"
    assert candidate["public_data"]["usaspending"]["uei"] == "ABC123"
    assert report["employee_counts_found"] == 1
    assert report["revenues_found"] == 1
    assert report["companies_with_public_data"] == 1
    assert report["cache_saved"] == 1
    assert len(calls) == 4

    engine.dispose()


def test_public_company_cache_prevents_repeated_provider_calls(monkeypatch):
    calls = _mock_public_sources(monkeypatch, {
        "wikidata": {
            "employee_count": 8,
            "employee_range": "1–10",
            "firmographic_confidence": 0.82,
            "public_data": {"wikidata": {"qid": "Q456"}},
            "source_names": ["Wikidata"],
            "source_urls": ["https://www.wikidata.org/wiki/Q456"],
        }
    })
    engine, factory = _database()

    first = {
        "company_name": "Cache Test Plumbing",
        "website": "https://cache-test.example",
        "city": "Austin",
        "region": "TX",
        "country": "US",
        "public_data": {},
        "source_names": [],
        "source_urls": [],
    }
    with factory() as db:
        report1 = open_data.enrich_public_company_data([first], db=db)
        db.commit()

    second = {
        "company_name": "Cache Test Plumbing",
        "website": "https://cache-test.example",
        "city": "Austin",
        "region": "TX",
        "country": "US",
        "public_data": {},
        "source_names": [],
        "source_urls": [],
    }
    with factory() as db:
        report2 = open_data.enrich_public_company_data([second], db=db)

    assert report1["cache_saved"] == 1
    assert report2["cache_hits"] == 1
    assert second["employee_count"] == 8
    assert second["public_data"]["wikidata"]["qid"] == "Q456"
    assert len(calls) == 4
    assert report2["employee_counts_found"] == 1

    engine.dispose()


def test_public_sources_never_create_employee_count_when_no_source_publishes_it(monkeypatch):
    _mock_public_sources(monkeypatch, {})
    engine, factory = _database()
    candidate = {
        "company_name": "Private Local Contractor",
        "website": None,
        "city": "Houston",
        "region": "TX",
        "country": "US",
        "public_data": {},
        "source_names": [],
        "source_urls": [],
    }

    with factory() as db:
        report = open_data.enrich_public_company_data([candidate], db=db)
        cached = db.scalar(select(PublicCompanyDataCache))
        db.commit()

    assert candidate.get("employee_count") is None
    assert candidate.get("employee_range") is None
    assert candidate["public_data"] == {}
    assert report["companies_with_public_data"] == 0
    assert cached is not None
    assert cached.payload.get("public_data") == {}
    assert cached.payload.get("source_names") == []
    assert cached.payload.get("source_urls") == []
    assert cached.payload.get("_field_sources") == {}
    assert cached.payload.get("_field_confidences") == {}

    engine.dispose()


def test_employee_range_bands_and_company_name_normalization():
    assert open_data._employee_range(1) == "1–10"
    assert open_data._employee_range(24) == "11–50"
    assert open_data._employee_range(120) == "101–200"
    assert open_data._employee_range(None) is None
    assert open_data._normal_name("Acme HVAC, Inc.") == "acme hvac"
    assert open_data._normal_name("Acme HVAC LLC") == "acme hvac"
