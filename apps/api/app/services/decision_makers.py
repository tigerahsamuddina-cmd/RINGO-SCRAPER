from __future__ import annotations

import math
import re
import unicodedata
from urllib.parse import urlsplit


ROLE_PATTERNS = {
    "ceo": r"\b(?:ceo|chief executive officer)\b",
    "founder": r"\b(?:co[\s-]?founder|founder)\b",
    "owner": r"\bowner\b",
    "president": r"\bpresident\b",
    "managing_director": r"\bmanaging director\b",
    "managing_partner": r"\bmanaging partner\b",
    "principal": r"\bprincipal\b",
    "partner": r"\bpartner\b",
    "cto": r"\b(?:cto|chief technology officer)\b",
    "cio": r"\b(?:cio|chief information officer)\b",
    "ciso": r"\b(?:ciso|chief information security officer)\b",
    "coo": r"\b(?:coo|chief operating officer)\b",
    "cfo": r"\b(?:cfo|chief financial officer)\b",
    "cmo": r"\b(?:cmo|chief marketing officer)\b",
    "cro": r"\b(?:cro|chief revenue officer)\b",
    "cco": r"\b(?:cco|chief commercial officer)\b",
    "cpo": r"\b(?:cpo|chief product officer)\b",
    "vp_sales": r"\b(?:vp|vice president)\s+(?:of\s+)?sales\b",
    "vp_marketing": r"\b(?:vp|vice president)\s+(?:of\s+)?marketing\b",
    "vp_it": r"\b(?:vp|vice president)\s+(?:of\s+)?(?:it|technology)\b",
    "director_sales": r"\b(?:sales director|director of sales)\b",
    "director_marketing": r"\b(?:marketing director|director of marketing)\b",
    "director_it": r"\b(?:(?:it|technology) director|director of (?:it|technology))\b",
    "director_engineering": r"\b(?:engineering director|director of engineering)\b",
    "general_manager": r"\bgeneral manager\b",
    "operations_manager": r"\boperations manager\b",
    "service_manager": r"\bservice manager\b",
    "director_operations": r"\b(?:director of operations|operations director)\b",
    "field_operations_manager": r"\bfield operations manager\b",
    "head": r"\bhead of\b",
    "director": r"\bdirector\b",
    "vp": r"\b(?:vp|vice president)\b",
    "manager": r"\bmanager\b",
}

EXECUTIVE_ROLES = {
    "ceo", "founder", "owner", "president",
    "managing_director", "managing_partner",
    "principal", "partner", "cto", "cio",
    "ciso", "coo", "cfo", "cmo", "cro",
    "cco", "cpo", "general_manager",
}

SENIOR_ROLES = {
    "vp_sales", "vp_marketing", "vp_it",
    "director_sales", "director_marketing",
    "director_it", "director_engineering",
    "general_manager", "operations_manager", "service_manager",
    "director_operations", "field_operations_manager",
    "head", "director", "vp",
}

DEPARTMENT_TERMS = {
    "sales": (
        "sales", "revenue", "commercial",
        "business development", "account",
    ),
    "marketing": (
        "marketing", "growth", "brand",
        "demand generation",
    ),
    "it": (
        "it", "technology", "information technology",
        "engineering", "cybersecurity", "security",
        "infrastructure",
    ),
    "technology": (
        "technology", "it", "engineering",
        "cybersecurity", "security",
    ),
    "operations": (
        "operations", "operational", "service manager",
        "field service", "service operations",
    ),
    "finance": ("finance", "accounting"),
    "executive": ("executive",),
    "product": ("product",),
    "human resources": ("human resources", "hr", "people", "talent"),
}


def normalize_linkedin_profile(value: str | None) -> str | None:
    """Normalize public LinkedIn profile URLs without claiming profile verification."""

    if not isinstance(value, str) or not value.strip():
        return None

    try:
        parsed = urlsplit(value.strip())

        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 80, 443)
        ):
            return None

        host = (parsed.hostname or "").casefold()

        if host not in {
            "linkedin.com",
            "www.linkedin.com",
            "m.linkedin.com",
        }:
            return None

        segments = [
            segment.strip()
            for segment in parsed.path.split("/")
            if segment.strip()
        ]

        if len(segments) < 2 or segments[0].casefold() not in {"in", "pub"}:
            return None

        if not re.fullmatch(r"[a-zA-Z0-9_%.-]+", segments[1]):
            return None

        path = "/" + "/".join(segments)
        return "https://www.linkedin.com" + path.casefold().rstrip("/")

    except ValueError:
        return None


def normalize_person_name(value: str | None) -> str:
    if not value:
        return ""

    value = unicodedata.normalize("NFKD", str(value))
    value = value.encode("ascii", "ignore").decode("ascii")
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def normalize_person_title(value: str | None) -> str:
    if not value:
        return ""

    title = str(value).casefold()

    aliases = (
        ("chief executive officer", "ceo"),
        ("chief technology officer", "cto"),
        ("chief information security officer", "ciso"),
        ("chief information officer", "cio"),
        ("chief operating officer", "coo"),
        ("chief financial officer", "cfo"),
        ("chief marketing officer", "cmo"),
        ("chief revenue officer", "cro"),
        ("chief commercial officer", "cco"),
        ("chief product officer", "cpo"),
        ("vice president", "vp"),
        ("co-founder", "cofounder"),
        ("co founder", "cofounder"),
    )

    for phrase, replacement in aliases:
        title = re.sub(
            r"\b" + re.escape(phrase) + r"\b",
            replacement,
            title,
        )

    tokens = re.findall(r"[a-z0-9]+", title)
    tokens = [token for token in tokens if token not in {"of", "the", "and"}]

    return " ".join(sorted(tokens))


def _title_roles(title: str | None) -> set[str]:
    text = str(title or "").casefold()

    return {
        role
        for role, pattern in ROLE_PATTERNS.items()
        if re.search(pattern, text, re.IGNORECASE)
    }


def person_identity_key(person: dict) -> str:
    linkedin = normalize_linkedin_profile(person.get("linkedin_url"))

    if linkedin:
        return "linkedin:" + linkedin

    return (
        "name:"
        + normalize_person_name(person.get("name"))
        + "|title:"
        + normalize_person_title(person.get("title"))
    )


def decision_maker_priority(
    person: dict,
    preferred_titles: list[str] | None = None,
    preferred_departments: list[str] | None = None,
) -> int:
    """Prioritize decision-makers using title seniority and campaign targeting."""

    title = str(person.get("title") or "").strip()

    if not title:
        return 0

    normalized = normalize_person_title(title)
    title_tokens = set(normalized.split())
    title_roles = _title_roles(title)

    for preferred in preferred_titles or []:
        requested = normalize_person_title(preferred)
        requested_tokens = set(requested.split())

        if requested and (
            requested == normalized
            or requested_tokens.issubset(title_tokens)
            or bool(title_roles & _title_roles(preferred))
        ):
            return 5

    title_text = title.casefold()

    for department in preferred_departments or []:
        department_key = str(department).strip().casefold()

        if not department_key:
            continue

        if department_key == "executive":
            if title_roles & EXECUTIVE_ROLES:
                return 5
            continue

        terms = DEPARTMENT_TERMS.get(
            department_key,
            (department_key,),
        )

        if any(term in title_text for term in terms):
            return 5

    # When a campaign specifies target titles or departments,
    # do not allow an unrelated generic management title to qualify.
    if preferred_titles or preferred_departments:
        return 0

    if title_roles & EXECUTIVE_ROLES:
        return 4

    if title_roles & SENIOR_ROLES:
        return 3

    if "manager" in title_roles:
        return 2

    return 0


def _same_person(first: dict, second: dict) -> bool:
    first_linkedin = normalize_linkedin_profile(
        first.get("linkedin_url")
    )
    second_linkedin = normalize_linkedin_profile(
        second.get("linkedin_url")
    )

    if first_linkedin and second_linkedin:
        return first_linkedin == second_linkedin

    first_name = normalize_person_name(first.get("name"))
    second_name = normalize_person_name(second.get("name"))

    if not first_name or first_name != second_name:
        return False

    first_title = normalize_person_title(first.get("title"))
    second_title = normalize_person_title(second.get("title"))

    if not first_title or not second_title:
        return True

    first_roles = _title_roles(first.get("title"))
    second_roles = _title_roles(second.get("title"))

    if first_roles and second_roles:
        return bool(first_roles & second_roles)

    return first_title == second_title


def _confidence(person: dict) -> float:
    try:
        value = float(person.get("confidence", 0))
    except (TypeError, ValueError):
        return 0.0

    if not math.isfinite(value):
        return 0.0

    return min(1.0, max(0.0, value))


def _unique_values(*groups) -> list:
    result = []
    seen = set()

    for group in groups:
        for value in group or []:
            if value is None:
                continue

            key = str(value).strip().casefold()

            if key and key not in seen:
                seen.add(key)
                result.append(value)

    return result


def _merge_person_records(first: dict, second: dict) -> dict:
    first_rank = (
        _confidence(first),
        decision_maker_priority(first),
        bool(normalize_linkedin_profile(first.get("linkedin_url"))),
    )
    second_rank = (
        _confidence(second),
        decision_maker_priority(second),
        bool(normalize_linkedin_profile(second.get("linkedin_url"))),
    )

    winner, other = (
        (first, second)
        if first_rank >= second_rank
        else (second, first)
    )

    merged = dict(winner)

    for key, value in other.items():
        if value not in (None, "", [], {}):
            if merged.get(key) in (None, "", [], {}):
                merged[key] = value

    merged["confidence"] = max(
        _confidence(first),
        _confidence(second),
    )

    linkedin = (
        normalize_linkedin_profile(first.get("linkedin_url"))
        or normalize_linkedin_profile(second.get("linkedin_url"))
    )

    if linkedin:
        merged["linkedin_url"] = linkedin
    else:
        merged.pop("linkedin_url", None)

    source_names = []

    for person in (first, second):
        source_names.extend(person.get("source_names") or [])

        for field in ("source_name", "source"):
            value = person.get(field)
            if value:
                source_names.append(value)

    source_urls = []

    for person in (first, second):
        source_urls.extend(person.get("source_urls") or [])

        value = person.get("source_url")
        if value:
            source_urls.append(value)

    merged["source_names"] = _unique_values(source_names)
    merged["source_urls"] = _unique_values(source_urls)
    merged["sources"] = _unique_values(
        merged.get("sources"),
        merged["source_names"],
    )

    return merged


def merge_decision_makers(
    *groups,
    limit: int = 10,
) -> list[dict]:
    """Merge duplicate people while preserving source evidence and confidence."""

    merged = []

    for group in groups:
        for person in group or []:
            if not isinstance(person, dict):
                continue

            name = str(person.get("name") or "").strip()

            if not name:
                continue

            candidate = dict(person)
            candidate["name"] = name

            linkedin = normalize_linkedin_profile(
                candidate.get("linkedin_url")
            )

            if linkedin:
                candidate["linkedin_url"] = linkedin
            else:
                candidate.pop("linkedin_url", None)

            match_index = next(
                (
                    index
                    for index, existing in enumerate(merged)
                    if _same_person(existing, candidate)
                ),
                None,
            )

            if match_index is None:
                merged.append(candidate)
            else:
                merged[match_index] = _merge_person_records(
                    merged[match_index],
                    candidate,
                )

    merged.sort(
        key=lambda person: (
            -decision_maker_priority(person),
            -_confidence(person),
            normalize_person_name(person.get("name")),
        )
    )

    try:
        maximum = max(0, int(limit))
    except (TypeError, ValueError):
        maximum = 10

    return merged[:maximum]


def relevant_decision_makers(
    people,
    preferred_titles: list[str] | None = None,
    preferred_departments: list[str] | None = None,
) -> list[dict]:
    """Return people with a recognized or explicitly requested decision role."""

    return [
        person
        for person in merge_decision_makers(people)
        if decision_maker_priority(
            person,
            preferred_titles=preferred_titles,
            preferred_departments=preferred_departments,
        ) > 0
    ]
