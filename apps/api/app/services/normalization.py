from __future__ import annotations

import re
from urllib.parse import urlparse

import phonenumbers
from phonenumbers import NumberParseException


_US_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME "
    "MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA "
    "RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)

_COUNTRY_REGION_ALIASES = {
    "us": "US",
    "usa": "US",
    "united states": "US",
    "united states of america": "US",
    "canada": "CA",
    "ca": "CA",
    "united kingdom": "GB",
    "uk": "GB",
    "great britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern ireland": "GB",
    "gb": "GB",
    "pakistan": "PK",
    "pk": "PK",
    "india": "IN",
    "in": "IN",
    "united arab emirates": "AE",
    "uae": "AE",
    "ae": "AE",
    "australia": "AU",
    "au": "AU",
    "new zealand": "NZ",
    "nz": "NZ",
    "singapore": "SG",
    "sg": "SG",
    "ireland": "IE",
    "ie": "IE",
    "germany": "DE",
    "de": "DE",
    "france": "FR",
    "fr": "FR",
    "netherlands": "NL",
    "the netherlands": "NL",
    "nl": "NL",
    "spain": "ES",
    "es": "ES",
    "italy": "IT",
    "it": "IT",
    "brazil": "BR",
    "br": "BR",
    "mexico": "MX",
    "mx": "MX",
    "philippines": "PH",
    "ph": "PH",
    "saudi arabia": "SA",
    "sa": "SA",
    "south africa": "ZA",
    "za": "ZA",
    "texas": "US",
    "california": "US",
    "new york": "US",
    "florida": "US",
    "illinois": "US",
    "washington": "US",
    "pennsylvania": "US",
    "ohio": "US",
    "georgia": "US",
    "arizona": "US",
}


def phone_region_from_country(country: str | None) -> str | None:
    """Resolve a country or a recognizable US state/location to a phone region."""

    if not country:
        return None

    parts = [
        re.sub(r"\s+", " ", part).strip().casefold()
        for part in str(country).split(",")
    ]

    for value in reversed(parts):
        if not value:
            continue

        alias = _COUNTRY_REGION_ALIASES.get(value)
        if alias:
            return alias

        if value.upper() in _US_STATE_CODES:
            return "US"

        candidate = value.upper()

        if (
            len(candidate) == 2
            and candidate in phonenumbers.SUPPORTED_REGIONS
        ):
            return candidate

    return None


def normalize_phone(
    value: str | None,
    default_region: str | None = None,
) -> str:
    """Return an E.164 comparison key for a structurally valid phone number."""

    if not value:
        return ""

    raw = str(value).strip()

    if not raw:
        return ""

    region = phone_region_from_country(default_region)

    digits = re.sub(r"\D", "", raw)

    # Preserve legacy support for an explicit +1 country-code number.
    if (
        not raw.startswith("+")
        and region is None
        and len(digits) == 11
        and digits.startswith("1")
    ):
        raw = "+" + digits

    try:
        parsed = phonenumbers.parse(raw, region)
    except NumberParseException:
        return ""

    if not phonenumbers.is_valid_number(parsed):
        return ""

    return phonenumbers.format_number(
        parsed,
        phonenumbers.PhoneNumberFormat.E164,
    )


def has_valid_phone(
    values: list[str] | None,
    default_region: str | None = None,
) -> bool:
    return any(
        normalize_phone(value, default_region)
        for value in (values or [])
    )


def dedupe_phones(
    values: list[str] | None,
    default_region: str | None = None,
) -> list[str]:
    """Keep the first display form of each valid international number."""

    result = []
    seen = set()

    for raw in values or []:
        value = str(raw).strip()
        key = normalize_phone(value, default_region)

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
    value = re.sub(
        r"\b(incorporated|inc|llc|ltd|limited|corp|corporation|company|co)\b",
        " ",
        value,
    )
    return re.sub(r"[^a-z0-9]+", "", value)


def make_dedupe_key(
    company_name: str,
    website: str | None,
    city: str | None,
) -> str:
    domain = normalize_domain(website)

    if domain:
        return f"domain:{domain}"

    return f"name:{normalize_company(company_name)}|city:{(city or '').lower().strip()}"
