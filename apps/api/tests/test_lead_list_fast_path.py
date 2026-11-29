"""Big imported campaigns page leads in the database instead of re-scoring every lead on each request."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.routes import campaigns as campaign_routes
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead

client = TestClient(app)


def _seed(count: int) -> int:
    with SessionLocal() as db:
        campaign = Campaign(name="Auto Owner Inbox", industry="Auto", location="United States", targeting={})
        db.add(campaign)
        db.flush()
        db.add_all([
            Lead(campaign_id=campaign.id, dedupe_key=f"shop-{i}", company_name=f"Shop {i:04d}", industry="Roofing" if i % 3 == 0 else "HVAC",
                 city="Austin" if i % 2 else "Dallas", region="TX", phones=[f"+1 512-555-{i:04d}"],
                 emails=[f"owner{i}@shop{i}.com"], decision_makers=[], score=i % 100,
                 outreach_note="Tier 1 - Owner" if i % 10 == 0 else "Tier 3 - Owner inbox")
            for i in range(count)
        ])
        db.commit()
        return campaign.id


def test_big_campaign_pages_in_database(monkeypatch):
    monkeypatch.setattr(campaign_routes, "LIST_FAST_PATH_MIN_LEADS", 50)
    campaign_id = _seed(120)
    first = client.get(f"/api/campaigns/{campaign_id}/leads?limit=20").json()
    second = client.get(f"/api/campaigns/{campaign_id}/leads?limit=20&offset=20").json()
    assert len(first) == 20 and len(second) == 20
    assert not {l["id"] for l in first} & {l["id"] for l in second}

    tier_one = client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&search=Tier 1").json()
    assert len(tier_one) == 12  # search also looks at the import notes (Tier, Segment…)
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&tier=1").json()) == 12
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&tier=3i").json()) == 108
    assert client.get(f"/api/campaigns/{campaign_id}/leads?tier=9").status_code == 422
    cities = client.get(f"/api/campaigns/{campaign_id}/cities").json()
    assert {c["city"]: c["count"] for c in cities} == {"Austin": 60, "Dallas": 60}
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&city=austin").json()) == 60
    industries = client.get(f"/api/campaigns/{campaign_id}/industries").json()
    assert industries == [{"industry": "HVAC", "count": 80}, {"industry": "Roofing", "count": 40}]
    austin_industries = client.get(f"/api/campaigns/{campaign_id}/industries?city=Austin").json()
    assert {i["industry"]: i["count"] for i in austin_industries} == {"HVAC": 40, "Roofing": 20}
    roofing_cities = client.get(f"/api/campaigns/{campaign_id}/cities?industry=roofing").json()
    assert {c["city"]: c["count"] for c in roofing_cities} == {"Austin": 20, "Dallas": 20}
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&industry=roofing").json()) == 40
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&industry=Roofing&city=Dallas&tier=1").json()) == 4
    dallas = client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&search=dallas").json()
    assert len(dallas) == 60


def test_small_campaign_keeps_exact_review_order():
    campaign_id = _seed(30)
    rows = client.get(f"/api/campaigns/{campaign_id}/leads?limit=500").json()
    assert len(rows) == 30
    assert len(client.get(f"/api/campaigns/{campaign_id}/leads?limit=500&industry=Roofing").json()) == 10
    scores = [r["score"] for r in rows]
    assert scores == sorted(scores, reverse=True)
