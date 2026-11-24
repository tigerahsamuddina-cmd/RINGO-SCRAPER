from types import SimpleNamespace
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.session import Base, SessionLocal
from app.models.entities import WebsiteEnrichmentCache
import app.services.enrichment as website_enrichment
from app.models import Campaign, DiscoveryJob, Lead
from app.services.providers.base import DiscoveryResult
from app.services.providers.foursquare import FoursquareAuthenticationError
from app.services.providers.overture import OvertureProvider
import app.services.discovery as discovery


class FakeProvider:
    name = "Fake provider"
    results = []
    error = None

    def search(self, industry, location, limit):
        if self.error:
            raise RuntimeError(self.error)
        return self.results[:limit]


@pytest.fixture(autouse=True)
def disable_external_public_data_calls(monkeypatch):
    # Discovery tests cover orchestration and persistence, not remote APIs.
    # The public-data adapters are tested independently with mocked responses.
    monkeypatch.setattr(
        discovery,
        "enrich_public_company_data",
        lambda candidates, db=None: {
            "companies_checked": 0,
            "companies_with_public_data": 0,
            "companies_with_firmographics": 0,
            "employee_counts_found": 0,
            "revenues_found": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "cache_saved": 0,
            "provider_errors": 0,
            "sources_matched": {},
        },
    )


@pytest.fixture(autouse=True)
def mock_overture_provider(monkeypatch):
    class EmptyOverture(FakeProvider):
        name = "Overture Maps"
        results = []
        error = None

    monkeypatch.setattr(discovery, "OvertureProvider", EmptyOverture)


def test_cross_provider_duplicates_merge_and_phones_dedupe(monkeypatch):
    first = DiscoveryResult(
        company_name="Acme HVAC", website="https://www.acme.example", city="Houston",
        phones=["(281) 555-0100"], emails=["sales@acme.example"], source_name="Geo source",
        industry_match=True, location_match=True,
    )
    second = DiscoveryResult(
        company_name="ACME Heating", website="http://acme.example/about", city="Houston",
        phones=["+1 281 555 0100", "281-555-0100"], source_name="Directory source",
        industry_match=True, location_match=True,
    )
    class A(FakeProvider): name = "A"; results = [first]
    class B(FakeProvider): name = "B"; results = [second]
    class C(FakeProvider): name = "C"; results = []
    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", A)
    monkeypatch.setattr(discovery, "FoursquareProvider", B)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", C)

    with SessionLocal() as db:
        campaign = Campaign(name="Acme test", industry="HVAC", location="Houston, TX")
        db.add(campaign); db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=10)
        db.add(job); db.commit(); job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(Lead.campaign_id == job.campaign_id).all()
        assert job.status == "completed"
        assert job.discovered_count == 1
        assert job.inserted_count == 1
        assert len(leads) == 1
        assert leads[0].phones == ["(281) 555-0100"]
        assert set(leads[0].source_names) == {"Geo source", "Directory source"}
        assert leads[0].score >= 45


def test_provider_failure_does_not_cancel_run(monkeypatch):
    candidate = DiscoveryResult(
        company_name="Reliable Plumbing", city="Houston", source_name="B",
        industry_match=True, location_match=True,
    )
    class A(FakeProvider): name = "A"; results = []; error = "temporary outage"
    class B(FakeProvider): name = "B"; results = [candidate]; error = None
    class C(FakeProvider): name = "C"; results = []; error = None
    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", A)
    monkeypatch.setattr(discovery, "FoursquareProvider", B)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", C)

    with SessionLocal() as db:
        campaign = Campaign(name="Provider fallback", industry="Plumbing", location="Houston, TX")
        db.add(campaign); db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=5)
        db.add(job); db.commit(); job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert job.status == "completed"
        assert job.discovered_count == 1
        assert any(log["status"] == "error" and log["provider"] == "A" for log in job.provider_logs)
def test_all_providers_run_after_limit_and_enrich_existing_lead(monkeypatch):
    first = DiscoveryResult(
        company_name="Acme HVAC",
        website="https://acme.example",
        city="Houston",
        phones=["281-555-0100"],
        source_name="Source A",
        industry_match=True,
        location_match=True,
    )

    duplicate = DiscoveryResult(
        company_name="Acme HVAC",
        website="http://acme.example/contact",
        city="Houston",
        emails=["info@acme.example"],
        source_name="Source B",
        industry_match=True,
        location_match=True,
    )

    additional = DiscoveryResult(
        company_name="Different HVAC",
        website="https://different.example",
        city="Houston",
        source_name="Source B",
        industry_match=True,
        location_match=True,
    )

    third_source = DiscoveryResult(
        company_name="Acme HVAC",
        website="https://www.acme.example",
        city="Houston",
        phones=["713-555-0200"],
        source_name="Source C",
        industry_match=True,
        location_match=True,
    )

    class A(FakeProvider):
        name = "A"
        results = [first]
        error = None

    class B(FakeProvider):
        name = "B"
        results = [duplicate, additional]
        error = None

    class C(FakeProvider):
        name = "C"
        results = [third_source]
        error = None

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", A)
    monkeypatch.setattr(discovery, "FoursquareProvider", B)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", C)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Multi-provider test",
            industry="HVAC",
            location="Houston, TX",
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=1,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass", "Overture Maps"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(
            Lead.campaign_id == job.campaign_id
        ).all()

        assert job.status == "completed"
        assert job.discovered_count == 1
        assert job.inserted_count == 1
        assert job.providers_used == ["A", "B", "C", "Overture Maps"]

        assert len(leads) == 1
        assert "info@acme.example" in leads[0].emails
        assert len(leads[0].phones) == 2
        assert set(leads[0].source_names) == {
            "Source A",
            "Source B",
            "Source C",
        }

def test_discovery_searches_multiple_locations(monkeypatch):
    class MultiLocationProvider:
        name = "Multi-location provider"
        calls = []

        def search(self, industry, location, limit):
            self.calls.append(location)
            return [
                DiscoveryResult(
                    company_name=f"{location.split(',')[0]} HVAC",
                    city=location.split(",")[0],
                    source_name=self.name,
                    industry_match=True,
                    location_match=True,
                )
            ]

    MultiLocationProvider.calls = []
    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "")
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", MultiLocationProvider)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Multiple city test",
            industry="HVAC",
            location="United States",
        )
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=2)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(
        job_id,
        SessionLocal,
        ["Houston, TX, USA", "Dallas, TX, USA"],
        selected_providers=["OpenStreetMap / Overpass"],
    )

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(
            Lead.campaign_id == job.campaign_id
        ).all()

        assert MultiLocationProvider.calls == [
            "Houston, TX, USA",
            "Dallas, TX, USA",
        ]
        assert job.status == "completed"
        assert job.discovered_count == 2
        assert len(leads) == 2
        assert {lead.city for lead in leads} == {"Houston", "Dallas"}
        assert all(
            log["location"] in MultiLocationProvider.calls
            for log in job.provider_logs
            if log.get("location")
        )



def test_foursquare_auth_failure_stops_remaining_campaign_searches(monkeypatch):
    calls = []

    class UnauthorizedFoursquare(FakeProvider):
        name = "Foursquare Places"

        @classmethod
        def supports_industry(cls, industry):
            return True

        @classmethod
        def industry_search_key(cls, industry):
            return industry.casefold().strip()

        def search(self, industry, location, limit):
            calls.append((industry, location))
            raise FoursquareAuthenticationError(
                "Foursquare Places rejected FOURSQUARE_API_KEY (HTTP 401)."
            )

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "configured-but-invalid")
    monkeypatch.setattr(discovery, "FoursquareProvider", UnauthorizedFoursquare)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Foursquare credential circuit breaker",
            industry="Home Services",
            location="Houston, Texas",
            targeting={
                "industries": [
                    "HVAC Contractors", "Heating Contractors",
                    "Roofing Contractors", "Plumbing Contractors",
                ],
                "cities": ["Houston", "Dallas", "Austin"],
                "states": ["Texas"],
                "country": "United States",
            },
        )
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=50)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(
        job_id,
        SessionLocal,
        selected_providers=["Foursquare Places"],
    )

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert len(calls) == 1
        assert job.status == "failed"
        assert any(
            log.get("status") == "error"
            and "HTTP 401" in log.get("message", "")
            for log in job.provider_logs
        )
        assert any(
            log.get("status") == "skipped"
            and "Replace FOURSQUARE_API_KEY" in log.get("message", "")
            for log in job.provider_logs
        )


def test_successful_empty_provider_completes_run_despite_fallback_errors(monkeypatch):
    class A(FakeProvider):
        name = "Geoapify"
        results = []
        error = None

    class B(FakeProvider):
        name = "Foursquare"
        results = []
        error = "temporary failure"

    class C(FakeProvider):
        name = "OSM"
        results = []
        error = "timeout"

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", A)
    monkeypatch.setattr(discovery, "FoursquareProvider", B)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", C)

    with SessionLocal() as db:
        campaign = Campaign(name="Empty results", industry="IT Services", location="Houston")
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=5)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert job.status == "completed"
        assert job.discovered_count == 0
        assert job.error_message is None
        assert any(log["status"] in {"success", "no_data"} for log in job.provider_logs)
        assert any(log["status"] == "error" for log in job.provider_logs)


def test_saved_targeting_drives_discovery(monkeypatch):
    class TargetingProvider:
        name = "Targeting Geoapify"
        calls = []

        def search(self, industry, location, limit):
            self.calls.append((industry, location))

            city = location.split(",")[0]

            return [
                DiscoveryResult(
                    company_name=f"{industry} Prospect {city}",
                    website=f"https://{industry.lower()}-{city.lower()}.example",
                    industry=industry,
                    city=city,
                    description="Prospect business",
                    source_name=self.name,
                    industry_match=True,
                    location_match=True,
                ),
                DiscoveryResult(
                    company_name=f"{industry} Prospect Without Website {city}",
                    website=None,
                    industry=industry,
                    city=city,
                    description="Prospect business",
                    source_name=self.name,
                    industry_match=True,
                    location_match=True,
                ),
                DiscoveryResult(
                    company_name=f"{industry} Competitor Prospect {city}",
                    website=f"https://competitor-{industry.lower()}-{city.lower()}.example",
                    industry=industry,
                    city=city,
                    description="Prospect competitor",
                    source_name=self.name,
                    industry_match=True,
                    location_match=True,
                ),
            ][:limit]

    class EmptyOSM:
        name = "Empty OSM"

        def search(self, industry, location, limit):
            return []

    TargetingProvider.calls = []

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "")
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")
    monkeypatch.setattr(discovery, "GeoapifyProvider", TargetingProvider)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", EmptyOSM)
    monkeypatch.setattr(
        discovery,
        "enrich_candidates",
        lambda candidates, **kwargs: {
            "attempted": 0,
            "enriched": 0,
            "errors": 0,
            "skipped": 0,
        },
    )

    targeting = {
        "country": "United States",
        "states": ["Texas"],
        "cities": ["Austin", "Dallas"],
        "zip_codes": ["78701"],
        "industries": ["Healthcare", "FinTech"],
        "keywords": ["prospect"],
        "excluded_keywords": ["competitor"],
        "require_website": True,
        "max_decision_makers_per_company": 3,
    }

    with SessionLocal() as db:
        campaign = Campaign(
            name="Saved targeting test",
            industry="General",
            location="United States",
            targeting=targeting,
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=20,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(
            Lead.campaign_id == job.campaign_id
        ).all()

        assert job.status == "completed"
        assert job.discovered_count == 6
        assert len(leads) == 6

        assert len(TargetingProvider.calls) == 6
        assert {call[0] for call in TargetingProvider.calls} == {
            "Healthcare", "FinTech"
        }
        assert {call[1] for call in TargetingProvider.calls} == {
            "Austin, Texas, United States",
            "Dallas, Texas, United States",
            "78701, Texas, United States",
        }

        assert all(lead.website for lead in leads)
        assert all("Competitor" not in lead.company_name for lead in leads)
        assert all("Without Website" not in lead.company_name for lead in leads)

        filter_log = next(
            log for log in job.provider_logs
            if log.get("provider") == "Campaign Target Filters"
        )
        assert filter_log["missing_website"] == 6
        assert filter_log["excluded_keyword"] == 6


def test_included_keywords_are_soft_when_provider_category_matches(monkeypatch):
    candidate = DiscoveryResult(
        company_name="Northside Climate Systems",
        website="https://northside-climate.example",
        industry="hvac_service",
        city="Austin",
        description="Residential and commercial heating, ventilation and cooling",
        source_name="Category provider",
        industry_match=True,
        location_match=True,
    )

    class CategoryProvider(FakeProvider):
        name = "Category provider"
        results = [candidate]
        error = None
        @classmethod
        def supports_industry(cls, industry):
            return True
        @classmethod
        def industry_search_key(cls, industry):
            return industry.casefold().strip()

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "")
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")
    monkeypatch.setattr(discovery, "GeoapifyProvider", CategoryProvider)
    monkeypatch.setattr(
        discovery,
        "enrich_candidates",
        lambda candidates, **kwargs: {"attempted": 0, "enriched": 0, "errors": 0, "skipped": 0},
    )

    with SessionLocal() as db:
        campaign = Campaign(
            name="HVAC keyword fallback",
            industry="HVAC",
            location="Austin, Texas",
            targeting={
                "industries": ["HVAC"],
                "keywords": ["air conditioning contractor", "furnace repair"],
                "excluded_keywords": ["supplier"],
            },
        )
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=10)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(Lead.campaign_id == job.campaign_id).all()
        assert job.status == "completed"
        assert len(leads) == 1
        assert leads[0].company_name == "Northside Climate Systems"
        filter_log = next(
            log for log in job.provider_logs
            if log.get("provider") == "Campaign Target Filters"
        )
        assert filter_log["keyword_mismatch"] == 1


def test_later_provider_stronger_candidate_wins_campaign_limit(monkeypatch):
    weak = DiscoveryResult(
        company_name="Weak HVAC Directory Listing",
        website="https://weak-hvac.example",
        city="Houston",
        source_name="Weak Directory",
        industry_match=False,
        location_match=False,
    )

    strong = DiscoveryResult(
        company_name="Strong HVAC Company",
        website="https://strong-hvac.example",
        city="Houston",
        phones=["281-555-0199"],
        emails=["sales@strong-hvac.example"],
        description="HVAC installation, repair and maintenance services.",
        source_name="Strong Directory",
        industry_match=True,
        location_match=True,
    )

    class ProviderA(FakeProvider):
        name = "A"
        results = [weak]
        error = None

    class ProviderB(FakeProvider):
        name = "B"
        results = [strong]
        error = None

    class ProviderC(FakeProvider):
        name = "C"
        results = []
        error = None

    monkeypatch.setattr(
        discovery.settings,
        "geoapify_api_key",
        "test-geo-key",
    )
    monkeypatch.setattr(
        discovery.settings,
        "foursquare_api_key",
        "test-fsq-key",
    )
    monkeypatch.setattr(
        discovery.settings,
        "getprospect_api_key",
        "test-getprospect-key",
    )
    monkeypatch.setattr(
        discovery,
        "GeoapifyProvider",
        ProviderA,
    )
    monkeypatch.setattr(
        discovery,
        "FoursquareProvider",
        ProviderB,
    )
    monkeypatch.setattr(
        discovery,
        "OpenStreetMapProvider",
        ProviderC,
    )

    getprospect_candidates = []

    class FakeGetProspectProvider:
        def enrich_candidates(self, candidates, **kwargs):
            getprospect_candidates.extend(
                candidate["company_name"]
                for candidate in candidates
            )

            return {
                "attempted": len(candidates),
                "companies_matched": 0,
                "people_found": 0,
                "errors": 0,
                "skipped": 0,
                "cache_hits": 0,
                "cache_misses": 0,
                "api_requests": 0,
            }

    monkeypatch.setattr(
        discovery,
        "GetProspectProvider",
        FakeGetProspectProvider,
    )

    monkeypatch.setattr(
        discovery,
        "enrich_candidates",
        lambda candidates, **kwargs: {
            "attempted": 0,
            "enriched": 0,
            "errors": 0,
            "skipped": 0,
        },
    )

    with SessionLocal() as db:
        campaign = Campaign(
            name="Provider quality ranking integration",
            industry="HVAC",
            location="Houston, TX",
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=1,
        )
        db.add(job)
        db.commit()
        job_id = job.id
        campaign_id = campaign.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass", "Overture Maps"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)

        leads = db.query(Lead).filter(
            Lead.campaign_id == campaign_id
        ).all()

        assert job.status == "completed"

        # Both providers contributed before the campaign limit was applied.
        assert job.discovered_count == 2

        # Only one company was selected and inserted.
        assert job.inserted_count == 1
        assert job.updated_count == 0
        assert len(leads) == 1

        # The stronger result from Provider B wins.
        assert leads[0].company_name == "Strong HVAC Company"
        assert leads[0].score >= 70

        # GetProspect receives only the selected company.
        assert getprospect_candidates == ["Strong HVAC Company"]

        assert job.providers_used == [
            "A",
            "B",
            "C",
            "Overture Maps",
        ]

def test_website_cache_persists_across_discovery_campaigns(monkeypatch):
    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "")
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")

    monkeypatch.setattr(
        website_enrichment.settings,
        "website_enrichment_enabled",
        True,
    )
    monkeypatch.setattr(
        website_enrichment.settings,
        "website_enrichment_max_leads",
        12,
    )
    monkeypatch.setattr(
        website_enrichment.settings,
        "website_enrichment_cache_ttl_days",
        30,
    )

    company = DiscoveryResult(
        company_name="Acme HVAC",
        website="https://acme-cache.example",
        city="Houston",
        description="HVAC installation and maintenance services.",
        source_name="Website Cache Test Provider",
        industry_match=True,
        location_match=True,
    )

    class WebsiteProvider(FakeProvider):
        name = "Website Cache Test Provider"
        results = [company]
        error = None

    monkeypatch.setattr(
        discovery,
        "OpenStreetMapProvider",
        WebsiteProvider,
    )

    crawl_calls = []

    def fake_website_crawl(candidate):
        crawl_calls.append(candidate["company_name"])

        return {
            "emails": ["owner@acme-cache.example"],
            "phones": ["2815550199"],
            "decision_makers": [{
                "name": "Jane Smith",
                "title": "Owner",
                "linkedin_url": None,
                "confidence": 0.95,
                "source": "public_company_website_html",
            }],
            "description": "HVAC installation and maintenance services.",
        }

    monkeypatch.setattr(
        website_enrichment,
        "_enrich_one",
        fake_website_crawl,
    )

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    test_session_factory = sessionmaker(bind=engine)

    def create_job(campaign_name):
        with test_session_factory() as db:
            campaign = Campaign(
                name=campaign_name,
                industry="HVAC",
                location="Houston, TX",
            )
            db.add(campaign)
            db.flush()

            job = DiscoveryJob(
                campaign_id=campaign.id,
                requested_limit=5,
            )
            db.add(job)
            db.commit()

            return job.id, campaign.id

    first_job_id, first_campaign_id = create_job("Cache Campaign One")

    discovery.run_discovery_job(
        first_job_id,
        test_session_factory,
        selected_providers=["OpenStreetMap / Overpass"],
    )

    with test_session_factory() as db:
        first_job = db.get(DiscoveryJob, first_job_id)
        first_lead = db.scalar(
            select(Lead).where(
                Lead.campaign_id == first_campaign_id
            )
        )

        assert first_job.status == "completed"
        assert first_lead is not None
        assert first_lead.emails == ["owner@acme-cache.example"]
        assert first_lead.decision_makers[0]["name"] == "Jane Smith"

        first_cache_log = next(
            log for log in first_job.provider_logs
            if log.get("provider") == "Company Website Enrichment"
        )

        assert first_cache_log["cache_saved"] == 1
        assert first_cache_log["network_attempted"] == 1

    second_job_id, second_campaign_id = create_job("Cache Campaign Two")

    discovery.run_discovery_job(
        second_job_id,
        test_session_factory,
        selected_providers=["OpenStreetMap / Overpass"],
    )

    with test_session_factory() as db:
        second_job = db.get(DiscoveryJob, second_job_id)
        second_lead = db.scalar(
            select(Lead).where(
                Lead.campaign_id == second_campaign_id
            )
        )

        cache_records = db.scalars(
            select(WebsiteEnrichmentCache)
        ).all()

        assert second_job.status == "completed"
        assert second_lead is not None
        assert second_lead.emails == ["owner@acme-cache.example"]
        assert second_lead.decision_makers[0]["name"] == "Jane Smith"

        second_cache_log = next(
            log for log in second_job.provider_logs
            if log.get("provider") == "Company Website Enrichment"
        )

        assert second_cache_log["cache_hits"] == 1
        assert second_cache_log["network_attempted"] == 0
        assert len(cache_records) == 1

    # The website crawler must have run only during the first campaign.
    assert crawl_calls == ["Acme HVAC"]

    engine.dispose()


def _run_identity_matching_campaign(monkeypatch, results_a, results_b, results_c=None):
    class ProviderA(FakeProvider):
        name = "Identity Provider A"
        error = None

    class ProviderB(FakeProvider):
        name = "Identity Provider B"
        error = None

    class ProviderC(FakeProvider):
        name = "Identity Provider C"
        error = None

    ProviderA.results = results_a
    ProviderB.results = results_b
    ProviderC.results = results_c or []

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")
    monkeypatch.setattr(discovery.settings, "website_enrichment_enabled", False)

    monkeypatch.setattr(discovery, "GeoapifyProvider", ProviderA)
    monkeypatch.setattr(discovery, "FoursquareProvider", ProviderB)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", ProviderC)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Cross-provider identity test",
            industry="HVAC",
            location="Austin, Texas, USA",
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=20,
        )
        db.add(job)
        db.commit()

        campaign_id = campaign.id
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)

        leads = db.scalars(
            select(Lead).where(Lead.campaign_id == campaign_id)
        ).all()

        result = {
            "status": job.status,
            "discovered_count": job.discovered_count,
            "inserted_count": job.inserted_count,
            "updated_count": job.updated_count,
            "leads": [
                {
                    "company_name": lead.company_name,
                    "website": lead.website,
                    "domain": lead.domain,
                    "city": lead.city,
                    "phones": lead.phones,
                    "emails": lead.emails,
                    "source_names": lead.source_names,
                }
                for lead in leads
            ],
        }

        campaign = db.get(Campaign, campaign_id)
        if campaign is not None:
            db.delete(campaign)
            db.commit()

    return result


def test_missing_website_matches_company_with_domain(monkeypatch):
    without_website = DiscoveryResult(
        company_name="ABC Heating LLC",
        city="Austin",
        phones=["+1 512 555 0100"],
        source_name="No Website Source",
        industry_match=True,
        location_match=True,
    )

    with_website = DiscoveryResult(
        company_name="ABC Heating",
        website="https://www.abcheating.example/about",
        city="Austin",
        emails=["info@abcheating.example"],
        source_name="Website Source",
        industry_match=True,
        location_match=True,
    )

    result = _run_identity_matching_campaign(
        monkeypatch,
        [without_website],
        [with_website],
    )

    assert result["status"] == "completed"
    assert result["discovered_count"] == 1
    assert result["inserted_count"] == 1
    assert len(result["leads"]) == 1

    lead = result["leads"][0]

    assert lead["website"] == "https://www.abcheating.example/about"
    assert lead["domain"] == "abcheating.example"
    assert lead["phones"] == ["+1 512 555 0100"]
    assert lead["emails"] == ["info@abcheating.example"]
    assert set(lead["source_names"]) == {
        "No Website Source",
        "Website Source",
    }


def test_same_company_name_and_city_with_different_domains_stays_separate(monkeypatch):
    first = DiscoveryResult(
        company_name="ABC Heating LLC",
        website="https://abc-heating-one.example",
        city="Austin",
        source_name="Provider A",
        industry_match=True,
        location_match=True,
    )

    second = DiscoveryResult(
        company_name="ABC Heating",
        website="https://abc-heating-two.example",
        city="Austin",
        source_name="Provider B",
        industry_match=True,
        location_match=True,
    )

    result = _run_identity_matching_campaign(
        monkeypatch,
        [first],
        [second],
    )

    assert result["status"] == "completed"
    assert result["discovered_count"] == 2
    assert len(result["leads"]) == 2
    assert {
        lead["domain"] for lead in result["leads"]
    } == {
        "abc-heating-one.example",
        "abc-heating-two.example",
    }


def test_ambiguous_no_website_candidate_is_not_merged_into_different_domains(monkeypatch):
    first = DiscoveryResult(
        company_name="ABC Heating",
        website="https://abc-heating-one.example",
        city="Austin",
        source_name="Provider A",
        industry_match=True,
        location_match=True,
    )

    second = DiscoveryResult(
        company_name="ABC Heating LLC",
        website="https://abc-heating-two.example",
        city="Austin",
        source_name="Provider B",
        industry_match=True,
        location_match=True,
    )

    ambiguous = DiscoveryResult(
        company_name="ABC Heating",
        city="Austin",
        phones=["+1 512 555 0100"],
        source_name="Provider C",
        industry_match=True,
        location_match=True,
    )

    result = _run_identity_matching_campaign(
        monkeypatch,
        [first],
        [second],
        [ambiguous],
    )

    assert result["status"] == "completed"
    assert result["discovered_count"] == 3
    assert len(result["leads"]) == 3

    ambiguous_leads = [
        lead for lead in result["leads"]
        if lead["website"] is None
    ]

    assert len(ambiguous_leads) == 1
    assert ambiguous_leads[0]["phones"] == ["+1 512 555 0100"]
    assert ambiguous_leads[0]["source_names"] == ["Provider C"]


def test_existing_lead_without_website_is_updated_by_later_discovery(monkeypatch):
    class MutableProvider(FakeProvider):
        name = "Mutable Identity Provider"
        results = []
        error = None

    class EmptyProvider(FakeProvider):
        results = []
        error = None

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "")
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")
    monkeypatch.setattr(discovery.settings, "website_enrichment_enabled", False)

    monkeypatch.setattr(discovery, "GeoapifyProvider", MutableProvider)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", EmptyProvider)

    first = DiscoveryResult(
        company_name="North Austin Heating LLC",
        city="Austin",
        phones=["+1 512 555 0100"],
        source_name="Initial Provider",
        industry_match=True,
        location_match=True,
    )

    MutableProvider.results = [first]

    with SessionLocal() as db:
        campaign = Campaign(
            name="Existing lead identity update",
            industry="HVAC",
            location="Austin, Texas, USA",
        )
        db.add(campaign)
        db.flush()

        first_job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=10,
        )
        db.add(first_job)
        db.commit()

        campaign_id = campaign.id
        first_job_id = first_job.id

    discovery.run_discovery_job(first_job_id, SessionLocal, selected_providers=["Geoapify", "OpenStreetMap / Overpass"])

    second = DiscoveryResult(
        company_name="North Austin Heating",
        website="https://northaustinheating.example",
        city="Austin",
        emails=["info@northaustinheating.example"],
        source_name="Later Provider",
        industry_match=True,
        location_match=True,
    )

    MutableProvider.results = [second]

    with SessionLocal() as db:
        second_job = DiscoveryJob(
            campaign_id=campaign_id,
            requested_limit=10,
        )
        db.add(second_job)
        db.commit()
        second_job_id = second_job.id

    discovery.run_discovery_job(second_job_id, SessionLocal, selected_providers=["Geoapify", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        second_job = db.get(DiscoveryJob, second_job_id)

        leads = db.scalars(
            select(Lead).where(Lead.campaign_id == campaign_id)
        ).all()

        assert second_job.status == "completed"
        assert second_job.inserted_count == 0
        assert second_job.updated_count == 1

        assert len(leads) == 1
        assert leads[0].website == "https://northaustinheating.example"
        assert leads[0].domain == "northaustinheating.example"
        assert leads[0].emails == ["info@northaustinheating.example"]
        assert set(leads[0].source_names) == {
            "Initial Provider",
            "Later Provider",
        }

        campaign = db.get(Campaign, campaign_id)
        if campaign is not None:
            db.delete(campaign)
            db.commit()



def test_leads_are_persisted_before_next_provider_runs(monkeypatch):
    first = DiscoveryResult(
        company_name="Incremental Save HVAC",
        website="https://incremental-save.example",
        city="Houston",
        source_name="Provider A",
        industry_match=True,
        location_match=True,
    )

    class ProviderA(FakeProvider):
        name = "Provider A"
        results = [first]
        error = None

    class ProviderB(FakeProvider):
        name = "Provider B"
        results = []
        error = None

        def search(self, industry, location, limit):
            with SessionLocal() as check_db:
                saved = check_db.query(Lead).filter(
                    Lead.company_name == "Incremental Save HVAC"
                ).first()

                assert saved is not None, (
                    "Provider A's lead must be committed before Provider B starts."
                )

            return []

    class ProviderC(FakeProvider):
        name = "Provider C"
        results = []
        error = None

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", ProviderA)
    monkeypatch.setattr(discovery, "FoursquareProvider", ProviderB)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", ProviderC)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Incremental persistence test",
            industry="HVAC",
            location="Houston, TX",
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=5,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(
            Lead.campaign_id == job.campaign_id
        ).all()

        assert job.status == "completed"
        assert job.inserted_count == 1
        assert len(leads) == 1


def test_supplier_industry_match_is_recalculated_and_persisted(monkeypatch):
    supplier = DiscoveryResult(
        company_name="Aces AC Supply",
        website="https://aces-supply.example",
        industry="Heating, Ventilating and Air Conditioning Contractor",
        city="Austin",
        source_name="Provider A",
        industry_match=True,
        location_match=True,
    )

    campaign_id_holder = {}

    class ProviderA(FakeProvider):
        name = "Provider A"
        results = [supplier]
        error = None

    class ProviderB(FakeProvider):
        name = "Provider B"
        results = []
        error = None

        def search(self, industry, location, limit):
            # Provider A's incremental save must already contain
            # the classifier's result, not the provider's raw True.
            with SessionLocal() as check_db:
                saved = check_db.scalar(
                    select(Lead).where(
                        Lead.campaign_id == campaign_id_holder["id"],
                        Lead.company_name == "Aces AC Supply",
                    )
                )

                assert saved is not None, (
                    "Provider A's lead must be saved before Provider B starts."
                )
                assert saved.industry_match is False, (
                    "Supplier classification must be persisted as False "
                    "during incremental saving."
                )

            return []

    class ProviderC(FakeProvider):
        name = "Provider C"
        results = []
        error = None

    monkeypatch.setattr(discovery.settings, "geoapify_api_key", "test-geo-key")
    monkeypatch.setattr(discovery.settings, "foursquare_api_key", "test-fsq-key")
    monkeypatch.setattr(discovery, "GeoapifyProvider", ProviderA)
    monkeypatch.setattr(discovery, "FoursquareProvider", ProviderB)
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", ProviderC)

    with SessionLocal() as db:
        campaign = Campaign(
            name="Industry persistence regression",
            industry="HVAC",
            location="Austin, TX",
            targeting={
                "industries": ["HVAC"],
                "sub_industries": ["Repairing ACs"],
            },
        )
        db.add(campaign)
        db.flush()

        job = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=5,
        )
        db.add(job)
        db.commit()

        campaign_id = campaign.id
        job_id = job.id
        campaign_id_holder["id"] = campaign_id

    try:
        discovery.run_discovery_job(job_id, SessionLocal, selected_providers=["Geoapify", "Foursquare Places", "OpenStreetMap / Overpass"])

        with SessionLocal() as db:
            job = db.get(DiscoveryJob, job_id)
            leads = db.scalars(
                select(Lead).where(Lead.campaign_id == campaign_id)
            ).all()

            assert job.status == "completed", job.error_message
            assert len(leads) == 1
            assert leads[0].company_name == "Aces AC Supply"
            assert leads[0].industry_match is False
            assert leads[0].status == "company_only"

    finally:
        with SessionLocal() as db:
            campaign = db.get(Campaign, campaign_id)
            if campaign is not None:
                db.delete(campaign)
                db.commit()



def test_openstreetmap_stops_after_transient_upstream_failure(monkeypatch):
    class TransientOSM:
        name = "OpenStreetMap / Overpass"
        calls = []

        def search(self, industry, location, limit):
            self.calls.append((industry, location))
            raise discovery.OpenStreetMapTransientError("HTTP 504 Gateway Timeout")

    TransientOSM.calls = []
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", TransientOSM)
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")

    locations = [
        "Austin, Texas, USA",
        "Dallas, Texas, USA",
        "Houston, Texas, USA",
        "San Antonio, Texas, USA",
        "El Paso, Texas, USA",
    ]

    with SessionLocal() as db:
        campaign = Campaign(
            name="OSM transient failure",
            industry="HVAC",
            location="United States",
        )
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=50)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(
        job_id,
        SessionLocal,
        search_locations=locations,
        selected_providers=["OpenStreetMap / Overpass"],
    )

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert len(TransientOSM.calls) == 1
        assert any(
            entry.get("status") == "error"
            and "HTTP 504" in entry.get("message", "")
            for entry in job.provider_logs
        )
        assert any(
            entry.get("status") == "skipped"
            and "upstream timeout or rate limit" in entry.get("message", "")
            for entry in job.provider_logs
        )


def test_openstreetmap_caps_broad_campaign_at_six_searches(monkeypatch):
    class RecordingOSM:
        name = "OpenStreetMap / Overpass"
        calls = []

        def search(self, industry, location, limit):
            self.calls.append((industry, location))
            return []

    RecordingOSM.calls = []
    monkeypatch.setattr(discovery, "OpenStreetMapProvider", RecordingOSM)
    monkeypatch.setattr(discovery.settings, "getprospect_api_key", "")

    locations = [
        "Austin, Texas, USA",
        "Dallas, Texas, USA",
        "Houston, Texas, USA",
        "San Antonio, Texas, USA",
        "El Paso, Texas, USA",
        "Fort Worth, Texas, USA",
        "Arlington, Texas, USA",
    ]

    with SessionLocal() as db:
        campaign = Campaign(
            name="OSM broad campaign cap",
            industry="HVAC",
            location="United States",
        )
        db.add(campaign)
        db.flush()
        job = DiscoveryJob(campaign_id=campaign.id, requested_limit=50)
        db.add(job)
        db.commit()
        job_id = job.id

    discovery.run_discovery_job(
        job_id,
        SessionLocal,
        search_locations=locations,
        selected_providers=["OpenStreetMap / Overpass"],
    )

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert len(RecordingOSM.calls) == 6
        assert any(
            entry.get("status") == "skipped"
            and "Stopped after 6 searches" in entry.get("message", "")
            for entry in job.provider_logs
        )


def test_other_primary_industry_does_not_become_a_search_category():
    campaign = SimpleNamespace(
        industry="Other",
        targeting={
            "industries": ["Roofing", "HVAC", "Plumbing", "Electrical"],
            "sub_industries": ["Residential Roofing", "Air Conditioning"],
        },
    )

    assert discovery._campaign_search_industries(campaign) == [
        "Roofing",
        "HVAC",
        "Plumbing",
        "Electrical",
        "Residential Roofing",
        "Air Conditioning",
    ]


def test_overture_provider_budget_counts_unique_category_mappings():
    industries = [
        "Roofing", "Residential Roofing", "Commercial Roofing",
        "HVAC", "HVAC Contractors", "Air Conditioning", "Heating",
        "Plumbing", "Residential Plumbing", "Commercial Plumbing",
        "Electrical", "Electrical Contractors", "Home Services",
    ]

    keys = discovery._provider_industry_search_keys(
        OvertureProvider,
        industries,
    )

    # Roofing, HVAC, plumbing, electrical, and the broad home-services union.
    assert len(keys) == 5


def test_overture_category_deduplication_is_scoped_to_each_city():
    houston_roofing = discovery._provider_search_identity(
        OvertureProvider,
        "Roofing",
        "Houston, Texas, United States",
    )
    houston_residential_roofing = discovery._provider_search_identity(
        OvertureProvider,
        "Residential Roofing",
        "Houston, Texas, United States",
    )
    dallas_roofing = discovery._provider_search_identity(
        OvertureProvider,
        "Roofing",
        "Dallas, Texas, United States",
    )

    # Aliases deduplicate in the same city, but Houston and Dallas both run.
    assert houston_roofing == houston_residential_roofing
    assert houston_roofing != dallas_roofing


def test_provider_search_identity_falls_back_to_industry_and_location():
    class GenericProvider:
        pass

    assert discovery._provider_search_identity(
        GenericProvider(),
        "HVAC",
        " Houston, Texas ",
    ) == ("hvac", "houston, texas")

def test_api_restart_finishes_cancelled_jobs_and_fails_unfinished_jobs():
    from app.main import recover_interrupted_discovery_jobs

    with SessionLocal() as db:
        campaign = Campaign(
            name="Restart cancellation recovery",
            industry="Electrical",
            location="Houston, TX",
        )
        db.add(campaign)
        db.flush()
        cancelled = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=4,
            status="cancelling",
        )
        running = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=50,
            status="running",
        )
        queued = DiscoveryJob(
            campaign_id=campaign.id,
            requested_limit=10,
            status="queued",
        )
        db.add_all([cancelled, running, queued])
        db.commit()
        cancelled_id, running_id, queued_id = (
            cancelled.id,
            running.id,
            queued.id,
        )

        recover_interrupted_discovery_jobs(db)

        db.expire_all()
        assert db.get(DiscoveryJob, cancelled_id).status == "cancelled"
        assert db.get(DiscoveryJob, cancelled_id).error_message is None
        assert db.get(DiscoveryJob, running_id).status == "failed"
        assert db.get(DiscoveryJob, queued_id).status == "failed"
        assert db.get(DiscoveryJob, cancelled_id).finished_at is not None

