from __future__ import annotations

import re
from urllib.parse import urlsplit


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


def assess_industry_match(lead: dict, target_industry: str) -> bool:
    """Apply conservative relevance checks to IT-services campaigns."""

    original_match = bool(lead.get("industry_match"))
    target = (target_industry or "").lower()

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

    if not is_it_campaign:
        return original_match

    name = (lead.get("company_name") or "").lower()
    description = (lead.get("description") or "").lower()
    website = (lead.get("website") or "").strip().lower()
    domain = (urlsplit(
        website if "://" in website else "https://" + website
    ).hostname or "").lower()

    # Institutional education IT departments are not commercial IT prospects.
    if domain.endswith(".edu"):
        return False

    if any(term in name or term in description for term in EDUCATION_TERMS):
        return False

    # A published description is stronger evidence than a broad map category.
    if description:
        if any(term in description for term in IT_SERVICE_TERMS):
            return True

        # Avoid treating unrelated product companies as IT service providers.
        return False

    # A broad provider category is insufficient without supporting evidence.
    # Keep unverifiable companies out of the qualified prospect pool.
    return False


def score_lead(
    lead: dict,
    target_industry: str,
    target_location: str,
) -> tuple[int, str, list[str]]:
    """Score lead completeness and relevance without inventing verification."""

    score = 0
    notes: list[str] = []

    industry_match = assess_industry_match(lead, target_industry)

    if lead.get("company_name"):
        score += 5

    if lead.get("website"):
        score += 10
    else:
        notes.append("No company website found")

    if lead.get("phones"):
        score += 10
    else:
        notes.append("No public business phone found")

    if lead.get("emails"):
        score += 15
    else:
        notes.append("No public business email found")

    if lead.get("decision_makers"):
        score += 25
    else:
        notes.append("No decision-maker identified")

    if industry_match:
        score += 25
    else:
        notes.append("Industry relevance not sufficiently verified")

    if lead.get("location_match"):
        score += 10
    else:
        notes.append("Location match not verified")

    # An industry mismatch must never become a qualified prospect.
    if not industry_match:
        score = min(score, 44)
        status = "company_only"
    elif score >= 75 and not lead.get("decision_makers"):
        status = "needs_review"
    elif score >= 75:
        status = "qualified"
    elif score >= 45:
        status = "needs_review"
    else:
        status = "company_only"

    return min(score, 100), status, notes
