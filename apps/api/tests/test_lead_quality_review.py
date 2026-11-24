from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead
from app.services.auth import get_current_user


def _make_campaign_and_legacy_leads():
    with SessionLocal() as db:
        campaign = Campaign(
            name="Roofing data-quality test",
            industry="Roofing",
            location="United States",
            description="Find local roofing contractors.",
        )
        db.add(campaign)
        db.flush()

        manufacturer = Lead(
            campaign_id=campaign.id,
            dedupe_key="owens-corning-quality-test",
            company_name="Owens Corning",
            website="https://www.owenscorning.com/",
            industry="Building Materials",
            city="Jacksonville",
            region="FL",
            country="US",
            phones=["+19043503555"],
            emails=["your@email.com", "thierry@gmail.com"],
            decision_makers=[{"name": "Thierry Denis", "title": "CEO"}],
            industry_match=True,
            location_match=True,
            description="A manufacturer of roofing products and insulation.",
            score=100,
            status="qualified",
            validation_notes=[],
        )
        contractor = Lead(
            campaign_id=campaign.id,
            dedupe_key="local-roof-pros-quality-test",
            company_name="Local Roof Pros",
            website="https://localroofpros.example/",
            industry="Roofing",
            city="Jacksonville",
            region="FL",
            country="US",
            phones=["+19045550123"],
            emails=["info@localroofpros.com"],
            decision_makers=[{"name": "Alex Morgan", "title": "Owner"}],
            industry_match=True,
            location_match=True,
            description="Residential roof repair, roof replacement and roof inspections.",
            score=100,
            status="qualified",
            validation_notes=[],
        )
        db.add_all([manufacturer, contractor])
        db.commit()
        return campaign.id, manufacturer.id, contractor.id


def test_validate_campaign_cleans_legacy_emails_and_rescores_industry_fit():
    campaign_id, manufacturer_id, contractor_id = _make_campaign_and_legacy_leads()

    with TestClient(app) as client:
        response = client.post(f"/api/campaigns/{campaign_id}/validate")

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["companies_checked"] == 2
    assert result["invalid_emails_removed"] == 1
    assert result["personal_emails_flagged"] == 1
    assert result["industry_mismatches_found"] == 1

    with SessionLocal() as db:
        manufacturer = db.get(Lead, manufacturer_id)
        contractor = db.get(Lead, contractor_id)

        assert manufacturer.emails == ["thierry@gmail.com"]
        assert manufacturer.industry_match is False
        assert manufacturer.status == "company_only"
        assert manufacturer.score <= 44

        assert contractor.emails == ["info@localroofpros.com"]
        assert contractor.industry_match is True
        assert contractor.status == "qualified"


def test_list_leads_hides_legacy_placeholder_emails_before_persistence():
    campaign_id, manufacturer_id, _ = _make_campaign_and_legacy_leads()

    with TestClient(app) as client:
        response = client.get(f"/api/campaigns/{campaign_id}/leads")

    assert response.status_code == 200, response.text
    records = {item["id"]: item for item in response.json()}
    assert records[manufacturer_id]["emails"] == ["thierry@gmail.com"]
    assert records[manufacturer_id]["industry_match"] is False
    assert records[manufacturer_id]["status"] == "company_only"

    # The GET is deliberately read-only. The explicit review endpoint persists
    # the same cleanup after the owner chooses to run it.
    with SessionLocal() as db:
        manufacturer = db.get(Lead, manufacturer_id)
        assert "your@email.com" in manufacturer.emails


def test_non_owner_cannot_run_campaign_data_quality_review():
    campaign_id, manufacturer_id, _ = _make_campaign_and_legacy_leads()
    previous = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=42,
        email="member@example.test",
        display_name="Member",
        role="member",
        is_active=True,
    )

    try:
        with TestClient(app) as client:
            response = client.post(f"/api/campaigns/{campaign_id}/validate")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = previous

    assert response.status_code == 403
    with SessionLocal() as db:
        manufacturer = db.get(Lead, manufacturer_id)
        assert "your@email.com" in manufacturer.emails


def test_data_quality_review_is_blocked_during_discovery():
    campaign_id, manufacturer_id, _ = _make_campaign_and_legacy_leads()
    from app.models import DiscoveryJob

    # Create the active job after TestClient startup; startup marks interrupted
    # queued/running jobs as failed before request handling begins.
    with TestClient(app) as client:
        with SessionLocal() as db:
            db.add(DiscoveryJob(
                campaign_id=campaign_id,
                status="running",
                requested_limit=20,
            ))
            db.commit()

        response = client.post(f"/api/campaigns/{campaign_id}/validate")

    assert response.status_code == 409
    with SessionLocal() as db:
        manufacturer = db.get(Lead, manufacturer_id)
        assert "your@email.com" in manufacturer.emails
