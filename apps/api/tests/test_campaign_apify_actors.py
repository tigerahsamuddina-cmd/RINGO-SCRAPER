from fastapi.testclient import TestClient

from app.main import app


ACTOR_PAYLOAD = {
    "actor_id": "trusted-builder~business-directory",
    "title": "Business Directory Extractor",
    "name": "business-directory",
    "username": "trusted-builder",
    "actor_url": "https://apify.com/trusted-builder/business-directory",
    "description": "Extract public business directory records.",
    "categories": ["LEAD_GENERATION", "BUSINESS"],
    "pricing_model": "FREE",
    "total_runs": 0,
    "total_users": 1200,
    "modified_at": "2026-11-20T10:00:00Z",
    "rating": 4.8,
    "review_count": 42,
}


def _create_campaign(client):
    response = client.post("/api/campaigns", json={
        "name": "Actor shortlist test",
        "industry": "Business Services",
        "location": "United States",
    })
    assert response.status_code == 201
    return response.json()["id"]


def test_campaign_actor_shortlist_is_persistent_idempotent_and_campaign_scoped():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        other_campaign_id = _create_campaign(client)

        created = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=ACTOR_PAYLOAD,
        )
        assert created.status_code == 201
        first = created.json()
        assert first["campaign_id"] == campaign_id
        assert first["actor_id"] == ACTOR_PAYLOAD["actor_id"]
        assert first["selected_by_email"] == "test-owner@example.test"
        assert first["total_users"] == 1200

        listed = client.get(f"/api/campaigns/{campaign_id}/apify-actors")
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert listed.json()[0]["id"] == first["id"]

        # Re-saving the same Actor refreshes its snapshot rather than duplicating it.
        updated_payload = {**ACTOR_PAYLOAD, "title": "Updated Actor title"}
        updated = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=updated_payload,
        )
        assert updated.status_code == 201
        assert updated.json()["id"] == first["id"]
        assert updated.json()["title"] == "Updated Actor title"
        assert len(client.get(f"/api/campaigns/{campaign_id}/apify-actors").json()) == 1

        # A shortlist belongs to one campaign only.
        assert client.get(f"/api/campaigns/{other_campaign_id}/apify-actors").json() == []

        deleted = client.delete(
            f"/api/campaigns/{campaign_id}/apify-actors/{ACTOR_PAYLOAD['actor_id']}"
        )
        assert deleted.status_code == 204
        assert client.get(f"/api/campaigns/{campaign_id}/apify-actors").json() == []


def test_campaign_actor_shortlist_rejects_non_apify_urls_and_limits_missing_campaign():
    with TestClient(app) as client:
        campaign_id = _create_campaign(client)
        unsafe_payload = {**ACTOR_PAYLOAD, "actor_url": "https://example.com/not-an-apify-actor"}
        rejected = client.post(
            f"/api/campaigns/{campaign_id}/apify-actors",
            json=unsafe_payload,
        )
        assert rejected.status_code == 422

        missing = client.get("/api/campaigns/999999/apify-actors")
        assert missing.status_code == 404
