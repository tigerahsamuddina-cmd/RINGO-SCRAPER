from fastapi.testclient import TestClient
from app.main import app


def test_health_endpoint():
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_campaign_create_and_list():
    with TestClient(app) as client:
        created = client.post("/api/campaigns", json={
            "name": "Test HVAC Campaign",
            "industry": "HVAC",
            "location": "Houston, TX, USA",
            "description": "Automated test campaign",
        })
        assert created.status_code == 201
        campaign_id = created.json()["id"]
        listed = client.get("/api/campaigns")
        assert listed.status_code == 200
        assert any(item["id"] == campaign_id for item in listed.json())
        summary = client.get("/api/dashboard/summary")
        assert summary.status_code == 200
        assert summary.json()["campaigns"] == 1


def test_dashboard_counts_leads_with_public_contacts():
    from app.db.session import SessionLocal
    from app.models import Campaign, Lead

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(name="Contact count test", industry="Plumbing", location="Houston, TX")
            db.add(campaign)
            db.flush()
            db.add(Lead(
                campaign_id=campaign.id,
                dedupe_key="domain:contact-test.example",
                company_name="Contact Test Plumbing",
                website="https://contact-test.example",
                domain="contact-test.example",
                phones=["2815550100"],
                emails=["hello@contact-test.example"],
                source_names=["test"],
                source_urls=[],
                decision_makers=[],
                validation_notes=[],
                industry_match=True,
                location_match=True,
                score=55,
                status="needs_review",
            ))
            db.commit()
        summary = client.get("/api/dashboard/summary")
    assert summary.status_code == 200
    assert summary.json()["with_email"] == 1
    assert summary.json()["with_phone"] == 1



def test_provider_catalog_distinguishes_implemented_and_planned_integrations():
    from app.api.routes.system import _provider_catalog

    catalog = _provider_catalog()
    by_name = {item["name"]: item for item in catalog}

    assert by_name["GetProspect People Search"]["implemented"] is True
    assert by_name["Apify Actors"]["implemented"] is True
    assert by_name["Apify Actors"]["execution_enabled"] is False
    assert by_name["Hunter.io"]["implemented"] is True
    assert by_name["Hunter.io"]["status"] == "needs_credentials"
    for provider in ("Prospeo", "Findymail", "Dropcontact", "Snov.io", "Apollo"):
        assert by_name[provider]["implemented"] is True
        assert by_name[provider]["category"] == "Email discovery"
        assert by_name[provider]["configured"] is False
    assert by_name["OpenStreetMap / Overpass"]["configured"] is True
    assert all("credential_env" in item for item in catalog)
    assert all("capabilities" in item for item in catalog)


def test_campaign_update_replaces_profile_and_targeting_without_losing_leads():
    from app.db.session import SessionLocal
    from app.models import Lead

    with TestClient(app) as client:
        created = client.post("/api/campaigns", json={
            "name": "Original Campaign",
            "industry": "Healthcare",
            "location": "United States",
            "description": "Original description",
        })
        assert created.status_code == 201
        campaign_id = created.json()["id"]

        with SessionLocal() as db:
            db.add(Lead(
                campaign_id=campaign_id,
                dedupe_key="domain:kept-lead.example",
                company_name="Kept Lead",
                website="https://kept-lead.example",
                domain="kept-lead.example",
                phones=[],
                emails=[],
                source_names=["test"],
                source_urls=[],
                decision_makers=[],
                validation_notes=[],
                industry_match=True,
                location_match=True,
                score=50,
                status="needs_review",
            ))
            db.commit()

        updated = client.put(f"/api/campaigns/{campaign_id}", json={
            "name": "Updated Texas Software",
            "industry": "Software",
            "location": "United States",
            "description": "Updated description",
            "targeting": {
                "country": "United States",
                "states": ["Texas"],
                "cities": ["Austin", "Dallas"],
                "keywords": ["SaaS", "Cloud"],
                "excluded_keywords": ["Recruitment"],
                "require_website": True,
                "company_sizes": ["11–50"],
                "decision_maker_departments": ["Executive", "Technology"],
                "decision_maker_titles": ["CEO", "CTO"],
                "max_decision_makers_per_company": 5,
            },
        })

        assert updated.status_code == 200
        body = updated.json()
        assert body["name"] == "Updated Texas Software"
        assert body["industry"] == "Software"
        assert body["description"] == "Updated description"
        assert body["targeting"]["states"] == ["Texas"]
        assert body["targeting"]["cities"] == ["Austin", "Dallas"]
        assert body["targeting"]["require_website"] is True
        assert body["targeting"]["max_decision_makers_per_company"] == 5

        leads = client.get(f"/api/campaigns/{campaign_id}/leads")
        assert leads.status_code == 200
        assert [lead["company_name"] for lead in leads.json()] == ["Kept Lead"]


def test_campaign_update_returns_404_for_unknown_campaign():
    with TestClient(app) as client:
        response = client.put("/api/campaigns/999999", json={
            "name": "Missing Campaign",
            "industry": "Software",
            "location": "United States",
        })
    assert response.status_code == 404


def test_provider_activity_tracks_api_calls_cache_hits_and_estimates():
    from datetime import datetime, timedelta, timezone
    from app.db.session import SessionLocal
    from app.models import Campaign, EmailFinderLookup, Lead

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="Provider activity test",
                industry="Software",
                location="United States",
            )
            db.add(campaign)
            db.flush()
            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key="domain:provider-activity.example",
                company_name="Provider Activity Test",
                website="https://provider-activity.example",
                domain="provider-activity.example",
                phones=[],
                emails=[],
                source_names=["test"],
                source_urls=[],
                decision_makers=[],
                validation_notes=[],
                industry_match=True,
                location_match=True,
                score=50,
                status="needs_review",
            )
            db.add(lead)
            db.flush()
            now = datetime.now(timezone.utc)
            db.add_all([
                EmailFinderLookup(
                    provider="hunter",
                    campaign_id=campaign.id,
                    lead_id=lead.id,
                    domain="provider-activity.example",
                    outcome="found",
                    cached=False,
                    estimated_credits=1,
                    estimated_credits_max=1,
                    duration_ms=420,
                    created_at=now,
                ),
                EmailFinderLookup(
                    provider="prospeo",
                    campaign_id=campaign.id,
                    lead_id=lead.id,
                    domain="provider-activity.example",
                    outcome="not_found",
                    cached=True,
                    estimated_credits=0,
                    estimated_credits_max=0,
                    duration_ms=2,
                    created_at=now - timedelta(minutes=1),
                ),
                EmailFinderLookup(
                    provider="dropcontact",
                    campaign_id=campaign.id,
                    lead_id=lead.id,
                    domain="provider-activity.example",
                    outcome="pending",
                    cached=False,
                    estimated_credits=0,
                    estimated_credits_max=0,
                    duration_ms=160,
                    created_at=now - timedelta(seconds=30),
                ),
            ])
            db.commit()

        response = client.get("/api/provider-activity?days=30")

    assert response.status_code == 200
    payload = response.json()
    assert payload["totals"]["lookups"] == 3
    assert payload["totals"]["api_calls"] == 2
    assert payload["totals"]["cache_hits"] == 1
    assert payload["totals"]["found"] == 1
    assert payload["totals"]["no_match"] == 1
    assert payload["totals"]["pending"] == 1
    assert payload["totals"]["pending_credit_lookups"] == 1
    assert payload["totals"]["estimated_credits"] == 1
    hunter = next(item for item in payload["providers"] if item["slug"] == "hunter")
    assert hunter["found"] == 1
    assert hunter["api_calls"] == 1
    dropcontact = next(item for item in payload["providers"] if item["slug"] == "dropcontact")
    assert dropcontact["pending_credit_lookups"] == 1
    pending = next(item for item in payload["recent"] if item["outcome"] == "pending")
    assert pending["estimated_credits"] is None
    assert pending["estimated_credits_max"] is None
    assert all("email" not in item and "person_name" not in item for item in payload["recent"])
