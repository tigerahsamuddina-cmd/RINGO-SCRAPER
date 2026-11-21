from __future__ import annotations


def score_lead(lead: dict, target_industry: str, target_location: str) -> tuple[int, str, list[str]]:
    """Explainable score. A missing field is never fabricated or silently treated as verified."""
    score = 0
    notes: list[str] = []

    if lead.get("company_name"):
        score += 10
    if lead.get("website"):
        score += 20
    else:
        notes.append("No company website found")
    if lead.get("phones"):
        score += 15
    else:
        notes.append("No public business phone found")
    if lead.get("emails"):
        score += 20
    else:
        notes.append("No public business email found")
    if lead.get("decision_makers"):
        score += 15
    else:
        notes.append("No decision-maker identified")
    if lead.get("industry_match"):
        score += 10
    if lead.get("location_match"):
        score += 10

    if score >= 75:
        status = "qualified"
    elif score >= 45:
        status = "needs_review"
    else:
        status = "company_only"
    return min(score, 100), status, notes
