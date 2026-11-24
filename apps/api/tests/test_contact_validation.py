from app.services.enrichment import (
    filter_business_emails,
    is_valid_business_email,
)
from app.services.normalization import (
    dedupe_phones,
    has_valid_phone,
    normalize_phone,
)
from app.services.scoring import score_lead


def test_us_national_phone_requires_country_context():
    assert normalize_phone("(281) 985-5129") == ""
    assert normalize_phone("(281) 985-5129", "US") == "+12819855129"


def test_campaign_location_can_supply_us_country_context():
    assert normalize_phone("(281) 985-5129", "Houston, TX") == "+12819855129"
    assert normalize_phone("(281) 985-5129", "Austin, Texas, USA") == "+12819855129"


def test_pakistan_national_phone_uses_country_context():
    assert normalize_phone("0308 2492550", "Pakistan") == "+923082492550"


def test_international_phone_works_without_default_region():
    assert normalize_phone("+92 308 249 2550") == "+923082492550"
    assert normalize_phone("+1 713 555 0100") == "+17135550100"


def test_invalid_phone_values_are_rejected():
    assert normalize_phone("not-a-phone", "US") == ""
    assert normalize_phone("12345", "US") == ""
    assert not has_valid_phone(["12345"], default_region="US")


def test_phone_deduplication_uses_e164_and_preserves_display_value():
    values = [
        "(281) 985-5129",
        "+1 281 985 5129",
        "281-502-2062",
    ]

    assert dedupe_phones(values, default_region="US") == [
        "(281) 985-5129",
        "281-502-2062",
    ]


def test_phone_deduplication_does_not_assume_us_for_national_numbers():
    assert dedupe_phones(["03082492550"]) == []


def test_email_validator_accepts_business_addresses_without_dns_checks():
    assert is_valid_business_email(" Sales@Company.com ")
    assert filter_business_emails([
        "Sales@Company.com",
        "info@company.com",
    ]) == ["info@company.com", "sales@company.com"]


def test_email_validator_rejects_malformed_reserved_and_system_addresses():
    assert not is_valid_business_email("invalid@@company.com")
    assert not is_valid_business_email("sales@company..com")
    assert not is_valid_business_email("sales@acme.test")
    assert not is_valid_business_email("noreply@example.com")
    assert not is_valid_business_email("user@example.com")
    assert not is_valid_business_email("your@email.com")
    assert not is_valid_business_email("name@company.com")


def test_personal_mailboxes_are_valid_but_not_business_domain_addresses():
    from app.services.enrichment import classify_email_address

    assert is_valid_business_email("john@gmail.com")
    assert classify_email_address("john@gmail.com") == "personal"
    assert classify_email_address("info@company.com") == "business"
    assert classify_email_address("your@email.com") == "invalid"


def test_invalid_contacts_do_not_earn_lead_completeness_points():
    lead = {
        "company_name": "Example HVAC",
        "website": "https://example.com",
        "phones": ["12345"],
        "emails": ["invalid@@example.com"],
        "decision_makers": [],
        "industry_match": True,
        "location_match": True,
        "country": "US",
    }

    score, status, notes = score_lead(
        lead,
        "HVAC",
        "Austin, Texas",
    )

    assert score == 50
    assert status == "needs_review"
    assert any("phone" in note.lower() for note in notes)
    assert any("email" in note.lower() for note in notes)
