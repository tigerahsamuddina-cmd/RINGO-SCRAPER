from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, DiscoveryJob, Lead
from app.services.auth import get_current_user


def create_campaign_with_leads(count: int = 3, active_job: bool = False):
    with SessionLocal() as db:
        campaign = Campaign(
            name="Bulk delete test",
            industry="Software",
            location="United States",
            description="Test campaign",
        )
        db.add(campaign)
        db.flush()

        lead_ids = []
        for index in range(count):
            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key=f"bulk-delete-{index}",
                company_name=f"Test Company {index}",
            )
            db.add(lead)
            db.flush()
            lead_ids.append(lead.id)

        if active_job:
            db.add(
                DiscoveryJob(
                    campaign_id=campaign.id,
                    status="running",
                    requested_limit=10,
                )
            )

        db.commit()
        return campaign.id, lead_ids


def test_owner_can_delete_only_selected_campaign_leads():
    campaign_id, lead_ids = create_campaign_with_leads()

    with TestClient(app) as client:
        response = client.request(
            "DELETE",
            f"/api/campaigns/{campaign_id}/leads",
            json={"ids": lead_ids[:2]},
        )

    assert response.status_code == 200, response.text
    assert response.json()["deleted_count"] == 2
    assert set(response.json()["deleted_ids"]) == set(lead_ids[:2])

    with SessionLocal() as db:
        remaining = list(
            db.scalars(
                select(Lead.id).where(Lead.campaign_id == campaign_id)
            ).all()
        )
    assert remaining == [lead_ids[2]]


def test_bulk_delete_rejects_ids_from_another_campaign():
    campaign_id, lead_ids = create_campaign_with_leads(count=1)
    other_campaign_id, _ = create_campaign_with_leads(count=1)

    with TestClient(app) as client:
        response = client.request(
            "DELETE",
            f"/api/campaigns/{campaign_id}/leads",
            json={"ids": [lead_ids[0], 999999]},
        )

    assert response.status_code == 404

    with SessionLocal() as db:
        assert db.get(Lead, lead_ids[0]) is not None
        assert db.get(Campaign, other_campaign_id) is not None


def test_bulk_delete_is_blocked_while_discovery_is_running():
    # Create the active job after the TestClient lifespan begins. The API
    # intentionally marks interrupted queued/running jobs as failed at startup.
    with TestClient(app) as client:
        campaign_id, lead_ids = create_campaign_with_leads(active_job=True)
        response = client.request(
            "DELETE",
            f"/api/campaigns/{campaign_id}/leads",
            json={"ids": lead_ids},
        )

    assert response.status_code == 409

    with SessionLocal() as db:
        assert len(
            list(
                db.scalars(
                    select(Lead.id).where(Lead.campaign_id == campaign_id)
                ).all()
            )
        ) == len(lead_ids)


def test_non_owner_cannot_bulk_delete_campaign_leads():
    campaign_id, lead_ids = create_campaign_with_leads(count=1)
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
            response = client.request(
                "DELETE",
                f"/api/campaigns/{campaign_id}/leads",
                json={"ids": lead_ids},
            )
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_user, None)
        else:
            app.dependency_overrides[get_current_user] = previous

    assert response.status_code == 403

    with SessionLocal() as db:
        assert db.get(Lead, lead_ids[0]) is not None
