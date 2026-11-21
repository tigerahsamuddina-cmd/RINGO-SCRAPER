from app.services.scoring import score_lead


def test_score_is_explainable_and_bounded():
    lead = {
        "company_name": "Example HVAC", "website": "https://example.com",
        "phones": ["2815551212"], "emails": ["hello@example.com"],
        "decision_makers": [{"name": "Alex", "title": "Owner"}],
        "industry_match": True, "location_match": True,
    }
    score, status, notes = score_lead(lead, "HVAC", "Houston")
    assert score == 100
    assert status == "qualified"
    assert notes == []


def test_missing_contact_data_is_not_qualified():
    score, status, notes = score_lead({"company_name": "A"}, "HVAC", "Houston")
    assert score < 75
    assert status in {"company_only", "needs_review"}
    assert any("No public business phone" in note for note in notes)
