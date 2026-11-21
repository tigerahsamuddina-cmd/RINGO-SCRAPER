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
