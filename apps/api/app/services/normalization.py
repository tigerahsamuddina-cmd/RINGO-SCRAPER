from __future__ import annotations

import re
from urllib.parse import urlparse


def normalize_phone(value: str | None) -> str:
    """Comparison key for phones. Formatting and extension text do not create duplicates."""
    if not value:
        return ""
    value = re.sub(r"(?:ext\.?|extension|x)\s*\d+$", "", value, flags=re.IGNORECASE)
    digits = re.sub(r"\D", "", value)
    # Normalize North American +1 prefixes so formatted local/international variants dedupe.
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def dedupe_phones(values: list[str] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        value = str(raw).strip()
        key = normalize_phone(value)
        if value and key and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def normalize_domain(website: str | None) -> str | None:
    if not website:
        return None
    candidate = website.strip()
    if not candidate:
        return None
    if not candidate.startswith(("http://", "https://")):
        candidate = f"https://{candidate}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host or None


def normalize_company(value: str) -> str:
    value = value.lower().strip()
    value = re.sub(r"\b(incorporated|inc|llc|ltd|limited|corp|corporation|company|co)\b", " ", value)
    return re.sub(r"[^a-z0-9]+", "", value)


def make_dedupe_key(company_name: str, website: str | None, city: str | None) -> str:
    domain = normalize_domain(website)
    if domain:
        return f"domain:{domain}"
    return f"name:{normalize_company(company_name)}|city:{(city or '').lower().strip()}"
