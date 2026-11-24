from app.services.enrichment import filter_business_emails
from types import SimpleNamespace

from app.services.lead_quality import review_lead_quality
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
        "emails": ["info@example-managedit.com"],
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


def test_hvac_accepts_confirmed_service_contractors():
    leads = [
        {
            "company_name": "Alamo Austin Air Conditioning & Heating",
            "industry": "hvac_service",
            "industry_match": True,
        },
        {
            "company_name": "Intelligent Air Services",
            "industry": "HVAC",
            "industry_match": True,
        },
    ]

    assert all(
        assess_industry_match(lead, "HVAC")
        for lead in leads
    )


def test_hvac_rejects_equipment_supplier():
    lead = {
        "company_name": "Aces AC Supply",
        "industry": "Heating, Ventilating and Air Conditioning Contractor",
        "industry_match": True,
    }

    assert not assess_industry_match(lead, "HVAC")


def test_hvac_rejects_unrelated_pharmacy():
    lead = {
        "company_name": "Allergy, Air & More",
        "industry": "Pharmacy",
        "industry_match": True,
    }

    assert not assess_industry_match(lead, "HVAC")


def test_hvac_accepts_service_description():
    lead = {
        "company_name": "Austin Climate Solutions",
        "industry": "Local Services",
        "description": (
            "HVAC installation, AC repair and heating maintenance."
        ),
        "industry_match": False,
    }

    assert assess_industry_match(lead, "HVAC")


def test_plumbing_accepts_contractors_and_rejects_suppliers():
    contractor = {
        "company_name": "Houston Plumbing Services",
        "industry": "Plumbing",
        "industry_match": True,
    }
    supplier = {
        "company_name": "Houston Plumbing Supply",
        "industry": "Plumbing",
        "industry_match": True,
    }

    assert assess_industry_match(contractor, "Plumbing")
    assert not assess_industry_match(supplier, "Plumbing")


def test_roofing_contractors_are_recognized():
    lead = {
        "company_name": "Austin Roofing Contractors",
        "industry": "Roofing",
        "industry_match": True,
    }

    assert assess_industry_match(lead, "Roofing")


def test_roofing_material_manufacturers_are_not_contractors():
    lead = {
        "company_name": "Owens Corning",
        "industry": "Building Materials",
        "description": "A manufacturer of roofing products and insulation.",
        "industry_match": True,
    }

    assert not assess_industry_match(lead, "Roofing")


def test_roofing_repair_description_is_positive_service_evidence():
    lead = {
        "company_name": "Local Roof Pros",
        "industry": "Local Services",
        "description": "Residential roof repair, replacement and inspections.",
        "industry_match": False,
    }

    assert assess_industry_match(lead, "Roofing")


def test_electrical_contractors_are_recognized():
    lead = {
        "company_name": "Houston Electrical Services",
        "industry": "Electrician",
        "industry_match": True,
    }

    assert assess_industry_match(lead, "Electrical")



def test_campaign_target_industries_override_generic_other_primary_label():
    contractor = {
        "company_name": "Houston Residential Roofing",
        "industry": "Roofing",
        "industry_match": True,
    }
    supplier = {
        "company_name": "Houston Roofing Supply",
        "industry": "Roofing",
        "industry_match": True,
    }

    assert assess_industry_match(
        contractor,
        "Other",
        ["Roofing", "HVAC", "Plumbing", "Home Services"],
    )
    assert not assess_industry_match(
        supplier,
        "Other",
        ["Roofing", "HVAC", "Plumbing"],
    )


def test_campaign_target_industries_do_not_fall_back_to_other_provider_match():
    unrelated = {
        "company_name": "Texas Furniture Warehouse",
        "industry": "Furniture Store",
        "description": "Retail furniture and home decor.",
        "industry_match": True,
    }

    score, status, notes = score_lead(
        unrelated,
        "Other",
        "Texas",
        target_industries=["Roofing", "HVAC", "Plumbing"],
    )

    assert score <= 44
    assert status == "company_only"
    assert "Industry relevance not sufficiently verified" in notes



def _company_size_test_lead():
    return {
        "company_name": "Houston HVAC Services",
        "website": "https://houston-hvac.test",
        "industry": "HVAC",
        "description": "Residential HVAC installation, AC repair and heating maintenance.",
        "phones": ["+17135550100"],
        "emails": ["owner@houstonhvac.com"],
        "decision_makers": [{"name": "Jane Smith", "title": "Owner"}],
        "industry_match": True,
        "location_match": True,
    }


def test_selected_company_size_range_accepts_matching_employee_count():
    lead = _company_size_test_lead()
    lead.update({"employee_count": 24, "employee_range": "11–50"})

    score, status, notes = score_lead(
        lead,
        "Other",
        "Houston",
        target_industries=["HVAC", "Home Services"],
        company_sizes=["11–50"],
    )

    assert score >= 75
    assert status == "qualified"
    assert "Company employee count not publicly available" not in notes


def test_selected_company_size_range_excludes_known_out_of_range_company():
    lead = _company_size_test_lead()
    lead.update({"employee_count": 120, "employee_range": "101–200"})

    score, status, notes = score_lead(
        lead,
        "Other",
        "Houston",
        target_industries=["HVAC"],
        company_sizes=["1–10"],
    )

    assert score <= 44
    assert status == "company_only"
    assert "Company size does not match selected employee ranges" in notes


def test_missing_employee_count_keeps_company_for_manual_review():
    lead = _company_size_test_lead()

    score, status, notes = score_lead(
        lead,
        "Other",
        "Houston",
        target_industries=["HVAC"],
        company_sizes=["1–10"],
    )

    assert score >= 75
    assert status == "needs_review"
    assert "Company employee count not publicly available" in notes



def test_lead_quality_review_applies_known_employee_size():
    lead = SimpleNamespace(
        company_name="Houston HVAC Services",
        website="https://houston-hvac.test",
        industry="HVAC",
        description="Residential HVAC installation and AC repair.",
        country="US",
        phones=["+17135550100"],
        emails=["owner@houstonhvac.com"],
        decision_makers=[{"name": "Jane Smith", "title": "Owner"}],
        location_match=True,
        industry_match=True,
        source_names=[],
        employee_count=120,
        employee_range="101–200",
        validation_notes=[],
    )
    campaign = SimpleNamespace(
        industry="Other",
        location="Houston",
        targeting={
            "industries": ["HVAC"],
            "company_sizes": ["1–10"],
        },
    )

    result = review_lead_quality(lead, campaign)

    assert result["status"] == "company_only"
    assert result["score"] <= 44
    assert "Company size does not match selected employee ranges" in result["validation_notes"]
