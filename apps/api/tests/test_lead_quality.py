from app.services.enrichment import filter_business_emails
from app.services.scoring import assess_industry_match, score_lead


def test_business_email_filter_rejects_wix_telemetry():
    emails = [
        "sales@visability.io",
        "2062d0a4929b45348643784b5cb39c36@sentry.wixpress.com",
        "test@sentry-next.wixpress.com",
        "noreply@example.com",
        "info@uprite.com",
    ]

    assert filter_business_emails(emails) == [
        "info@uprite.com",
        "sales@visability.io",
    ]


def test_education_it_department_is_not_an_it_services_prospect():
    lead = {
        "company_name": "OIT Help Desk",
        "website": "https://oit.rice.edu",
        "industry": "office, office.it",
        "industry_match": True,
    }

    assert not assess_industry_match(lead, "IT Services")


def test_unrelated_product_company_is_not_an_it_services_prospect():
    lead = {
        "company_name": "VisAbility Solutions Corporation",
        "website": "https://www.visability.io/",
        "description": (
            "SmartMarker lets cameras and drones track pallets, assets and parts."
        ),
        "industry": "office, office.it",
        "industry_match": True,
    }

    assert not assess_industry_match(lead, "IT Services")


def test_missing_decision_maker_prevents_qualified_status():
    lead = {
        "company_name": "Example Managed IT",
        "website": "https://example.com",
        "phones": ["+17135550100"],
        "emails": ["info@example.com"],
        "decision_makers": [],
        "description": "Managed IT services and cybersecurity support.",
        "industry_match": True,
        "location_match": True,
    }

    score, status, notes = score_lead(lead, "IT Services", "Houston")

    assert score == 75
    assert status == "needs_review"
    assert "No decision-maker identified" in notes


def test_industry_mismatch_cannot_be_qualified():
    lead = {
        "company_name": "Unrelated Company",
        "website": "https://example.com",
        "phones": ["+17135550100"],
        "emails": ["info@example.com"],
        "decision_makers": [{"name": "Jane Smith", "title": "CEO"}],
        "description": "We manufacture furniture.",
        "industry_match": True,
        "location_match": True,
    }

    score, status, notes = score_lead(lead, "IT Services", "Houston")

    assert score <= 44
    assert status == "company_only"
    assert "Industry relevance not sufficiently verified" in notes
def test_it_campaign_rejects_broad_category_without_description():
    lead = {
        "company_name": "SDG Houston",
        "website": "https://www.sdghouston.com/",
        "industry": "office, office.it",
        "industry_match": True,
        "description": None,
    }

    assert not assess_industry_match(lead, "IT Services")


def test_hospitality_is_not_mistaken_for_it_campaign():
    lead = {
        "company_name": "Hospitality Group",
        "industry_match": True,
        "description": None,
    }

    assert assess_industry_match(lead, "Hospitality")
