from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.core.config import settings
from app.services.enrichment import filter_business_emails
from app.services.normalization import has_valid_phone
from app.services.decision_makers import relevant_decision_makers


IT_SERVICE_TERMS = (
    "managed it",
    "managed service provider",
    "managed services",
    "it services",
    "it support",
    "it consulting",
    "technical support",
    "help desk services",
    "cybersecurity",
    "cyber security",
    "network management",
    "cloud services",
    "cloud computing",
    "software development",
    "systems integration",
    "computer support",
    "technology consulting",
    "infrastructure management",
)

EDUCATION_TERMS = (
    "university",
    "college",
    "school district",
    "educational institution",
    "student services",
    "campus",
)


def confident_ai_verdict(lead: dict) -> bool | None:
    """Return the AI industry verdict when it is confident enough, else None."""

    verdict = lead.get("ai_industry_match")
    confidence = lead.get("ai_confidence")

    if verdict is None or confidence is None:
        return None

    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return None

    threshold = float(getattr(settings, "ai_min_confidence", 0.7))
    if confidence < threshold:
        return None

    return bool(verdict)


def assess_industry_match(
    lead: dict,
    target_industry: str,
    target_industries: list[str] | None = None,
) -> bool:
    """Verify industry relevance.

    A confident AI verdict (see ``app.services.ai``) takes precedence because
    it reads the company description for *any* industry. Without one, the
    keyword rules in ``_rule_based_industry_match`` are used unchanged.
    """

    ai_verdict = confident_ai_verdict(lead)
    if ai_verdict is not None:
        return ai_verdict

    return _rule_based_industry_match(lead, target_industry, target_industries)


def _rule_based_industry_match(
    lead: dict,
    target_industry: str,
    target_industries: list[str] | None = None,
) -> bool:
    """Verify relevance against campaign target industries, not its UI fallback label."""

    if target_industries:
        supported_targets = []
        for value in target_industries:
            target_value = str(value).strip()
            key = target_value.casefold()
            if any(term in key for term in (
                "hvac", "air conditioning", "heating", "ventilation",
                "mechanical", "cooling", "refrigeration", "plumbing",
                "plumber", "roofing", "roofer", "electrical", "electrician",
            )):
                supported_targets.append(target_value)
        if supported_targets:
            return any(
                _rule_based_industry_match(lead, target)
                for target in supported_targets
            )

    original_match = bool(lead.get("industry_match"))
    target = str(target_industry or "").casefold()

    target_words = set(re.findall(r"[a-z0-9]+", target))

    is_it_campaign = (
        "it" in target_words
        or any(
            term in target
            for term in (
                "information technology",
                "technology",
                "software",
                "cybersecurity",
                "cyber security",
            )
        )
    )

    # Preserve the existing conservative IT-services rules.
    if is_it_campaign:
        name = str(lead.get("company_name") or "").casefold()
        description = str(lead.get("description") or "").casefold()
        website = str(lead.get("website") or "").strip().lower()
        domain = (urlsplit(
            website if "://" in website else "https://" + website
        ).hostname or "").lower()

        if domain.endswith(".edu"):
            return False

        if any(term in name or term in description for term in EDUCATION_TERMS):
            return False

        if description:
            if any(term in description for term in IT_SERVICE_TERMS):
                return True
            return False

        return False

    # Identify the service industry being targeted.
    if (
        "hvac" in target_words
        or "air conditioning" in target
        or "heating" in target
        or "ventilation" in target
        or "mechanical" in target
        or "cooling" in target
        or "refrigeration" in target
    ):
        industry_key = "hvac"
    elif "plumbing" in target or "plumber" in target_words:
        industry_key = "plumbing"
    elif "roofing" in target or "roofer" in target_words:
        industry_key = "roofing"
    elif "electrical" in target or "electrician" in target:
        industry_key = "electrical"
    else:
        # Preserve existing behavior for industries without dedicated rules.
        return original_match

    name = str(lead.get("company_name") or "").casefold()
    industry = str(lead.get("industry") or "").casefold()
    description = str(lead.get("description") or "").casefold()

    supplier_terms = (
        "supply",
        "supplies",
        "wholesale",
        "distributor",
        "distributors",
        "parts supplier",
        "parts store",
        "equipment supplier",
        "equipment distributor",
        "supply house",
        "building materials",
        "building products",
        "roofing materials",
        "roofing products",
        "roofing systems manufacturer",
        "manufacturer",
        "manufacturing",
        "manufacturer of",
        "fiberglass",
        "glass fiber",
        "material supplier",
        "materials supplier",
        "distribution center",
    )

    # Company descriptions are included because manufacturers may not identify
    # themselves as suppliers in their display name or provider category.
    supplier_evidence = any(
        term in f"{name} {industry} {description}"
        for term in supplier_terms
    )

    rules = {
        "hvac": {
            "industry": (
                "hvac",
                "hvac_service",
                "air conditioning contractor",
                "heating, ventilating and air conditioning contractor",
                "heating contractor",
                "heating contractors",
                "air conditioning contractor",
                "air conditioning contractors",
                "mechanical contractor",
                "mechanical contractors",
                "ventilation contractor",
                "ventilation contractors",
                "refrigeration contractor",
            ),
            "service": (
                "hvac",
                "heating",
                "cooling",
                "ventilation",
                "air conditioning",
                "air conditioner repair",
                "ac repair",
                "heating and cooling",
                "heating services",
                "cooling services",
                "furnace repair",
                "heat pump",
                "duct cleaning",
                "mechanical services",
                "ventilation services",
                "refrigeration services",
            ),
        },
        "plumbing": {
            "industry": (
                "plumbing",
                "plumber",
                "plumbing_service",
            ),
            "service": (
                "plumbing",
                "plumber",
                "drain cleaning",
                "sewer repair",
                "pipe repair",
                "water heater repair",
                "plumbing installation",
            ),
        },
        "roofing": {
            "industry": (
                "roofing",
                "roofer",
            ),
            # Keep generic "roofing" out of description service evidence:
            # material manufacturers often use that word without installing
            # or repairing roofs for customers.
            "service": (
                "roof repair",
                "roof replacement",
                "roof installation",
                "roofing installation",
                "shingle installation",
                "roof inspection",
                "roof maintenance",
                "roofing contractor",
                "roofing contractors",
                "roofing services",
                "commercial roofing contractor",
                "residential roofing contractor",
                "re-roof",
                "reroof",
                "storm damage roof repair",
            ),
            "name": (
                "roofing",
                "roofer",
            ),
        },
        "electrical": {
            "industry": (
                "electrical",
                "electrician",
                "electrical_service",
            ),
            "service": (
                "electrician",
                "electrical contractor",
                "electrical services",
                "electrical repair",
                "residential wiring",
                "commercial wiring",
                "electrical installation",
                "panel upgrade",
            ),
        },
    }

    selected_rules = rules[industry_key]

    service_description = any(
        term in description
        for term in selected_rules["service"]
    )

    if supplier_evidence and not service_description:
        return False

    industry_match = any(
        term in industry
        for term in selected_rules["industry"]
    )

    name_terms = selected_rules.get("name", selected_rules["service"])
    name_match = any(term in name for term in name_terms)

    return industry_match or name_match or service_description


def score_lead(
    lead: dict,
    target_industry: str,
    target_location: str,
    decision_maker_titles: list[str] | None = None,
    decision_maker_departments: list[str] | None = None,
    target_industries: list[str] | None = None,
    company_sizes: list[str] | None = None,
) -> tuple[int, str, list[str]]:
    """Score lead completeness and relevance without inventing verification."""

    score = 0
    notes: list[str] = []

    industry_match = assess_industry_match(lead, target_industry, target_industries)

    if lead.get("company_name"):
        score += 5

    if lead.get("website"):
        score += 10
    else:
        notes.append("No company website found")

    if has_valid_phone(
        lead.get("phones"),
        default_region=lead.get("country"),
    ):
        score += 10
    else:
        notes.append(
            "No public business phone found or number failed validation"
        )

    if filter_business_emails(lead.get("emails")):
        score += 15
    else:
        notes.append("No valid public business email found")

    relevant_people = relevant_decision_makers(
        lead.get("decision_makers") or [],
        preferred_titles=decision_maker_titles,
        preferred_departments=decision_maker_departments,
    )

    if relevant_people:
        score += 25
    elif lead.get("decision_makers"):
        notes.append("No decision-maker matching the requested role was identified")
    else:
        notes.append("No decision-maker identified")

    if industry_match:
        score += 25
    else:
        notes.append("Industry relevance not sufficiently verified")

    ai_verdict = confident_ai_verdict(lead)
    if ai_verdict is not None:
        confidence = int(round(float(lead.get("ai_confidence") or 0) * 100))
        reason = str(lead.get("ai_fit_reason") or "").strip()
        label = "AI verified industry match" if ai_verdict else "AI flagged industry mismatch"
        notes.append(f"{label} ({confidence}% confidence)" + (f": {reason}" if reason else ""))

    if lead.get("location_match"):
        score += 10
    else:
        notes.append("Location match not verified")

    # An industry mismatch must never become a qualified prospect.
    if not industry_match:
        score = min(score, 44)
        status = "company_only"
    elif score >= 75 and not relevant_people:
        status = "needs_review"
    elif score >= 75:
        status = "qualified"
    elif score >= 45:
        status = "needs_review"
    else:
        status = "company_only"

    selected_sizes = {
        re.sub(r"\s+", "", str(value).replace("–", "-").replace("—", "-").replace(",", ""))
        for value in (company_sizes or [])
        if str(value).strip()
    }
    if selected_sizes:
        employee_range = str(lead.get("employee_range") or "").replace("–", "-").replace("—", "-")
        employee_range = re.sub(r"\s+", "", employee_range).replace(",", "")
        employee_count = lead.get("employee_count")
        if not employee_range and employee_count is not None:
            try:
                count = int(employee_count)
            except (TypeError, ValueError):
                count = None
            if count is not None:
                bands = (
                    (10, "1-10"), (50, "11-50"), (100, "51-100"),
                    (200, "101-200"), (500, "201-500"), (1000, "501-1,000"),
                )
                employee_range = next(
                    (label for upper, label in bands if count <= upper),
                    "1,001+",
                )
        if not employee_range:
            notes.append("Company employee count not publicly available")
            if status == "qualified":
                status = "needs_review"
        elif employee_range not in selected_sizes:
            notes.append("Company size does not match selected employee ranges")
            score = min(score, 44)
            status = "company_only"

    return min(score, 100), status, notes

def lead_priority_key(
    lead: dict,
    target_industry: str,
    target_location: str,
) -> tuple:
    """Return a deterministic ranking key for prospect selection.

    The existing explainable lead score remains the primary ranking.
    Independent provider coverage is used as a tie-breaker.
    """

    score, _, _ = score_lead(
        lead,
        target_industry,
        target_location,
    )

    source_names = {
        str(source).strip().casefold()
        for source in (lead.get("source_names") or [])
        if source and str(source).strip()
    }

    decision_makers = [
        person
        for person in (lead.get("decision_makers") or [])
        if isinstance(person, dict)
    ]

    return (
        -score,
        -len(source_names),
        -len(decision_makers),
        str(lead.get("company_name") or "").casefold(),
        str(lead.get("website") or "").casefold(),
    )


def select_top_candidates(
    candidates: dict[str, dict],
    target_industry: str,
    target_location: str,
    limit: int,
) -> dict[str, dict]:
    """Select the highest-priority unique candidates deterministically."""

    try:
        maximum = max(0, int(limit))
    except (TypeError, ValueError):
        maximum = 0

    if maximum == 0 or not candidates:
        return {}

    ranked = sorted(
        candidates.items(),
        key=lambda item: lead_priority_key(
            item[1],
            target_industry,
            target_location,
        ),
    )

    return dict(ranked[:maximum])
