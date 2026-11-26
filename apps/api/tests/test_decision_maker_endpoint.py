from fastapi.testclient import TestClient

from app.main import app
from app.db.session import SessionLocal
from app.models import Campaign, DiscoveryJob, Lead
from app.api.routes import campaigns


def test_decision_maker_endpoint_preserves_existing_contacts_without_discovery(
    monkeypatch,
):
    monkeypatch.setattr(
        campaigns.settings,
        "getprospect_api_key",
        "test-key",
    )

    class FakeGetProspectProvider:
        def enrich_candidates(self, candidates, **kwargs):
            for candidate in candidates:
                candidate["decision_makers"] = [
                    {
                        "name": "New GetProspect Contact",
                        "title": "CEO",
                        "linkedin_url": "https://www.linkedin.com/in/new-getprospect-contact",
                        "confidence": 0.95,
                        "source_name": "GetProspect",
                    }
                ]

            return {
                "attempted": len(candidates),
                "companies_matched": len(candidates),
                "people_found": len(candidates),
                "errors": 0,
                "skipped": 0,
                "cache_hits": 0,
                "cache_misses": len(candidates),
                "api_requests": len(candidates),
            }

    monkeypatch.setattr(
        campaigns,
        "GetProspectProvider",
        FakeGetProspectProvider,
    )

    existing_contacts = [
        {
            "name": "Existing CEO",
            "title": "CEO",
            "linkedin_url": "https://www.linkedin.com/in/existing-ceo",
            "confidence": 0.90,
            "source_name": "Existing Source",
        },
        {
            "name": "Existing Founder",
            "title": "Founder",
            "linkedin_url": "https://www.linkedin.com/in/existing-founder",
            "confidence": 0.90,
            "source_name": "Existing Source",
        },
        {
            "name": "Existing Owner",
            "title": "Owner",
            "linkedin_url": "https://www.linkedin.com/in/existing-owner",
            "confidence": 0.90,
            "source_name": "Existing Source",
        },
    ]

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="Decision Maker Test",
                industry="HVAC",
                location="United States",
                description="Test campaign",
                targeting={
                    "decision_maker_titles": ["CEO", "OWNER"],
                    "decision_maker_departments": ["Executive"],
                    "max_decision_makers_per_company": 2,
                },
            )
            db.add(campaign)
            db.flush()

            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key="decision-maker-test-company",
                company_name="Test HVAC Company",
                website="https://example-hvac.com",
                domain="example-hvac.com",
                industry="HVAC",
                country="United States",
                phones=["+15125550100"],
                emails=["info@example-hvac.com"],
                decision_makers=existing_contacts,
                source_names=["test"],
                source_urls=[],
                validation_notes=[],
                industry_match=True,
                location_match=True,
                score=60,
                status="needs_review",
            )
            db.add(lead)
            db.commit()

            campaign_id = campaign.id
            lead_id = lead.id

        response = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers"
        )

        assert response.status_code == 200, response.text

        result = response.json()

        assert result["companies_considered"] == 1
        assert result["companies_with_websites"] == 1
        assert result["decision_makers_found"] == 1
        assert result["updated_leads"] == 1

        with SessionLocal() as db:
            updated_lead = db.get(Lead, lead_id)

            assert updated_lead is not None

            saved_names = {
                person["name"]
                for person in updated_lead.decision_makers
            }

            # All three existing contacts must survive, even though
            # the campaign limit is only two.
            assert saved_names == {
                "Existing CEO",
                "Existing Founder",
                "Existing Owner",
                "New GetProspect Contact",
            }

            assert len(updated_lead.decision_makers) == 4

            # Existing company contact information must remain unchanged.
            assert updated_lead.emails == ["info@example-hvac.com"]
            assert updated_lead.phones == ["+15125550100"]

            # This endpoint must not create a discovery job.
            jobs = (
                db.query(DiscoveryJob)
                .filter(DiscoveryJob.campaign_id == campaign_id)
                .count()
            )
            assert jobs == 0


def test_decision_maker_endpoint_can_target_one_campaign_lead(monkeypatch):
    monkeypatch.setattr(
        campaigns.settings,
        "getprospect_api_key",
        "test-key",
    )

    provider_calls = []

    class FakeGetProspectProvider:
        def enrich_candidates(self, candidates, **kwargs):
            provider_calls.append([candidate["company_name"] for candidate in candidates])
            candidates[0]["decision_makers"] = [{
                "name": "Selected Company CFO",
                "title": "CFO",
                "linkedin_url": "https://www.linkedin.com/in/selected-company-cfo",
                "confidence": 0.92,
                "source_name": "GetProspect",
            }]
            return {
                "attempted": len(candidates),
                "companies_matched": len(candidates),
                "people_found": 1,
                "errors": 0,
                "skipped": 0,
                "cache_hits": 0,
                "cache_misses": len(candidates),
                "api_requests": 1,
            }

    monkeypatch.setattr(
        campaigns,
        "GetProspectProvider",
        FakeGetProspectProvider,
    )

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="Single Lead Decision Maker Test",
                industry="HVAC",
                location="United States",
                description="Test campaign",
                targeting={"max_decision_makers_per_company": 2},
            )
            db.add(campaign)
            db.flush()

            selected_lead = Lead(
                campaign_id=campaign.id,
                dedupe_key="single-lead-selected-company",
                company_name="Selected HVAC Company",
                website="https://selected-hvac.example",
                domain="selected-hvac.example",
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
                score=70,
                status="needs_review",
            )
            other_lead = Lead(
                campaign_id=campaign.id,
                dedupe_key="single-lead-other-company",
                company_name="Other HVAC Company",
                website="https://other-hvac.example",
                domain="other-hvac.example",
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
                score=65,
                status="needs_review",
            )
            db.add_all([selected_lead, other_lead])
            db.commit()
            campaign_id = campaign.id
            selected_lead_id = selected_lead.id
            other_lead_id = other_lead.id

        response = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers?lead_id={selected_lead_id}"
        )

        assert response.status_code == 200, response.text
        result = response.json()
        assert result["companies_considered"] == 1
        assert result["companies_with_websites"] == 1
        assert result["decision_makers_found"] == 1
        assert result["updated_leads"] == 1
        assert provider_calls == [["Selected HVAC Company"]]

        with SessionLocal() as db:
            selected = db.get(Lead, selected_lead_id)
            other = db.get(Lead, other_lead_id)
            assert [person["name"] for person in selected.decision_makers] == [
                "Selected Company CFO"
            ]
            assert other.decision_makers == []

        missing = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers?lead_id=99999999"
        )
        assert missing.status_code == 404
        assert provider_calls == [["Selected HVAC Company"]]



def test_decision_maker_endpoint_can_target_only_selected_campaign_leads(monkeypatch):
    monkeypatch.setattr(campaigns.settings, "getprospect_api_key", "test-key")
    provider_calls = []
    force_refresh_values = []

    class FakeGetProspectProvider:
        def enrich_candidates(self, candidates, **kwargs):
            provider_calls.append([candidate["company_name"] for candidate in candidates])
            force_refresh_values.append(kwargs.get("force_refresh"))
            for candidate in candidates:
                candidate["decision_makers"] = [{
                    "name": f"{candidate['company_name']} CEO",
                    "title": "CEO",
                    "linkedin_url": "https://www.linkedin.com/in/selected-ceo",
                    "confidence": 0.92,
                    "source_name": "GetProspect",
                }]
            return {
                "attempted": len(candidates),
                "companies_matched": len(candidates),
                "people_found": len(candidates),
                "errors": 0,
                "skipped": 0,
                "cache_hits": 0,
                "cache_misses": len(candidates),
                "api_requests": 1,
            }

    monkeypatch.setattr(campaigns, "GetProspectProvider", FakeGetProspectProvider)

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="Selected Decision Maker Test",
                industry="HVAC",
                location="Houston, Texas",
                targeting={},
            )
            db.add(campaign)
            db.flush()
            leads = []
            for index in range(3):
                lead = Lead(
                    campaign_id=campaign.id,
                    dedupe_key=f"selected-decision-maker-{index}",
                    company_name=f"Selected HVAC Company {index + 1}",
                    website=f"https://selected-hvac-{index + 1}.example",
                    domain=f"selected-hvac-{index + 1}.example",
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
            campaign_id = campaign.id
            lead_ids = [lead.id for lead in leads]

        response = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers",
            params=[
                ("lead_ids", str(lead_ids[0])),
                ("lead_ids", str(lead_ids[1])),
                ("force_refresh", "true"),
            ],
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["companies_considered"] == 2
    assert result["companies_with_websites"] == 2
    assert result["decision_makers_found"] == 2
    assert result["updated_leads"] == 2
    assert provider_calls == [[
        "Selected HVAC Company 1",
        "Selected HVAC Company 2",
    ]]
    assert force_refresh_values == [True]

    with SessionLocal() as db:
        selected = [db.get(Lead, lead_ids[index]) for index in (0, 1)]
        untouched = db.get(Lead, lead_ids[2])
        assert all(len(lead.decision_makers) == 1 for lead in selected)
        assert untouched.decision_makers == []


def test_decision_maker_selected_search_rejects_cross_campaign_and_oversized_selections(monkeypatch):
    monkeypatch.setattr(campaigns.settings, "getprospect_api_key", "test-key")
    provider_calls = []

    class FakeGetProspectProvider:
        def enrich_candidates(self, candidates, **kwargs):
            provider_calls.append(len(candidates))
            return {"attempted": len(candidates), "errors": 0, "skipped": 0}

    monkeypatch.setattr(campaigns, "GetProspectProvider", FakeGetProspectProvider)

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="Decision Maker Selection Scope",
                industry="HVAC",
                location="Houston, Texas",
                targeting={},
            )
            other_campaign = Campaign(
                name="Different Decision Maker Campaign",
                industry="HVAC",
                location="Houston, Texas",
                targeting={},
            )
            db.add_all([campaign, other_campaign])
            db.flush()
            valid = Lead(
                campaign_id=campaign.id,
                dedupe_key="dm-selection-valid",
                company_name="Valid HVAC Company",
                website="https://valid-hvac.example",
                domain="valid-hvac.example",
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
                score=70,
                status="needs_review",
            )
            outside = Lead(
                campaign_id=other_campaign.id,
                dedupe_key="dm-selection-outside",
                company_name="Outside HVAC Company",
                website="https://outside-hvac.example",
                domain="outside-hvac.example",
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
                score=60,
                status="needs_review",
            )
            db.add_all([valid, outside])
            db.commit()
            campaign_id = campaign.id
            valid_id = valid.id
            outside_id = outside.id

        cross_campaign = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers",
            params=[("lead_ids", str(valid_id)), ("lead_ids", str(outside_id))],
        )
        oversized = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers",
            params=[("lead_ids", str(value)) for value in range(1, 27)],
        )

    assert cross_campaign.status_code == 404
    assert oversized.status_code == 422
    assert provider_calls == []



def test_decision_maker_endpoint_uses_only_selected_pdl_provider(monkeypatch):
    monkeypatch.setattr(campaigns.settings, "peopledatalabs_api_key", "test-pdl-key")

    called = []

    class FakePeopleDataLabsProvider:
        def enrich_candidates(self, candidates, **kwargs):
            called.append("pdl")
            candidates[0]["decision_makers"] = [{
                "name": "PDL Selected CEO",
                "title": "CEO",
                "linkedin_url": "https://www.linkedin.com/in/pdl-selected-ceo",
                "confidence": 0.75,
                "source_name": "People Data Labs",
            }]
            return {
                "attempted": len(candidates),
                "companies_matched": len(candidates),
                "people_found": 1,
                "errors": 0,
                "skipped": 0,
                "cache_hits": 0,
                "cache_misses": 1,
                "api_requests": 1,
                "api_people_returned": 1,
                "estimated_credits": 1,
                "max_people_per_company": kwargs["max_people_per_company"],
            }

    class FailIfGetProspectRuns:
        def enrich_candidates(self, *args, **kwargs):
            raise AssertionError("GetProspect must not run when PDL is selected.")

    monkeypatch.setattr(campaigns, "PeopleDataLabsProvider", FakePeopleDataLabsProvider)
    monkeypatch.setattr(campaigns, "GetProspectProvider", FailIfGetProspectRuns)

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(
                name="PDL Decision Maker Test",
                industry="HVAC",
                location="Houston, Texas",
                targeting={"max_decision_makers_per_company": 10},
            )
            db.add(campaign)
            db.flush()
            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key="pdl-selected-company",
                company_name="Selected HVAC Company",
                website="https://selected-hvac.example",
                domain="selected-hvac.example",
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
                score=70,
                status="needs_review",
            )
            db.add(lead)
            db.commit()
            campaign_id, lead_id = campaign.id, lead.id

        response = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers",
            params={"lead_id": lead_id, "provider": "pdl"},
        )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["provider"] == "People Data Labs"
    assert result["provider_report"]["max_people_per_company"] == 3
    assert result["decision_makers_found"] == 1
    assert called == ["pdl"]


def test_pdl_decision_maker_endpoint_rejects_selections_over_eight(monkeypatch):
    monkeypatch.setattr(campaigns.settings, "peopledatalabs_api_key", "test-pdl-key")
    calls = []

    class FakePeopleDataLabsProvider:
        def enrich_candidates(self, candidates, **kwargs):
            calls.append(len(candidates))
            return {"attempted": len(candidates), "errors": 0}

    monkeypatch.setattr(campaigns, "PeopleDataLabsProvider", FakePeopleDataLabsProvider)

    with TestClient(app) as client:
        with SessionLocal() as db:
            campaign = Campaign(name="PDL Selection Limit", industry="HVAC", location="Houston, Texas")
            db.add(campaign)
            db.flush()
            leads = []
            for index in range(9):
                lead = Lead(
                    campaign_id=campaign.id,
                    dedupe_key=f"pdl-selection-{index}",
                    company_name=f"PDL HVAC Company {index}",
                    website=f"https://pdl-company-{index}.example",
                    domain=f"pdl-company-{index}.example",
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
                    score=70-index,
                    status="needs_review",
                )
                db.add(lead)
                leads.append(lead)
            db.commit()
            campaign_id = campaign.id
            lead_ids = [lead.id for lead in leads]

        response = client.post(
            f"/api/campaigns/{campaign_id}/decision-makers",
            params=[("provider", "pdl")] + [("lead_ids", str(value)) for value in lead_ids],
        )

    assert response.status_code == 422
    assert calls == []
