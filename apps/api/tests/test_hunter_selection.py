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
            "selected-one.com",
            "selected-two.com",
            "not-selected.com",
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


class FakeHunterPersonEmailProvider:
    calls: list[tuple[str, str, str | None]] = []

    def email_finder(self, domain: str, full_name: str, linkedin_url: str | None = None):
        self.calls.append((domain, full_name, linkedin_url))
        return {
            "email": f"{full_name.lower().replace(' ', '.')}@{domain}",
            "verification_status": "valid",
            "provenance": "found",
            "confidence": 97,
            "source_urls": [f"https://{domain}/team"],
        }


def test_hunter_email_finder_attaches_email_to_only_the_matching_person(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    with SessionLocal() as db:
        lead = db.get(Lead, lead_ids[0])
        lead.decision_makers = [{
            "name": "Alex Smith",
            "title": "Owner",
            "linkedin_url": "https://www.linkedin.com/in/alex-smith",
            "confidence": 0.9,
        }]
        db.commit()

    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    monkeypatch.setattr(settings, "hunter_cache_ttl_days", 0)
    monkeypatch.setattr(settings, "email_finder_cache_ttl_days", 0)
    FakeHunterPersonEmailProvider.calls = []
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterPersonEmailProvider)

    with TestClient(app) as client:
        response = client.post(
            f"/api/campaigns/{campaign_id}/hunter-email-finder",
            params={
                "lead_id": lead_ids[0],
                "person_name": "Alex Smith",
                "person_title": "Owner",
                "provider": "hunter",
                "linkedin_url": "https://www.linkedin.com/in/alex-smith",
            },
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["email_found"] is True
    assert result["email"] == "alex.smith@selected-one.com"
    assert result["verification_status"] == "valid"
    assert result["provenance"] == "found"
    assert result["estimated_credits"] == 1
    assert FakeHunterPersonEmailProvider.calls == [(
        "selected-one.com",
        "Alex Smith",
        "https://www.linkedin.com/in/alex-smith",
    )]

    with SessionLocal() as db:
        lead = db.get(Lead, lead_ids[0])
        other = db.get(Lead, lead_ids[1])
        assert lead.decision_makers[0]["email"] == "alex.smith@selected-one.com"
        assert lead.decision_makers[0]["email_provenance"] == "found"
        assert lead.emails == ["alex.smith@selected-one.com"]
        assert other.emails == []


class FakeHunterNoEmailProvider:
    calls = 0

    def email_finder(self, domain: str, full_name: str, linkedin_url: str | None = None):
        type(self).calls += 1
        return {
            "email": None,
            "verification_status": "not_found",
            "provenance": None,
            "confidence": 0,
            "source_urls": [],
        }


def test_hunter_person_email_finder_caches_empty_results(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    with SessionLocal() as db:
        lead = db.get(Lead, lead_ids[0])
        lead.decision_makers = [{"name": "Alex Smith", "title": "Owner"}]
        db.commit()

    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    monkeypatch.setattr(settings, "hunter_cache_ttl_days", 14)
    monkeypatch.setattr(settings, "email_finder_cache_ttl_days", 14)
    FakeHunterNoEmailProvider.calls = 0
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterNoEmailProvider)

    with TestClient(app) as client:
        first = client.post(
            f"/api/campaigns/{campaign_id}/hunter-email-finder",
            params={"lead_id": lead_ids[0], "person_name": "Alex Smith", "person_title": "Owner", "provider": "hunter"},
        )
        second = client.post(
            f"/api/campaigns/{campaign_id}/hunter-email-finder",
            params={"lead_id": lead_ids[0], "person_name": "Alex Smith", "person_title": "Owner", "provider": "hunter"},
        )

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["email_found"] is False
    assert first.json()["estimated_credits"] == 0
    assert first.json()["cached"] is False
    assert second.json()["email_found"] is False
    assert second.json()["cached"] is True
    assert second.json()["estimated_credits"] == 0
    assert FakeHunterNoEmailProvider.calls == 1


def test_hunter_email_finder_rejects_person_not_in_company_and_other_campaign(monkeypatch):
    campaign_id, lead_ids = create_campaign_and_leads()
    other_campaign_id, other_ids = create_campaign_and_leads()
    monkeypatch.setattr(settings, "hunter_api_key", "unit-test-key")
    FakeHunterPersonEmailProvider.calls = []
    monkeypatch.setattr(campaigns, "HunterProvider", FakeHunterPersonEmailProvider)

    with TestClient(app) as client:
        wrong_person = client.post(
            f"/api/campaigns/{campaign_id}/hunter-email-finder",
            params={
                "lead_id": lead_ids[0],
                "person_name": "Someone Else",
                "person_title": "Owner",
                "provider": "hunter",
            },
        )
        wrong_campaign = client.post(
            f"/api/campaigns/{campaign_id}/hunter-email-finder",
            params={
                "lead_id": other_ids[0],
                "person_name": "Alex Smith",
                "person_title": "Owner",
                "provider": "hunter",
            },
        )

    assert wrong_person.status_code == 404
    assert wrong_campaign.status_code == 404
    assert FakeHunterPersonEmailProvider.calls == []
    assert other_campaign_id != campaign_id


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
        "selected-one.com",
        "selected-two.com",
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
            params=[("lead_ids", str(index + 1)) for index in range(26)],
        )

    assert ambiguous.status_code == 422
    assert oversized.status_code == 422
