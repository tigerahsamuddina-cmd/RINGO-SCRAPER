import pytest

from app.services.scoring import assess_industry_match, score_lead


def test_general_manager_matches_executive_department_for_home_services():
    lead = {
        "company_name": "Local HVAC",
        "website": "https://local-hvac.example",
        "phones": ["+17135550100"],
        "emails": ["info@local-hvac.example"],
        "decision_makers": [{"name": "Taylor Jones", "title": "General Manager"}],
        "industry_match": True,
        "location_match": True,
        "country": "US",
    }

    score, status, notes = score_lead(
        lead,
        "HVAC",
        "Houston",
        decision_maker_departments=["executive"],
    )

    assert score == 100
    assert status == "qualified"
    assert notes == []


def test_service_manager_matches_operations_department():
    lead = {
        "company_name": "Local Plumbing",
        "website": "https://local-plumbing.example",
        "phones": ["+17135550100"],
        "emails": ["info@local-plumbing.example"],
        "decision_makers": [{"name": "Taylor Jones", "title": "Service Manager"}],
        "industry_match": True,
        "location_match": True,
        "country": "US",
    }

    score, status, notes = score_lead(
        lead,
        "Plumbing",
        "Houston",
        decision_maker_departments=["operations"],
    )

    assert score == 100
    assert status == "qualified"
    assert notes == []


def test_score_is_explainable_and_bounded():
    lead = {
        "company_name": "Example HVAC", "website": "https://example.com",
        "phones": ["2815551212"], "emails": ["hello@acme-validation.com"],
        "country": "US",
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

from app.services.scoring import select_top_candidates


def test_top_candidates_prioritize_quality():
    weak = {
        "company_name": "Weak Listing",
        "website": None,
        "phones": [],
        "emails": [],
        "decision_makers": [],
        "industry_match": False,
        "location_match": False,
        "source_names": ["OpenStreetMap"],
    }

    strong = {
        "company_name": "Strong HVAC Services",
        "website": "https://strong.example",
        "phones": ["2815551212"],
        "emails": ["sales@strong.example"],
        "decision_makers": [
            {"name": "Alex", "title": "Owner"}
        ],
        "industry_match": True,
        "location_match": True,
        "source_names": ["Foursquare", "Overture Maps"],
    }

    candidates = {
        "weak-key": weak,
        "strong-key": strong,
    }

    selected = select_top_candidates(
        candidates,
        "HVAC",
        "Houston",
        1,
    )

    assert list(selected) == ["strong-key"]


def test_top_candidates_use_source_corroboration_as_tiebreaker():
    single_source = {
        "company_name": "Alpha HVAC",
        "website": "https://alpha.example",
        "phones": [],
        "emails": [],
        "decision_makers": [],
        "industry_match": True,
        "location_match": True,
        "source_names": ["OpenStreetMap"],
    }

    corroborated = {
        **single_source,
        "company_name": "Beta HVAC",
        "source_names": ["OpenStreetMap", "Overture Maps"],
    }

    selected = select_top_candidates(
        {
            "single": single_source,
            "corroborated": corroborated,
        },
        "HVAC",
        "Houston",
        1,
    )

    assert list(selected) == ["corroborated"]


def test_top_candidates_respect_zero_and_invalid_limits():
    candidates = {
        "one": {"company_name": "One", "industry_match": True},
    }

    assert select_top_candidates(
        candidates, "HVAC", "Houston", 0
    ) == {}

    assert select_top_candidates(
        candidates, "HVAC", "Houston", -1
    ) == {}

    assert select_top_candidates(
        candidates, "HVAC", "Houston", "invalid"
    ) == {}



@pytest.mark.parametrize("target", [
    "Heating Contractors", "Air Conditioning Contractors",
    "Mechanical Contractors", "Ventilation Contractors",
    "Commercial HVAC", "Residential HVAC",
])
def test_hvac_campaign_aliases_match_overture_hvac_category(target):
    lead = {
        "company_name": "Northside Climate Systems",
        "industry": "hvac_service",
        "description": "",
        "industry_match": True,
    }
    assert assess_industry_match(lead, target) is True
