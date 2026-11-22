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
    assert by_name["OpenStreetMap / Overpass"]["configured"] is True
    assert all("credential_env" in item for item in catalog)
    assert all("capabilities" in item for item in catalog)
