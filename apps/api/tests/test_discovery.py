from app.db.session import SessionLocal
from app.models import Campaign, DiscoveryJob, Lead
from app.services.providers.base import DiscoveryResult
import app.services.discovery as discovery


class FakeProvider:
    name = "Fake provider"
    results = []
    error = None

    def search(self, industry, location, limit):
        if self.error:
            raise RuntimeError(self.error)
        return self.results[:limit]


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

    discovery.run_discovery_job(job_id, SessionLocal)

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

    discovery.run_discovery_job(job_id, SessionLocal)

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

    discovery.run_discovery_job(job_id, SessionLocal)

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        leads = db.query(Lead).filter(
            Lead.campaign_id == job.campaign_id
        ).all()

        assert job.status == "completed"
        assert job.discovered_count == 1
        assert job.inserted_count == 1
        assert job.providers_used == ["A", "B", "C"]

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

    discovery.run_discovery_job(job_id, SessionLocal)

    with SessionLocal() as db:
        job = db.get(DiscoveryJob, job_id)
        assert job.status == "completed"
        assert job.discovered_count == 0
        assert job.error_message is None
        assert any(log["status"] == "success" for log in job.provider_logs)
        assert any(log["status"] == "error" for log in job.provider_logs)
