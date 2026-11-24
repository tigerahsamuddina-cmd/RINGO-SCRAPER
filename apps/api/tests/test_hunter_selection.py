from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead
from app.api.routes import campaigns


class FakeHunterProvider:
    calls: list[str] = []

    def domain_search(self, domain: str, limit: int = 10):
        self.calls.append(domain)
        return {
            "emails": [{
                "email": f"sales@{domain}",
                "verification_status": "valid",
                "confidence": 96,
                "type": "generic",
                "position": "Sales",
                "seniority": "executive",
                "department": "sales",
                "source_urls": [f"https://{domain}/contact"],
            }]
        }


def create_campaign_and_leads():
    with SessionLocal() as db:
        campaign = Campaign(
            name="Selected Hunter Search",
            industry="HVAC",
            location="Houston, Texas",
            targeting={},
        )
        db.add(campaign)
        db.flush()
        leads = []
        for index, domain in enumerate((
            "selected-one.example",
            "selected-two.example",
            "not-selected.example",
        )):
            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key=f"selected-hunter-{index}",
                company_name=f"Company {index + 1}",
                website=f"https://{domain}",
                domain=domain,
                industry="HVAC",
                country="United States",
                phones=[],
                emails=[],
                decision_makers=[],
                source_names=["test"],
                source_urls=[],
                validation_notes=[],
                industry_match=True,
                location_match=True,
                score=70 - index,
                status="needs_review",
            )
            db.add(lead)
            leads.append(lead)
        db.commit()
        return campaign.id, [lead.id for lead in leads]


def test_hunter_search_targets_only_selected_campaign_leads(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    monkeypatch.setattr(settings, "hunter_cache_ttl_days", 0)
    FakeHunterProvider.calls = []
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterProvider)

    with TestClient(app) as client:
        response = client.post(
            f"/api/campaigns/{campaign_id}/hunter-domain-search",
            params=[("lead_ids", str(lead_ids[0])), ("lead_ids", str(lead_ids[1]))],
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["companies_considered"] == 2
    assert result["domains_searched"] == 2
    assert result["emails_found"] == 2
    assert result["emails_added"] == 2
    assert set(FakeHunterProvider.calls) == {
        "selected-one.example",
        "selected-two.example",
    }

    with SessionLocal() as db:
        selected = [db.get(Lead, lead_ids[index]) for index in (0, 1)]
        untouched = db.get(Lead, lead_ids[2])
        assert all(len(lead.emails) == 1 for lead in selected)
        assert untouched.emails == []


def test_hunter_selected_search_rejects_leads_from_another_campaign(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    other_campaign_id, other_lead_ids = create_campaign_and_leads()
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    FakeHunterProvider.calls = []
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterProvider)

    with TestClient(app) as client:
        response = client.post(
            f"/api/campaigns/{campaign_id}/hunter-domain-search",
            params=[
                ("lead_ids", str(lead_ids[0])),
                ("lead_ids", str(other_lead_ids[0])),
            ],
        )

    assert response.status_code == 404
    assert FakeHunterProvider.calls == []
    assert other_campaign_id != campaign_id


def test_hunter_selected_search_rejects_ambiguous_and_oversized_selections(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    FakeHunterProvider.calls = []
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterProvider)

    with TestClient(app) as client:
        ambiguous = client.post(
            f"/api/campaigns/{campaign_id}/hunter-domain-search",
            params=[("lead_id", str(lead_ids[0])), ("lead_ids", str(lead_ids[1]))],
        )
        oversized = client.post(
            f"/api/campaigns/{campaign_id}/hunter-domain-search",
            params=[("lead_ids", str(index + 1)) for index in range(101)],
        )

    assert ambiguous.status_code == 422
    assert oversized.status_code == 422
