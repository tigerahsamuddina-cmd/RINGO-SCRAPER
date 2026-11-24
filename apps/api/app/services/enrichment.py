from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.entities import WebsiteEnrichmentCache
from app.services.normalization import dedupe_phones
from app.services.decision_makers import (
    merge_decision_makers,
    person_identity_key,
)


EMAIL_PATTERN = re.compile(
    r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}",
    re.IGNORECASE,
)


BLOCKED_EMAIL_DOMAINS = (
    "sentry.wixpress.com",
    "sentry-next.wixpress.com",
    "wixpress.com",
)

BLOCKED_EMAIL_LOCAL = re.compile(
    r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|sentry)(?:[+._-]|$)",
    re.IGNORECASE,
)

# Common form placeholders that occasionally leak into scraped contact fields.
# This deliberately blocks only exact generic local parts; real named contacts
# at public mailbox providers remain usable but are classified as personal.
PLACEHOLDER_EMAIL_LOCAL_PARTS = frozenset({
    "your",
    "youremail",
    "yourname",
    "name",
    "email",
    "user",
    "test",
    "sample",
    "example",
    "firstname",
    "lastname",
    "enteremail",
    "placeholder",
})

PERSONAL_EMAIL_DOMAINS = frozenset({
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.ca",
    "outlook.com",
    "hotmail.com",
    "hotmail.co.uk",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "gmx.com",
    "mail.com",
    "yandex.com",
    "fastmail.com",
})


def is_valid_business_email(value: str) -> bool:
    """Validate address syntax and domain structure, not deliverability."""

    email = (value or "").strip()

    if not email:
        return False

    try:
        validated = validate_email(
            email,
            check_deliverability=False,
            allow_smtputf8=False,
        )
    except EmailNotValidError:
        return False

    normalized = validated.normalized.strip().lower()
    local, domain = normalized.rsplit("@", 1)

    if BLOCKED_EMAIL_LOCAL.search(local) or local in PLACEHOLDER_EMAIL_LOCAL_PARTS:
        return False

    if any(
        domain == blocked or domain.endswith("." + blocked)
        for blocked in BLOCKED_EMAIL_DOMAINS
    ):
        return False

    if domain in {"example.com", "example.org", "example.net"}:
        return False

    return True


def filter_business_emails(values) -> list[str]:
    return sorted({
        str(value).strip().lower()
        for value in (values or [])
        if is_valid_business_email(str(value))
    })


def classify_email_address(value: str) -> str:
    """Classify a valid address without claiming mailbox deliverability."""

    if not is_valid_business_email(value):
        return "invalid"

    domain = str(value).strip().rsplit("@", 1)[-1].casefold()
    return "personal" if domain in PERSONAL_EMAIL_DOMAINS else "business"


DECISION_TITLE_PATTERN = re.compile(
    r"\b(Chief Executive Officer|CEO|Founder|Co-Founder|Co Founder|"
    r"Owner|President|Managing Director|Managing Partner|Principal|Partner|"
    r"Chief Technology Officer|CTO|Chief Information Officer|CIO|"
    r"Chief Information Security Officer|CISO|"
    r"Chief Operating Officer|COO|Chief Financial Officer|CFO|"
    r"Chief Marketing Officer|CMO|Chief Revenue Officer|CRO|"
    r"Chief Commercial Officer|CCO|Chief People Officer|"
    r"Chief Product Officer|CPO|Finance Director|General Manager|"
    r"Operations Manager|Service Manager|Field Operations Manager|"
    r"Director of Operations|Operations Director|VP of Operations|"
    r"Vice President of Operations|"
    r"vCIO|IT Director|Director of IT|IT Manager|Manager of IT|"
    r"Head of IT|Head of Technology|Vice President of IT|VP of IT|"
    r"Vice President of Sales|VP of Sales|"
    r"Vice President of Marketing|VP of Marketing|"
    r"Sales Director|Marketing Director)\b",
    re.IGNORECASE,
)





PERSON_NAME_PATTERN = re.compile(
    r"^[^\W\d_][\w'.-]{1,30}"
    r"(?:\s+(?:[^\W\d_][\w'.-]{1,30}"
    r"|de|van|von|del|da|dos)){1,3}$"
)

MAX_PAGE_BYTES = 2_000_000
MAX_EMAILS = 10
MAX_PHONES = 5
MAX_DECISION_MAKERS = 10
MAX_PAGES_PER_WEBSITE = 5
MAX_CANDIDATE_LINKS = 150
MAX_SITEMAP_DOCUMENTS = 3
MAX_SITEMAP_URLS = 150
MAX_SITEMAP_BYTES = 1_000_000


COMMON_COMPANY_PATHS = (
    "/leadership",
    "/our-team",
    "/team",
    "/about/leadership",
    "/executive-team",
    "/management",
    "/company/team",
    "/about-us",
    "/about",
    "/contact",
)



LEADERSHIP_PATH_PATTERN = re.compile(
    r"(leadership|management|executive|team|people|staff|board|founder)",
    re.IGNORECASE,
)

ABOUT_PATH_PATTERN = re.compile(
    r"(about|who-we-are|our-story|company|corporate)",
    re.IGNORECASE,
)


CONTACT_PATH_PATTERN = re.compile(
    r"(contact|about|company|corporate|team|leadership|our-team|"
    r"staff|management|executive|people|who-we-are|board|founder)",
    re.IGNORECASE,
)


class WebsiteParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.description = ""
        self.visible_text = []
        self.mailto = []
        self.telephones = []
        self.links = []
        self.jsonld = []
        self.semantic_blocks = []
        self._semantic_block_stack = []
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li"}:
            block = {"tag": tag, "text": ""}
            self.semantic_blocks.append(block)
            self._semantic_block_stack.append(block)

        if tag == "title":
            self._in_title = True

        if tag == "meta":
            if attrs.get("name", "").lower() == "description":
                self.description = attrs.get("content", "")

        if tag == "script" and (
            attrs.get("type", "").lower() == "application/ld+json"
        ):
            self._in_jsonld = True
            self._jsonld_buffer = []

        href = attrs.get("href", "")

        if href.lower().startswith("mailto:"):
            email = unquote(href[7:].split("?")[0]).strip()
            self.mailto.append(email)

        elif href.lower().startswith("tel:"):
            self.telephones.append(unquote(href[4:].split("?")[0]))

        elif tag == "a" and href:
            self.links.append(href)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

        if tag == "script" and self._in_jsonld:
            self.jsonld.append("".join(self._jsonld_buffer))
            self._jsonld_buffer = []
            self._in_jsonld = False

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li"}:
            for index in range(
                len(self._semantic_block_stack) - 1, -1, -1
            ):
                if self._semantic_block_stack[index]["tag"] == tag:
                    del self._semantic_block_stack[index:]
                    break

    def handle_data(self, data):
        if self._in_jsonld:
            self._jsonld_buffer.append(data)
            return

        if self._in_title:
            self.title += data

        self.visible_text.append(data)

        if self._semantic_block_stack:
            self._semantic_block_stack[-1]["text"] += data


def _is_public_url(url: str) -> bool:
    """Reject non-web schemes, local addresses and private network targets."""
    try:
        parsed = urlsplit(url)

        if parsed.scheme not in ("http", "https"):
            return False

        if parsed.username or parsed.password or not parsed.hostname:
            return False

        if parsed.port not in (None, 80, 443):
            return False

        host = parsed.hostname.lower()

        if host == "localhost" or host.endswith(
            (".localhost", ".local", ".internal")
        ):
            return False

        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            records = socket.getaddrinfo(
                host,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
            addresses = [
                ipaddress.ip_address(record[4][0])
                for record in records
            ]

        return bool(addresses) and all(
            address.is_global for address in addresses
        )

    except (ValueError, OSError):
        return False


def _normalize_website(value: str) -> str | None:
    value = (value or "").strip()

    if not value:
        return None

    if not value.startswith(("http://", "https://")):
        value = "https://" + value

    return value


def _same_host(first: str, second: str) -> bool:
    return (
        urlsplit(first).hostname or ""
    ).lower() == (
        urlsplit(second).hostname or ""
    ).lower()


def _extract_linkedin_url(values):
    if isinstance(values, str):
        values = [values]

    for value in values or []:
        if not isinstance(value, str):
            continue

        try:
            parsed = urlsplit(value.strip())
            host = (parsed.hostname or "").lower()

            if (
                parsed.scheme in ("http", "https")
                and host in {"linkedin.com", "www.linkedin.com"}
                and parsed.path.startswith(("/in/", "/pub/"))
            ):
                return f"https://www.linkedin.com{parsed.path}"

        except ValueError:
            continue

    return None




_PUBLISHED_METRIC_NUMBER = (
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*(?:k|m|b|thousand|million|billion))?"
)
_EMPLOYEE_TERMS = (
    r"(?:employees?|team\s+members?|staff(?:\s+members?)?|people)"
)
_EMPLOYEE_QUALIFIER = (
    r"(?:more\s+than|over|at\s+least|above|nearly|almost|"
    r"approximately|approx\.?|about|around|roughly|up\s+to)"
)
_EMPLOYEE_TEXT_PATTERNS = (
    re.compile(
        rf"\b(?P<qual>{_EMPLOYEE_QUALIFIER})?\s*"
        rf"(?P<number>{_PUBLISHED_METRIC_NUMBER})\s*(?P<plus>\+)?\s*"
        rf"(?:full[- ]time\s+)?(?P<unit>{_EMPLOYEE_TERMS})\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?P<unit>{_EMPLOYEE_TERMS})\s*(?:of|:)?\s*"
        rf"(?P<qual>{_EMPLOYEE_QUALIFIER})?\s*"
        rf"(?P<number>{_PUBLISHED_METRIC_NUMBER})\s*(?P<plus>\+)?\b",
        re.IGNORECASE,
    ),
)
_REVENUE_AMOUNT = (
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s*(?:k|m|b|thousand|million|billion))?"
)
_REVENUE_TEXT_PATTERNS = (
    re.compile(
        rf"(?P<amount>(?:US\$|USD\s*|[$€£])\s*{_REVENUE_AMOUNT})"
        rf"\s*(?:in\s+)?(?:annual\s+)?(?:revenue|sales)\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:annual\s+revenue|sales\s+revenue|annual\s+sales|revenue)"
        rf"\s*(?:of|is|was|:)?\s*"
        rf"(?P<amount>(?:US\$|USD\s*|[$€£])?\s*{_REVENUE_AMOUNT})",
        re.IGNORECASE,
    ),
)


def _published_metric_number(raw: str) -> int | None:
    """Convert a published count such as 2,500, 15k or 1.2 million."""
    value = re.sub(r"\s+", "", str(raw or "").casefold()).replace(",", "")
    multiplier = 1
    for suffix, factor in (
        ("billion", 1_000_000_000), ("million", 1_000_000),
        ("thousand", 1_000), ("k", 1_000), ("m", 1_000_000),
        ("b", 1_000_000_000),
    ):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
            multiplier = factor
            break
    try:
        number = float(value) * multiplier
    except (TypeError, ValueError):
        return None
    if number <= 0 or number > 10_000_000_000:
        return None
    return int(round(number))


def _extract_published_firmographics(
    visible_text: str,
    semantic_blocks: list[dict] | None = None,
    page_url: str | None = None,
) -> dict:
    """Extract company metrics only when their page context supports attribution.

    Bare counts appearing in testimonials, client examples, case studies or
    unrelated page copy are deliberately ignored. A company overview heading
    or a first-person statement about the company's own workforce is required.
    """
    result = {
        "employee_count": None,
        "employee_range": None,
        "annual_revenue": None,
        "founded_year": None,
        "company_type": None,
        "headquarters": None,
        "firmographic_source": None,
        "firmographic_confidence": None,
        "firmographic_evidence": {},
    }

    about_heading = re.compile(
        r"\b(?:at a glance|about(?: us| our company)?|our company|"
        r"company overview|company profile|by the numbers|our team|"
        r"our people|leadership|who we are|our workforce|facts and figures)\b",
        re.IGNORECASE,
    )
    first_person_workforce = re.compile(
        r"\bwe\s+(?:currently\s+)?(?:employ|employs|employed)\b"
        r"|\bwe\s+have\s+(?:a team of\s+)?(?:more than\s+|over\s+|at least\s+)?"
        r"[\d,]+\s+(?:employees|people|team members)\b"
        r"|\bour\s+(?:company|team|workforce|staff)\b",
        re.IGNORECASE,
    )
    third_party_context = re.compile(
        r"\b(?:customers?|clients?|partners?|suppliers?|vendors?|"
        r"competitors?|industry|market|projects?|portfolio companies|"
        r"businesses we serve)\b",
        re.IGNORECASE,
    )

    parsed = urlsplit(page_url or "")
    path_context = bool(
        re.search(r"/(?:about(?:-us)?|our-team|team|leadership|company)(?:/|$)", parsed.path or "", re.I)
    )

    trusted_blocks: list[tuple[str, str]] = []
    current_heading = ""
    if semantic_blocks:
        for block in semantic_blocks:
            if not isinstance(block, dict):
                continue
            value = unescape(re.sub(r"\s+", " ", str(block.get("text") or ""))).strip()
            if not value:
                continue
            tag = str(block.get("tag") or "").casefold()
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                current_heading = value
                continue
            first_person = bool(first_person_workforce.search(value))
            third_party = bool(third_party_context.search(value))
            section_context = bool(about_heading.search(current_heading))
            if (section_context or first_person or path_context) and (
                not third_party or first_person
            ):
                trusted_blocks.append((value, current_heading))
    else:
        value = unescape(re.sub(r"\s+", " ", str(visible_text or ""))).strip()
        if value:
            first_person = bool(first_person_workforce.search(value))
            third_party = bool(third_party_context.search(value))
            if (first_person or path_context) and (not third_party or first_person):
                trusted_blocks.append((value, ""))

    if not trusted_blocks:
        return result

    employee_match = None
    employee_block = None
    for block_text, heading in trusted_blocks:
        for pattern in _EMPLOYEE_TEXT_PATTERNS:
            match = pattern.search(block_text)
            if not match:
                continue
            prefix = block_text[max(0, match.start() - 8):match.start()]
            if re.search(r"[\d]\s*[-–—]\s*$", prefix):
                continue
            qualifier = (match.groupdict().get("qual") or "").casefold().strip()
            number = _published_metric_number(match.group("number"))
            if number is None or qualifier == "up to":
                continue
            employee_match = match
            employee_block = (block_text, heading)
            break
        if employee_match:
            break

    if employee_match and employee_block:
        block_text, heading = employee_block
        qualifier = (employee_match.groupdict().get("qual") or "").casefold().strip()
        number = _published_metric_number(employee_match.group("number"))
        has_plus = bool(employee_match.groupdict().get("plus"))
        approximate = qualifier in {
            "nearly", "almost", "approximately", "approx.", "approx",
            "about", "around", "roughly",
        }
        lower_bound = has_plus or qualifier in {
            "more than", "over", "at least", "above",
        }
        if lower_bound:
            result["employee_range"] = f"{number:,}+"
        elif approximate:
            result["employee_range"] = f"Approx. {number:,}"
        else:
            result["employee_count"] = number
            result["employee_range"] = _employee_band(number)
        result["firmographic_confidence"] = 0.84 if not approximate else 0.76
        result["firmographic_evidence"]["employee_count" if result["employee_count"] is not None else "employee_range"] = {
            "value": result["employee_count"] if result["employee_count"] is not None else result["employee_range"],
            "claim": employee_match.group(0)[:240],
            "text": block_text[:500],
            "heading": heading[:160] or None,
            "source_type": "Published company website text",
            "source_url": page_url,
        }

    revenue_match = None
    revenue_block = None
    for block_text, heading in trusted_blocks:
        for pattern in _REVENUE_TEXT_PATTERNS:
            match = pattern.search(block_text)
            if match:
                revenue_match = match
                revenue_block = (block_text, heading)
                break
        if revenue_match:
            break
    if revenue_match and revenue_block:
        amount = re.sub(r"\s+", " ", revenue_match.group("amount")).strip()
        if amount and len(amount) <= 100:
            result["annual_revenue"] = amount[:120]
            result["firmographic_confidence"] = max(
                float(result["firmographic_confidence"] or 0), 0.82
            )
            block_text, heading = revenue_block
            result["firmographic_evidence"]["annual_revenue"] = {
                "value": result["annual_revenue"],
                "claim": revenue_match.group(0)[:240],
                "text": block_text[:500],
                "heading": heading[:160] or None,
                "source_type": "Published company website text",
                "source_url": page_url,
            }

    founded_match = None
    founded_block = None
    for block_text, heading in trusted_blocks:
        match = re.search(
            r"\b(?:founded|established)(?:\s+(?:in|since))?\s+(17\d{2}|18\d{2}|19\d{2}|20\d{2})\b",
            block_text,
            re.IGNORECASE,
        )
        if match:
            founded_match = match
            founded_block = (block_text, heading)
            break
    if founded_match and founded_block:
        result["founded_year"] = int(founded_match.group(1))
        result["firmographic_confidence"] = max(
            float(result["firmographic_confidence"] or 0), 0.80
        )
        block_text, heading = founded_block
        result["firmographic_evidence"]["founded_year"] = {
            "value": result["founded_year"],
            "claim": founded_match.group(0)[:240],
            "text": block_text[:500],
            "heading": heading[:160] or None,
            "source_type": "Published company website text",
            "source_url": page_url,
        }

    if result["firmographic_evidence"]:
        result["firmographic_source"] = "Company website · Published text"
    return result


def _company_entity_name_key(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    normalized = normalized.encode("ascii", "ignore").decode("ascii").casefold()
    normalized = normalized.replace("&", " and ")
    tokens = re.findall(r"[a-z0-9]+", normalized)
    suffixes = {
        "inc", "incorporated", "llc", "ltd", "limited", "corp",
        "corporation", "company", "co", "plc", "gmbh", "pty", "sarl",
    }
    while tokens and tokens[0] == "the":
        tokens.pop(0)
    while tokens and tokens[-1] in suffixes:
        tokens.pop()
    return " ".join(tokens)


def _company_entity_matches(expected_name: str, actual_name) -> bool:
    """Require an exact normalized JSON-LD organization name match."""
    if isinstance(actual_name, dict):
        actual_name = actual_name.get("name") or actual_name.get("@value")
    expected_key = _company_entity_name_key(expected_name)
    actual_key = _company_entity_name_key(str(actual_name or ""))
    return bool(expected_key and actual_key and expected_key == actual_key)


def _employee_band(count: int) -> str:
    bands = (
        (10, "1–10"), (50, "11–50"), (100, "51–100"),
        (200, "101–200"), (500, "201–500"), (1000, "501–1,000"),
        (5000, "1,001–5,000"), (10000, "5,001–10,000"),
    )
    for upper, label in bands:
        if count <= upper:
            return label
    return "10,001+"



def _extract_company_firmographics(
    json_documents,
    page_url,
    visible_text="",
    company_name: str | None = None,
    semantic_blocks: list[dict] | None = None,
):
    """Read only explicit company facts published in Schema.org JSON-LD."""
    result = {
        "employee_count": None,
        "employee_range": None,
        "annual_revenue": None,
        "founded_year": None,
        "company_type": None,
        "headquarters": None,
        "firmographic_source": None,
        "firmographic_confidence": None,
        "firmographic_evidence": {},
    }
    organization_types = {
        "Organization", "LocalBusiness", "Corporation", "ProfessionalService",
        "HomeAndConstructionBusiness", "HVACBusiness", "Plumber", "Electrician",
    }

    def parse_employee_value(value):
        if isinstance(value, dict):
            exact = value.get("value")
            minimum = value.get("minValue")
            maximum = value.get("maxValue")
            if exact is not None:
                return parse_employee_value(exact)
            try:
                low = int(minimum) if minimum is not None else None
                high = int(maximum) if maximum is not None else None
            except (TypeError, ValueError):
                return None, None
            if low is not None and high is not None and low == high:
                return low, None
            if low is not None or high is not None:
                return None, f"{low if low is not None else '?'}–{high if high is not None else '?'}"
            return None, None
        try:
            number = int(str(value).replace(",", "").strip())
            return (number, None) if number >= 0 else (None, None)
        except (TypeError, ValueError):
            return None, None

    def employee_band(count):
        if count is None:
            return None
        bands = (
            (10, "1–10"), (50, "11–50"), (100, "51–100"),
            (200, "101–200"), (500, "201–500"), (1000, "501–1,000"),
            (5000, "1,001–5,000"), (10000, "5,001–10,000"),
        )
        for upper, label in bands:
            if count <= upper:
                return label
        return "10,001+"

    nodes = []
    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            node_type = node.get("@type", [])
            if isinstance(node_type, str):
                node_type = [node_type]
            if any(str(value).split("/")[-1] in organization_types or str(value).endswith("Business") for value in node_type):
                nodes.append(node)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)

    for document in json_documents or []:
        try:
            walk(json.loads(document))
        except (ValueError, TypeError):
            continue

    # JSON-LD often contains third-party widgets, embedded client records or
    # multiple organizations. When we know the prospect identity, accept only
    # a node whose own name exactly matches the company being enriched.
    if company_name:
        nodes = [
            node for node in nodes
            if _company_entity_matches(company_name, node.get("name"))
        ]

    text_facts = _extract_published_firmographics(
        visible_text,
        semantic_blocks=semantic_blocks,
        page_url=page_url,
    )
    if not nodes:
        return text_facts

    # Prefer the most complete Organization/LocalBusiness node.
    nodes.sort(key=lambda node: sum(
        node.get(key) not in (None, "", [], {})
        for key in ("numberOfEmployees", "annualRevenue", "foundingDate", "address", "@type")
    ), reverse=True)
    node = nodes[0]

    count, explicit_range = parse_employee_value(node.get("numberOfEmployees"))
    if count is not None:
        result["employee_count"] = count
        result["employee_range"] = employee_band(count)
        result["firmographic_evidence"]["employee_count"] = {
            "value": count,
            "claim": f"numberOfEmployees: {node.get('numberOfEmployees')}",
            "source_type": "Schema.org JSON-LD",
            "source_url": page_url,
            "entity_name": str(node.get("name") or "")[:200],
        }
    elif explicit_range:
        result["employee_range"] = explicit_range
        result["firmographic_evidence"]["employee_range"] = {
            "value": explicit_range,
            "claim": f"numberOfEmployees: {node.get('numberOfEmployees')}",
            "source_type": "Schema.org JSON-LD",
            "source_url": page_url,
            "entity_name": str(node.get("name") or "")[:200],
        }

    revenue = node.get("annualRevenue")
    if isinstance(revenue, dict):
        value = revenue.get("value")
        currency = revenue.get("currency")
        if value is not None:
            revenue = f"{currency} {value}".strip() if currency else str(value)
    if isinstance(revenue, (str, int, float)):
        revenue_text = str(revenue).strip()
        if revenue_text:
            result["annual_revenue"] = revenue_text[:120]
            result["firmographic_evidence"]["annual_revenue"] = {
                "value": result["annual_revenue"],
                "claim": f"annualRevenue: {revenue_text}"[:240],
                "source_type": "Schema.org JSON-LD",
                "source_url": page_url,
                "entity_name": str(node.get("name") or "")[:200],
            }

    founded = str(node.get("foundingDate") or "").strip()
    year_match = re.match(r"^(\d{4})", founded)
    if year_match:
        result["founded_year"] = int(year_match.group(1))
        result["firmographic_evidence"]["founded_year"] = {
            "value": result["founded_year"],
            "claim": f"foundingDate: {founded[:80]}",
            "source_type": "Schema.org JSON-LD",
            "source_url": page_url,
            "entity_name": str(node.get("name") or "")[:200],
        }

    node_type = node.get("@type", [])
    if isinstance(node_type, str):
        node_type = [node_type]
    business_types = [
        str(value).split("/")[-1]
        for value in node_type
        if str(value).split("/")[-1] not in {"Organization", "LocalBusiness"}
    ]
    if business_types:
        result["company_type"] = ", ".join(business_types)[:120]

    address = node.get("address")
    if isinstance(address, dict):
        parts = [
            address.get("streetAddress"),
            address.get("addressLocality"),
            address.get("addressRegion"),
            address.get("postalCode"),
            address.get("addressCountry"),
        ]
        address_text = ", ".join(str(value).strip() for value in parts if value)
        if address_text:
            result["headquarters"] = address_text[:500]
    elif isinstance(address, str) and address.strip():
        result["headquarters"] = address.strip()[:500]

    schema_has_facts = any(result[key] is not None for key in (
        "employee_count", "employee_range", "annual_revenue",
        "founded_year", "company_type", "headquarters",
    ))
    if schema_has_facts:
        result["firmographic_source"] = "Company website · Schema.org"
        result["firmographic_confidence"] = 0.96

    # Structured values take precedence. Text-based claims fill only gaps.
    for field in (
        "employee_count", "employee_range", "annual_revenue", "founded_year",
        "company_type", "headquarters",
    ):
        if result.get(field) is None and text_facts.get(field) is not None:
            result[field] = text_facts[field]
            if text_facts.get("firmographic_evidence", {}).get(field):
                result["firmographic_evidence"][field] = text_facts["firmographic_evidence"][field]

    if text_facts.get("firmographic_source"):
        sources = [
            value.strip()
            for value in str(result.get("firmographic_source") or "").split(";")
            if value.strip()
        ]
        sources.append(text_facts["firmographic_source"])
        result["firmographic_source"] = "; ".join(dict.fromkeys(sources))
        result["firmographic_confidence"] = max(
            float(result.get("firmographic_confidence") or 0),
            float(text_facts.get("firmographic_confidence") or 0),
        )

    return result


def _extract_decision_makers(json_documents, page_url):
    people = {}

    def walk(node, inherited_role=None):
        if isinstance(node, list):
            for item in node:
                walk(item, inherited_role)
            return

        if not isinstance(node, dict):
            return

        node_type = node.get("@type", [])
        if isinstance(node_type, str):
            node_type = [node_type]

        if "Person" in node_type:
            name = str(node.get("name", "")).strip()
            title = str(
                node.get("jobTitle") or node.get("roleName")
                or inherited_role or ""
            ).strip()

            if name and title and DECISION_TITLE_PATTERN.search(title):
                person = {
                    "name": name,
                    "title": title,
                    "source": "public_company_website_jsonld",
                    "source_url": page_url,
                    "confidence": 0.98,
                    "linkedin_url": _extract_linkedin_url(
                        node.get("sameAs") or []
                    ),
                }

                people[person_identity_key(person)] = person

        for key, value in node.items():
            role = inherited_role

            if key.lower() in {"founder", "founders"}:
                role = "Founder"

            walk(value, role)

    for document in json_documents:
        try:
            walk(json.loads(document))
        except (ValueError, TypeError):
            continue

    return merge_decision_makers(people.values())


_NON_PERSON_NAME_TERMS = {
    "future", "proof", "it", "solutions", "co", "managed",
    "cabling", "services", "connect", "with", "us", "choose",
    "technology", "partner", "partners", "trust", "for",
    "become", "about", "our", "meet", "team", "leadership",
    "executive", "management", "contact", "board", "directors",
    "people", "support", "marketing", "hosting", "web", "cloud",
    "security", "company", "business", "home", "blog", "news",
    "customer", "success", "testimonial", "testimonials",
    "review", "reviews", "chief", "officer", "founder",
    "president", "director", "manager", "head", "vice",
    "sales", "systems", "group", "global", "professional",
    "at", "the", "of", "and", "your", "you", "can", "learn",
}


def _looks_like_person_name(value):
    value = re.sub(r"\s+", " ", (value or "")).strip(" -|,:;")

    excluded = {
        "meet our team",
        "our team",
        "leadership team",
        "executive team",
        "management team",
        "our leadership",
        "about us",
        "contact us",
        "board of directors",
        "our people",
    }

    if value.casefold() in excluded:
        return False

    if not PERSON_NAME_PATTERN.fullmatch(value):
        return False

    words = re.findall(
        r"[^\W\d_]+",
        value.casefold(),
        flags=re.UNICODE,
    )

    if not 2 <= len(words) <= 4:
        return False

    if any(word in _NON_PERSON_NAME_TERMS for word in words):
        return False

    return True



def _extract_decision_makers_from_blocks(blocks, page_url):
    people = {}

    acceptable_previous_tags = {
        "p", "h1", "h2", "h3", "h4", "h5", "h6"
    }

    for index, block in enumerate(blocks):
        value = re.sub(
            r"\s+", " ", block.get("text", "")
        ).strip()

        if not value:
            continue

        matches = list(DECISION_TITLE_PATTERN.finditer(value))

        if not matches:
            continue

        # Reject references with additional text after the title.
        # Example: "Ben Gabler CEO, Rocket.net".
        trailing = value[matches[-1].end():].strip(
            " \t\r\n-|,:;&/()"
        )

        if trailing:
            continue

        remaining = value

        for match in reversed(matches):
            remaining = (
                remaining[:match.start()]
                + " "
                + remaining[match.end():]
            )

        remaining = re.sub(
            r"[\s,;|:&/()\-]+",
            " ",
            remaining,
        ).strip()

        remaining = re.sub(
            r"\b(?:and|of|the)\b",
            " ",
            remaining,
            flags=re.IGNORECASE,
        )

        remaining = re.sub(
            r"\s+", " ", remaining
        ).strip()

        name = None

        # Inline format: John Smith, Chief Executive Officer.
        if _looks_like_person_name(remaining):
            name = remaining

        # Separate format:
        # <p>John Smith</p><p>Chief Executive Officer</p>
        # Also supports a preceding name heading.
        elif not remaining and index > 0:
            previous_block = blocks[index - 1]

            previous_tag = str(
                previous_block.get("tag", "")
            ).lower()

            previous_name = re.sub(
                r"\s+",
                " ",
                previous_block.get("text", ""),
            ).strip()

            if (
                previous_tag in acceptable_previous_tags
                and _looks_like_person_name(previous_name)
            ):
                name = previous_name

        if not name:
            continue

        title_parts = []
        seen_titles = set()

        for match in matches:
            title_part = match.group(0).strip()
            key = title_part.casefold()

            if key not in seen_titles:
                title_parts.append(title_part)
                seen_titles.add(key)

        person = {
            "name": name,
            "title": " / ".join(title_parts),
            "source": "public_company_website_html",
            "source_url": page_url,
            "confidence": 0.84,
            "linkedin_url": None,
        }

        people[person_identity_key(person)] = person

    return merge_decision_makers(people.values())




def _merge_decision_makers(*groups):
    return merge_decision_makers(*groups)


def _parse_page(
    page_url: str,
    html: str,
    default_region: str | None = None,
    company_name: str | None = None,
) -> dict:
    parser = WebsiteParser()
    parser.feed(html)

    emails = filter_business_emails(
        parser.mailto
        + [
            match.group(0)
            for match in EMAIL_PATTERN.finditer(
                " ".join(parser.visible_text)
            )
        ]
    )

    phones = dedupe_phones(
        parser.telephones,
        default_region=default_region,
    )
    candidates = {}

    # Inspect a larger set of homepage links.
    for link in parser.links[:MAX_CANDIDATE_LINKS]:
        candidate = urljoin(page_url, link)

        try:
            parsed = urlsplit(candidate)
        except ValueError:
            continue

        if (
            parsed.scheme not in ("http", "https")
            or not _same_host(page_url, candidate)
        ):
            continue

        # Remove fragments so /company/ and /company/#contact
        # are treated as the same page.
        candidate = candidate.split("#", 1)[0]

        try:
            parsed = urlsplit(candidate)
        except ValueError:
            continue

        path = parsed.path

        if not CONTACT_PATH_PATTERN.search(path):
            continue

        if LEADERSHIP_PATH_PATTERN.search(path):
            priority = 0
        elif ABOUT_PATH_PATTERN.search(path):
            priority = 1
        else:
            priority = 2

        candidates[candidate] = min(
            priority,
            candidates.get(candidate, priority),
        )

    contact_urls = sorted(
        candidates,
        key=lambda url: (candidates[url], url),
    )

    jsonld_people = _extract_decision_makers(
        parser.jsonld, page_url
    )

    html_people = _extract_decision_makers_from_blocks(
        parser.semantic_blocks, page_url
    )
    firmographics = _extract_company_firmographics(
        parser.jsonld,
        page_url,
        visible_text=" ".join(parser.visible_text),
        company_name=company_name,
        semantic_blocks=parser.semantic_blocks,
    )

    return {
        "emails": emails[:MAX_EMAILS],
        "phones": phones[:MAX_PHONES],
        "decision_makers": _merge_decision_makers(
            jsonld_people, html_people
        ),
        "description": parser.description.strip() or None,
        **firmographics,
        "contact_url": contact_urls[0] if contact_urls else None,
        "contact_urls": contact_urls,
    }



def _public_url_failure_reason(url: str) -> tuple[str, str]:
    """Classify why a URL failed the public-network safety check."""
    try:
        parsed = urlsplit(str(url))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return "invalid_url", "Website URL must use HTTP or HTTPS and include a host."
        if parsed.username or parsed.password:
            return "unsafe_url", "Website URLs containing embedded credentials are blocked."
        if parsed.port not in (None, 80, 443):
            return "unsafe_url", "Website uses a non-standard port that RINGO blocks."
        host = parsed.hostname.lower()
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return "unsafe_address", "Website resolves to a local or internal host."
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                records = socket.getaddrinfo(
                    host,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                    type=socket.SOCK_STREAM,
                )
            except socket.gaierror:
                return "dns_error", "DNS lookup failed for the website host."
            except OSError:
                return "dns_error", "The website host could not be resolved."
            addresses = [
                ipaddress.ip_address(record[4][0])
                for record in records
            ]
        if not addresses:
            return "dns_error", "The website host returned no IP addresses."
        if not all(address.is_global for address in addresses):
            return "unsafe_address", "Website resolves to a non-public IP address."
    except (TypeError, ValueError):
        return "invalid_url", "Website URL is invalid."
    except OSError:
        return "dns_error", "The website host could not be resolved."
    return "url_validation_failed", "Website URL did not pass public-network validation."


def _safe_diagnostic_website_url(url: str) -> str:
    """Return a report-safe URL without credentials, query strings or fragments."""
    try:
        parsed = urlsplit(str(url))
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = parsed.port
        if port and port not in (80, 443):
            host = f"{host}:{port}"
        return f"{parsed.scheme}://{host}{parsed.path or '/'}"
    except (TypeError, ValueError):
        return "Invalid website URL"


def _fetch_html_with_final_url(client, url, diagnostics=None):
    """Fetch HTML with bounded retries and an optional structured failure record.

    Every retry and redirect is revalidated against the public-URL guard.
    The optional diagnostics object is populated only when the homepage fetch
    fails; callers that do not request diagnostics keep the original return
    contract of (HTML, final URL) or None.
    """
    current_url = str(url)
    visited = set()
    redirect_statuses = {301, 302, 303, 307, 308}
    retryable_statuses = {408, 425, 429}
    max_redirects = 5
    max_attempts = 3
    requests_attempted = 0

    def fail(
        category,
        message,
        *,
        status=None,
        content_type=None,
        retries_exhausted=False,
    ):
        if diagnostics is not None:
            diagnostics.clear()
            diagnostics.update({
                "category": category,
                "message": message,
                "attempts": requests_attempted,
                "http_status": status,
                "content_type": content_type,
                "retries_exhausted": retries_exhausted,
            })
        return None

    for redirect_count in range(max_redirects + 1):
        if not _is_public_url(current_url):
            category, message = _public_url_failure_reason(current_url)
            return fail(category, message)

        try:
            request_key = str(httpx.URL(current_url))
            if request_key in visited:
                return fail("redirect_loop", "Website redirect loop detected.")
            visited.add(request_key)
        except (TypeError, ValueError):
            return fail("invalid_url", "Website URL could not be parsed.")

        for attempt in range(max_attempts):
            if not _is_public_url(current_url):
                category, message = _public_url_failure_reason(current_url)
                return fail(category, message)

            try:
                requests_attempted += 1
                with client.stream("GET", current_url) as response:
                    if response.status_code in redirect_statuses:
                        location = response.headers.get("location")
                        if not location:
                            return fail(
                                "redirect_error",
                                "Website returned a redirect without a Location header.",
                                status=response.status_code,
                            )
                        if redirect_count >= max_redirects:
                            return fail(
                                "redirect_limit",
                                "Website exceeded the five-redirect safety limit.",
                                status=response.status_code,
                            )

                        next_url = urljoin(str(response.url), location)
                        current_scheme = urlsplit(current_url).scheme
                        next_scheme = urlsplit(next_url).scheme
                        if current_scheme == "https" and next_scheme != "https":
                            return fail(
                                "redirect_downgrade",
                                "Website attempted to redirect from HTTPS to HTTP.",
                                status=response.status_code,
                            )
                        current_url = next_url
                        break

                    if response.status_code != 200:
                        transient = (
                            response.status_code in retryable_statuses
                            or 500 <= response.status_code <= 599
                        )
                        if not transient or attempt + 1 >= max_attempts:
                            status = response.status_code
                            category = (
                                "rate_limited" if status == 429
                                else "http_server_error" if status >= 500
                                else "http_timeout" if status in (408, 425)
                                else "access_denied" if status in (401, 403)
                                else "website_not_found" if status in (404, 410)
                                else "http_error"
                            )
                            detail = (
                                "The website denied this request. RINGO will not retry or attempt to bypass the site's access controls."
                                if status in (401, 403)
                                else "The requested website page was not found. Check whether the prospect's website URL is outdated."
                                if status in (404, 410)
                                else f"Website returned HTTP {status}."
                            )
                            return fail(
                                category,
                                detail
                                + (" Retries were exhausted." if transient else ""),
                                status=status,
                                retries_exhausted=transient,
                            )

                        retry_after = response.headers.get("retry-after", "")
                        try:
                            delay = min(max(float(retry_after), 0.0), 2.0)
                        except (TypeError, ValueError):
                            delay = (0.25, 0.75)[min(attempt, 1)]
                        time.sleep(delay)
                        continue

                    content_type = response.headers.get("content-type", "").lower()
                    if not any(
                        value in content_type
                        for value in ("text/html", "application/xhtml+xml")
                    ):
                        return fail(
                            "unsupported_content_type",
                            "Website response was not HTML or XHTML.",
                            status=response.status_code,
                            content_type=content_type.split(";", 1)[0][:100],
                        )

                    chunks = []
                    total = 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > MAX_PAGE_BYTES:
                            return fail(
                                "response_too_large",
                                f"Website HTML exceeded the {MAX_PAGE_BYTES}-byte limit.",
                                status=response.status_code,
                                content_type=content_type.split(";", 1)[0][:100],
                            )
                        chunks.append(chunk)

                    html = b"".join(chunks).decode(
                        response.encoding or "utf-8",
                        errors="replace",
                    )
                    return html, str(response.url)

            except httpx.TimeoutException:
                if attempt + 1 >= max_attempts:
                    return fail(
                        "timeout",
                        "Website request timed out after retries.",
                        retries_exhausted=True,
                    )
                time.sleep((0.25, 0.75)[min(attempt, 1)])
            except httpx.ConnectError:
                if attempt + 1 >= max_attempts:
                    return fail(
                        "connection_error",
                        "Could not establish a connection to the website.",
                        retries_exhausted=True,
                    )
                time.sleep((0.25, 0.75)[min(attempt, 1)])
            except (httpx.NetworkError, OSError):
                if attempt + 1 >= max_attempts:
                    return fail(
                        "network_error",
                        "A network error prevented the website request.",
                        retries_exhausted=True,
                    )
                time.sleep((0.25, 0.75)[min(attempt, 1)])
            except (httpx.HTTPError, UnicodeError, ValueError):
                return fail("request_error", "The website request could not be completed.")
        else:
            return fail(
                "retry_exhausted",
                "Website request retries were exhausted.",
                retries_exhausted=True,
            )

        # A redirect changed current_url; validate and fetch the new target.
        continue

    return fail("redirect_limit", "Website exceeded the redirect safety limit.")


def _fetch_html(client, url):
    """Backward-compatible HTML fetch helper."""
    result = _fetch_html_with_final_url(client, url)
    return result[0] if result else None


def _candidate_contact_urls(base_url, discovered_urls):
    """Combine discovered company pages with same-host fallback routes."""

    candidates = []
    seen = set()

    def add_candidate(url):
        try:
            url = str(url).split("#", 1)[0]
            parsed = urlsplit(url)

            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or not _same_host(base_url, url)
            ):
                return

            normalized_path = parsed.path.rstrip("/") or "/"
            key = (
                parsed.hostname.casefold(),
                normalized_path.casefold(),
            )

            base_parsed = urlsplit(base_url)
            base_path = base_parsed.path.rstrip("/") or "/"

            if (
                parsed.hostname.casefold() == (
                    base_parsed.hostname or ""
                ).casefold()
                and normalized_path.casefold() == base_path.casefold()
            ):
                return

            if key not in seen:
                seen.add(key)
                candidates.append(url)

        except (TypeError, ValueError):
            return

    # Preserve the existing parser's priority order for discovered links.
    for url in discovered_urls or []:
        add_candidate(url)

    # Fall back to commonly used public company page paths.
    for path in COMMON_COMPANY_PATHS:
        add_candidate(urljoin(base_url, path))

    return candidates




_SITEMAP_LOC_PATTERN = re.compile(
    r"<loc\b[^>]*>\s*(.*?)\s*</loc>",
    re.IGNORECASE | re.DOTALL,
)


def _fetch_public_text_with_final_url(client, url, base_url):
    """Safely fetch bounded robots.txt and sitemap documents."""

    current_url = str(url)
    visited = set()
    redirect_statuses = {301, 302, 303, 307, 308}

    for redirect_count in range(6):
        if not _is_public_url(current_url):
            return None

        if not _same_host(base_url, current_url):
            return None

        try:
            request_key = str(httpx.URL(current_url))

            if request_key in visited:
                return None

            visited.add(request_key)

            with client.stream("GET", current_url) as response:
                if response.status_code in redirect_statuses:
                    location = response.headers.get("location")

                    if not location or redirect_count >= 5:
                        return None

                    next_url = urljoin(str(response.url), location)

                    if not _same_host(base_url, next_url):
                        return None

                    if (
                        urlsplit(current_url).scheme == "https"
                        and urlsplit(next_url).scheme != "https"
                    ):
                        return None

                    current_url = next_url
                    continue

                if response.status_code != 200:
                    return None

                content_type = response.headers.get(
                    "content-type", ""
                ).split(";", 1)[0].strip().lower()

                allowed = {
                    "text/plain",
                    "application/xml",
                    "text/xml",
                    "application/octet-stream",
                }

                if content_type not in allowed and not content_type.endswith("+xml"):
                    return None

                chunks = []
                total = 0

                for chunk in response.iter_bytes():
                    total += len(chunk)

                    if total > MAX_SITEMAP_BYTES:
                        return None

                    chunks.append(chunk)

                document = b"".join(chunks).decode(
                    "utf-8-sig",
                    errors="replace",
                )

                return document, str(response.url)

        except (
            httpx.HTTPError,
            OSError,
            UnicodeError,
            ValueError,
        ):
            return None

    return None


def _extract_sitemap_locations(document):
    """Extract sitemap loc values without processing external entities."""

    locations = []

    for match in _SITEMAP_LOC_PATTERN.finditer(document):
        value = match.group(1).strip()

        if value.startswith("<![CDATA[") and value.endswith("]]>"):
            value = value[9:-3].strip()

        value = unescape(value).strip()

        if value:
            locations.append(value)

    return locations


def _discover_sitemap_urls(client, base_url):
    """Find same-host leadership/contact pages using bounded sitemaps."""

    robots_result = _fetch_public_text_with_final_url(
        client,
        urljoin(base_url, "/robots.txt"),
        base_url,
    )

    sitemap_queue = []
    queued = set()

    def queue_sitemap(value):
        candidate = urljoin(base_url, value)

        try:
            parsed = urlsplit(candidate)

            if (
                parsed.scheme not in ("http", "https")
                or not parsed.hostname
                or not _same_host(base_url, candidate)
            ):
                return

            key = str(httpx.URL(candidate))

            if key not in queued and len(sitemap_queue) < 20:
                queued.add(key)
                sitemap_queue.append(candidate)

        except (TypeError, ValueError):
            return

    if robots_result:
        robots_text, _ = robots_result

        for line in robots_text.splitlines():
            match = re.match(
                r"^\s*Sitemap\s*:\s*(\S+)",
                line,
                re.IGNORECASE,
            )

            if match:
                queue_sitemap(match.group(1))

    if not sitemap_queue:
        queue_sitemap("/sitemap.xml")

    pages = []
    page_seen = set()
    documents_fetched = 0

    while (
        sitemap_queue
        and documents_fetched < MAX_SITEMAP_DOCUMENTS
        and len(pages) < MAX_SITEMAP_URLS
    ):
        sitemap_url = sitemap_queue.pop(0)
        documents_fetched += 1

        result = _fetch_public_text_with_final_url(
            client,
            sitemap_url,
            base_url,
        )

        if not result:
            continue

        document, final_url = result

        if not _same_host(base_url, final_url):
            continue

        locations = _extract_sitemap_locations(document)

        if re.search(r"<sitemapindex\b", document, re.IGNORECASE):
            for location in locations:
                queue_sitemap(location)
            continue

        for location in locations:
            if len(pages) >= MAX_SITEMAP_URLS:
                break

            try:
                page_url = urljoin(final_url, location)
                parsed = urlsplit(page_url)

                if (
                    parsed.scheme not in ("http", "https")
                    or not parsed.hostname
                    or not _same_host(base_url, page_url)
                ):
                    continue

                if not (
                    CONTACT_PATH_PATTERN.search(parsed.path)
                    or LEADERSHIP_PATH_PATTERN.search(parsed.path)
                ):
                    continue

                key = (
                    parsed.hostname.casefold(),
                    parsed.path.rstrip("/").casefold(),
                )

                if key in page_seen:
                    continue

                page_seen.add(key)
                pages.append(page_url)

            except (TypeError, ValueError):
                continue

    pages.sort(
        key=lambda url: (
            0 if LEADERSHIP_PATH_PATTERN.search(
                urlsplit(url).path
            ) else 1,
            url.casefold(),
        )
    )

    return pages[:MAX_SITEMAP_URLS]


def _enrich_one(candidate):
    website = _normalize_website(candidate.get("website"))

    if not website:
        return None

    headers = {
        "User-Agent": settings.website_enrichment_user_agent,
        "Accept": "text/html,application/xhtml+xml",
    }

    timeout = httpx.Timeout(
        settings.website_enrichment_timeout_seconds
    )

    with httpx.Client(
        timeout=timeout,
        headers=headers,
        follow_redirects=False,
    ) as client:

        homepage_diagnostics = {}
        homepage_result = _fetch_html_with_final_url(
            client,
            website,
            diagnostics=homepage_diagnostics,
        )

        if not homepage_result:
            return {"_website_failure": homepage_diagnostics or {
                "category": "unclassified_failure",
                "message": "Homepage fetch failed without additional diagnostics.",
                "attempts": 0,
                "http_status": None,
                "content_type": None,
            }}

        homepage, final_website = homepage_result
        data = _parse_page(
            final_website,
            homepage,
            default_region=candidate.get("country"),
            company_name=candidate.get("company_name"),
        )

        discovered_urls = data.pop("contact_urls", [])

        sitemap_urls = _discover_sitemap_urls(
            client,
            final_website,
        )

        page_urls = _candidate_contact_urls(
            final_website,
            discovered_urls + sitemap_urls,
        )
        data.pop("contact_url", None)

        visited = {final_website}

        for page_url in page_urls:
            if len(visited) >= MAX_PAGES_PER_WEBSITE:
                break

            if page_url in visited or not _same_host(
                final_website, page_url
            ):
                continue

            visited.add(page_url)

            page_result = _fetch_html_with_final_url(
                client, page_url
            )

            if not page_result:
                continue

            page_html, final_page_url = page_result

            if not _same_host(final_website, final_page_url):
                continue

            page_data = _parse_page(
                final_page_url,
                page_html,
                default_region=candidate.get("country"),
                company_name=candidate.get("company_name"),
            )

            data["emails"] = sorted(
                set(data["emails"] + page_data["emails"])
            )[:MAX_EMAILS]

            data["phones"] = dedupe_phones(
                data["phones"] + page_data["phones"]
            )[:MAX_PHONES]

            data["decision_makers"] = _merge_decision_makers(
                data["decision_makers"],
                page_data["decision_makers"],
            )

            if not data.get("description") and page_data.get("description"):
                data["description"] = page_data["description"]

            for field in (
                "employee_count", "employee_range", "annual_revenue",
                "founded_year", "company_type", "headquarters",
                "firmographic_source", "firmographic_confidence",
            ):
                if data.get(field) is None and page_data.get(field) is not None:
                    data[field] = page_data[field]
                    evidence = (page_data.get("firmographic_evidence") or {}).get(field)
                    if evidence:
                        data.setdefault("firmographic_evidence", {})[field] = evidence

        return data




def _website_cache_identity(candidate):
    """Build normalized domain and company identity."""
    website = _normalize_website(candidate.get("website"))

    if not website:
        return None

    try:
        domain = (urlsplit(website).hostname or "").casefold().strip(".")
    except ValueError:
        return None

    if domain.startswith("www."):
        domain = domain[4:]

    name = unicodedata.normalize(
        "NFKD", str(candidate.get("company_name") or "")
    )
    name = name.encode("ascii", "ignore").decode("ascii")
    tokens = re.findall(r"[a-z0-9]+", name.casefold())

    suffixes = {
        "inc", "incorporated", "llc", "ltd", "limited",
        "corp", "corporation", "company", "co", "plc",
        "gmbh", "pty", "sarl",
    }

    while tokens and tokens[-1] in suffixes:
        tokens.pop()

    company_key = " ".join(tokens)

    if not domain or not company_key:
        return None

    return domain, company_key


def _cache_payload(result, default_region: str | None = None):
    return {
        "emails": filter_business_emails(result.get("emails") or []),
        "phones": dedupe_phones(
            result.get("phones") or [],
            default_region=default_region,
        ),
        "decision_makers": [
            dict(person)
            for person in (result.get("decision_makers") or [])
            if isinstance(person, dict) and person.get("name")
        ][:MAX_DECISION_MAKERS],
        "description": result.get("description") or None,
        "employee_count": result.get("employee_count"),
        "employee_range": result.get("employee_range"),
        "annual_revenue": result.get("annual_revenue"),
        "founded_year": result.get("founded_year"),
        "company_type": result.get("company_type"),
        "headquarters": result.get("headquarters"),
        "firmographic_source": result.get("firmographic_source"),
        "firmographic_confidence": result.get("firmographic_confidence"),
        "firmographic_evidence": result.get("firmographic_evidence") or {},
    }


def _apply_website_result(candidate, result):
    existing_emails = candidate.get("emails") or []
    candidate["emails"] = filter_business_emails(
        existing_emails + (result.get("emails") or [])
    )

    candidate["phones"] = dedupe_phones(
        (candidate.get("phones") or []) + (result.get("phones") or []),
        default_region=candidate.get("country"),
    )

    people = []
    seen = set()

    for person in (
        (candidate.get("decision_makers") or [])
        + (result.get("decision_makers") or [])
    ):
        if not isinstance(person, dict):
            continue

        name = str(person.get("name") or "").strip()
        title = str(person.get("title") or "").strip()
        linkedin = str(person.get("linkedin_url") or "").strip().casefold()

        key = linkedin.rstrip("/") if linkedin else (
            f"{name.casefold()}|{title.casefold()}"
        )

        if name and key not in seen:
            seen.add(key)
            people.append(dict(person))

    candidate["decision_makers"] = people[:MAX_DECISION_MAKERS]

    if not candidate.get("description") and result.get("description"):
        candidate["description"] = result["description"]

    for field in (
        "employee_count", "employee_range", "annual_revenue",
        "founded_year", "company_type", "headquarters",
        "firmographic_source", "firmographic_confidence",
    ):
        if candidate.get(field) is None and result.get(field) is not None:
            candidate[field] = result[field]

    evidence = result.get("firmographic_evidence") or {}
    if isinstance(evidence, dict) and evidence:
        merged_evidence = dict(candidate.get("website_firmographic_evidence") or {})
        merged_evidence.update({
            field: item for field, item in evidence.items()
            if isinstance(item, dict) and item.get("value") is not None
        })
        candidate["website_firmographic_evidence"] = merged_evidence
        evidence_urls = [
            str(item.get("source_url"))
            for item in merged_evidence.values()
            if isinstance(item, dict) and item.get("source_url")
        ]
        candidate["source_urls"] = list(dict.fromkeys(
            (candidate.get("source_urls") or []) + evidence_urls
        ))

    has_data = bool(
        result.get("emails")
        or result.get("phones")
        or result.get("decision_makers")
        or result.get("description")
        or any(result.get(field) is not None for field in (
            "employee_count", "employee_range", "annual_revenue",
            "founded_year", "company_type", "headquarters",
        ))
    )

    if has_data:
        candidate["source_names"] = list(dict.fromkeys(
            (candidate.get("source_names") or []) + ["Company Website"]
        ))

        website = _normalize_website(candidate.get("website"))
        if website:
            candidate["source_urls"] = list(dict.fromkeys(
                (candidate.get("source_urls") or []) + [website]
            ))

    return has_data


def _website_check_record(candidate: dict) -> dict:
    """Summarize a successfully fetched page without implying missing facts exist."""
    employee_data_found = (
        candidate.get("employee_count") is not None
        or bool(candidate.get("employee_range"))
    )
    revenue_data_found = candidate.get("annual_revenue") is not None
    return {
        "company_name": str(candidate.get("company_name") or "Unknown company")[:160],
        "website": _safe_diagnostic_website_url(
            _normalize_website(candidate.get("website")) or ""
        ),
        "employee_data_found": employee_data_found,
        "revenue_data_found": revenue_data_found,
        "firmographic_data_detected": employee_data_found or revenue_data_found,
    }


def enrich_candidates(
    candidates: list[dict],
    *,
    db: Session | None = None,
    force_refresh: bool = False,
) -> dict:
    """Enrich public company websites with optional persistent caching."""

    report = {
        "attempted": 0,
        "enriched": 0,
        "errors": 0,
        "skipped": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "cache_saved": 0,
        "network_attempted": 0,
        "failures": [],
        "website_checks": [],
    }

    if not settings.website_enrichment_enabled:
        report["skipped"] = len(candidates)
        return report

    eligible = [item for item in candidates if item.get("website")]

    try:
        maximum = max(0, int(settings.website_enrichment_max_leads))
    except (TypeError, ValueError):
        maximum = 50

    selected = eligible[:maximum]
    report["attempted"] = len(selected)
    report["skipped"] = len(candidates) - len(selected)

    if not selected:
        return report

    try:
        ttl_days = int(
            getattr(settings, "website_enrichment_cache_ttl_days", 30)
        )
    except (TypeError, ValueError):
        ttl_days = 30

    cache_enabled = db is not None and ttl_days > 0

    groups = {}

    for index, candidate in enumerate(selected):
        identity = _website_cache_identity(candidate)
        group_key = identity or ("__uncacheable__", str(index))
        groups.setdefault(group_key, []).append(candidate)

    now = datetime.now(timezone.utc)
    pending = []

    for group_key, group_candidates in groups.items():
        identity = (
            group_key if group_key[0] != "__uncacheable__" else None
        )

        cached = None

        if cache_enabled and identity:
            cached = db.scalar(
                select(WebsiteEnrichmentCache).where(
                    WebsiteEnrichmentCache.domain == identity[0],
                    WebsiteEnrichmentCache.company_key == identity[1],
                )
            )

        if cached is not None:
            expiry = cached.expires_at
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)

            if expiry > now and not force_refresh:
                report["cache_hits"] += 1
                result = {
                    "emails": cached.emails or [],
                    "phones": cached.phones or [],
                    "decision_makers": cached.decision_makers or [],
                    "description": cached.description,
                    "employee_count": cached.employee_count,
                    "employee_range": cached.employee_range,
                    "annual_revenue": cached.annual_revenue,
                    "founded_year": cached.founded_year,
                    "company_type": cached.company_type,
                    "headquarters": cached.headquarters,
                    "firmographic_source": cached.firmographic_source,
                    "firmographic_confidence": cached.firmographic_confidence,
                }

                for candidate in group_candidates:
                    if _apply_website_result(candidate, result):
                        report["enriched"] += 1
                    report["website_checks"].append(
                        _website_check_record(candidate)
                    )

                continue

        if cache_enabled and identity:
            report["cache_misses"] += 1

        pending.append((identity, group_candidates, cached))

    if not pending:
        return report

    report["network_attempted"] = len(pending)

    # HTTP runs in workers; all SQLAlchemy operations remain on this thread.
    with ThreadPoolExecutor(max_workers=min(4, len(pending))) as executor:
        futures = {
            executor.submit(_enrich_one, group[1][0]): group
            for group in pending
        }

        for future in as_completed(futures):
            identity, group_candidates, cached = futures[future]
            representative = group_candidates[0]
            website_url = _safe_diagnostic_website_url(
                _normalize_website(representative.get("website")) or ""
            )

            try:
                result = future.result()
            except Exception as exc:
                report["errors"] += 1
                report["failures"].append({
                    "company_name": str(representative.get("company_name") or "Unknown company")[:160],
                    "website": website_url,
                    "category": "internal_error",
                    "message": "An unexpected error interrupted website enrichment.",
                    "error_type": type(exc).__name__,
                    "attempts": 0,
                    "http_status": None,
                    "content_type": None,
                    "retries_exhausted": False,
                })
                continue

            # A failed homepage fetch must not be cached.
            if result is None or not isinstance(result, dict):
                report["errors"] += 1
                report["failures"].append({
                    "company_name": str(representative.get("company_name") or "Unknown company")[:160],
                    "website": website_url,
                    "category": "unclassified_failure",
                    "message": "Homepage fetch failed without additional diagnostics.",
                    "attempts": 0,
                    "http_status": None,
                    "content_type": None,
                    "retries_exhausted": False,
                })
                continue

            failure = result.get("_website_failure")
            if isinstance(failure, dict):
                report["errors"] += 1
                report["failures"].append({
                    "company_name": str(representative.get("company_name") or "Unknown company")[:160],
                    "website": website_url,
                    "category": str(failure.get("category") or "unclassified_failure")[:60],
                    "message": str(failure.get("message") or "Website request failed.")[:240],
                    "attempts": int(failure.get("attempts") or 0),
                    "http_status": failure.get("http_status"),
                    "content_type": str(failure.get("content_type") or "")[:100] or None,
                    "retries_exhausted": bool(failure.get("retries_exhausted")),
                })
                continue

            payload = _cache_payload(
                result,
                default_region=group_candidates[0].get("country"),
            )

            for candidate in group_candidates:
                if _apply_website_result(candidate, payload):
                    report["enriched"] += 1
                report["website_checks"].append(
                    _website_check_record(candidate)
                )

            # Empty results are cached only when the website fetched
            # successfully and returned a valid parsed result.
            if cache_enabled and identity:
                fetched_at = datetime.now(timezone.utc)
                expires_at = fetched_at + timedelta(days=ttl_days)

                if cached is None:
                    cached = WebsiteEnrichmentCache(
                        domain=identity[0],
                        company_key=identity[1],
                        emails=payload["emails"],
                        phones=payload["phones"],
                        decision_makers=payload["decision_makers"],
                        description=payload["description"],
                        employee_count=payload["employee_count"],
                        employee_range=payload["employee_range"],
                        annual_revenue=payload["annual_revenue"],
                        founded_year=payload["founded_year"],
                        company_type=payload["company_type"],
                        headquarters=payload["headquarters"],
                        firmographic_source=payload["firmographic_source"],
                        firmographic_confidence=payload["firmographic_confidence"],
                        fetched_at=fetched_at,
                        expires_at=expires_at,
                    )
                    db.add(cached)
                else:
                    cached.emails = payload["emails"]
                    cached.phones = payload["phones"]
                    cached.decision_makers = payload["decision_makers"]
                    cached.description = payload["description"]
                    cached.employee_count = payload["employee_count"]
                    cached.employee_range = payload["employee_range"]
                    cached.annual_revenue = payload["annual_revenue"]
                    cached.founded_year = payload["founded_year"]
                    cached.company_type = payload["company_type"]
                    cached.headquarters = payload["headquarters"]
                    cached.firmographic_source = payload["firmographic_source"]
                    cached.firmographic_confidence = payload["firmographic_confidence"]
                    cached.fetched_at = fetched_at
                    cached.expires_at = expires_at

                report["cache_saved"] += 1

    if cache_enabled and report["cache_saved"]:
        db.flush()

    return report
