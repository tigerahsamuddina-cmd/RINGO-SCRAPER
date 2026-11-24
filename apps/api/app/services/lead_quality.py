from __future__ import annotations

from app.services.enrichment import (
    classify_email_address,
    filter_business_emails,
    is_valid_business_email,
)
from app.services.normalization import dedupe_phones, normalize_phone
from app.services.ai import ai_fields
from app.services.scoring import assess_industry_match, score_lead


_SCORE_NOTE_PREFIXES = (
    "No company website found",
    "No public business phone found",
    "No valid public business email found",
    "No decision-maker matching the requested role was identified",
    "No decision-maker identified",
    "Industry relevance not sufficiently verified",
    "Location match not verified",
    "Company employee count not publicly available",
    "Company size does not match selected employee ranges",
    "AI verified industry match",
    "AI flagged industry mismatch",
)

_REVIEW_NOTE_PREFIXES = (
    "Data quality review:",
    "Personal email provider(s) require manual verification:",
)


def review_lead_quality(lead, campaign) -> dict:
    """Reassess stored prospect data without mutating the database record."""

    raw_emails = [
        str(value).strip().lower()
        for value in (lead.emails or [])
        if value is not None and str(value).strip()
    ]
    valid_emails = [
        value for value in raw_emails if is_valid_business_email(value)
    ]
    emails = filter_business_emails(raw_emails)
    invalid_emails_removed = len(raw_emails) - len(valid_emails)
    duplicate_emails_removed = max(0, len(valid_emails) - len(emails))

    region = lead.country or campaign.location
    raw_phones = [
        str(value).strip()
        for value in (lead.phones or [])
        if value is not None and str(value).strip()
    ]
    valid_phones = [
        value for value in raw_phones if normalize_phone(value, region)
    ]
    phones = dedupe_phones(raw_phones, default_region=region)
    invalid_phones_removed = len(raw_phones) - len(valid_phones)
    duplicate_phones_removed = max(0, len(valid_phones) - len(phones))

    lead_data = {
        "company_name": lead.company_name,
        "website": lead.website,
        "industry": lead.industry,
        "description": lead.description,
        "country": lead.country,
        "phones": phones,
        "emails": emails,
        "decision_makers": [
            person for person in (lead.decision_makers or [])
            if isinstance(person, dict)
        ],
        "employee_count": lead.employee_count,
        "employee_range": lead.employee_range,
        "location_match": bool(lead.location_match),
        "industry_match": bool(lead.industry_match),
        "source_names": lead.source_names or [],
        **ai_fields(lead),
    }

    industry_match = assess_industry_match(
        lead_data,
        campaign.industry,
        (campaign.targeting or {}).get("industries") or None,
    )
    lead_data["industry_match"] = industry_match
    targeting = campaign.targeting or {}
    score, status, score_notes = score_lead(
        lead_data,
        campaign.industry,
        campaign.location,
        decision_maker_titles=targeting.get("decision_maker_titles") or None,
        decision_maker_departments=targeting.get("decision_maker_departments") or None,
        target_industries=targeting.get("industries") or None,
        company_sizes=targeting.get("company_sizes") or None,
    )

    notes = [
        str(note)
        for note in (lead.validation_notes or [])
        if not any(
            str(note).startswith(prefix)
            for prefix in (*_SCORE_NOTE_PREFIXES, *_REVIEW_NOTE_PREFIXES)
        )
    ]

    if invalid_emails_removed:
        notes.append(
            "Data quality review: removed "
            f"{invalid_emails_removed} invalid or placeholder email address(es)."
        )
    if duplicate_emails_removed:
        notes.append(
            "Data quality review: removed "
            f"{duplicate_emails_removed} duplicate email address(es)."
        )
    if invalid_phones_removed:
        notes.append(
            "Data quality review: removed "
            f"{invalid_phones_removed} invalid phone number(s)."
        )
    if duplicate_phones_removed:
        notes.append(
            "Data quality review: removed "
            f"{duplicate_phones_removed} duplicate phone number(s)."
        )

    personal_emails = [
        email for email in emails
        if classify_email_address(email) == "personal"
    ]
    if personal_emails:
        notes.append(
            "Personal email provider(s) require manual verification: "
            + ", ".join(personal_emails[:10])
            + "."
        )

    for note in score_notes:
        if note not in notes:
            notes.append(note)

    # Preserve source/provider evidence while keeping the list bounded.
    notes = list(dict.fromkeys(notes))[-100:]

    return {
        "emails": emails,
        "phones": phones,
        "industry_match": industry_match,
        "score": score,
        "status": status,
        "validation_notes": notes,
        "invalid_emails_removed": invalid_emails_removed,
        "duplicate_emails_removed": duplicate_emails_removed,
        "invalid_phones_removed": invalid_phones_removed,
        "duplicate_phones_removed": duplicate_phones_removed,
        "personal_emails_flagged": len(personal_emails),
    }
