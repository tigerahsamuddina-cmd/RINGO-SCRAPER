from __future__ import annotations

import ipaddress
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from app.core.config import settings
from app.services.normalization import dedupe_phones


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


def is_valid_business_email(value: str) -> bool:
    email = (value or "").strip().lower()

    if not EMAIL_PATTERN.fullmatch(email):
        return False

    local, domain = email.rsplit("@", 1)

    if BLOCKED_EMAIL_LOCAL.search(local):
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

DECISION_TITLE_PATTERN = re.compile(
    r"\b(CEO|Chief Executive Officer|Founder|Co-Founder|"
    r"Owner|President|Managing Director|Principal|Partner)\b",
    re.IGNORECASE,
)

MAX_PAGE_BYTES = 1_000_000
MAX_EMAILS = 10
MAX_PHONES = 5
MAX_DECISION_MAKERS = 10
MAX_PAGES_PER_WEBSITE = 2

CONTACT_PATH_PATTERN = re.compile(
    r"(contact|about|team|leadership|our-team|staff)",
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
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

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

    def handle_data(self, data):
        if self._in_jsonld:
            self._jsonld_buffer.append(data)
            return

        if self._in_title:
            self.title += data

        self.visible_text.append(data)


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
                node.get("jobTitle") or node.get("roleName") or inherited_role or ""
            ).strip()

            if name and title and DECISION_TITLE_PATTERN.search(title):
                key = (name.casefold(), title.casefold())

                people[key] = {
                    "name": name,
                    "title": title,
                    "source": "public_company_website",
                    "source_url": page_url,
                }

        for key, value in node.items():
            role = inherited_role

            if key.lower() == "founder":
                role = "Founder"

            walk(value, role)

    for document in json_documents:
        try:
            walk(json.loads(document))
        except (ValueError, TypeError):
            continue

    return list(people.values())[:MAX_DECISION_MAKERS]


def _parse_page(page_url: str, html: str) -> dict:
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

    phones = dedupe_phones(parser.telephones)

    contact_url = None

    for link in parser.links:
        candidate = urljoin(page_url, link)
        path = urlsplit(candidate).path

        if (
            CONTACT_PATH_PATTERN.search(path)
            and _same_host(page_url, candidate)
            and urlsplit(candidate).scheme in ("http", "https")
        ):
            contact_url = candidate
            break

    return {
        "emails": emails[:MAX_EMAILS],
        "phones": phones[:MAX_PHONES],
        "decision_makers": _extract_decision_makers(
            parser.jsonld,
            page_url,
        ),
        "description": parser.description.strip() or None,
        "contact_url": contact_url,
    }


def _fetch_html_with_final_url(client, url):
    """Fetch HTML while safely validating every redirect destination."""
    current_url = str(url)
    visited = set()
    redirect_statuses = {301, 302, 303, 307, 308}
    max_redirects = 5

    for redirect_count in range(max_redirects + 1):
        if not _is_public_url(current_url):
            return None

        try:
            request_key = str(httpx.URL(current_url))

            if request_key in visited:
                return None

            visited.add(request_key)

            with client.stream("GET", current_url) as response:
                if response.status_code in redirect_statuses:
                    location = response.headers.get("location")

                    if not location or redirect_count >= max_redirects:
                        return None

                    next_url = urljoin(str(response.url), location)

                    current_scheme = urlsplit(current_url).scheme
                    next_scheme = urlsplit(next_url).scheme

                    # Do not allow HTTPS requests to downgrade to HTTP.
                    if current_scheme == "https" and next_scheme != "https":
                        return None

                    current_url = next_url
                    continue

                if response.status_code != 200:
                    return None

                content_type = response.headers.get(
                    "content-type", ""
                ).lower()

                if not any(
                    value in content_type
                    for value in ("text/html", "application/xhtml+xml")
                ):
                    return None

                chunks = []
                total = 0

                for chunk in response.iter_bytes():
                    total += len(chunk)

                    if total > MAX_PAGE_BYTES:
                        return None

                    chunks.append(chunk)

                html = b"".join(chunks).decode(
                    response.encoding or "utf-8",
                    errors="replace",
                )

                return html, str(response.url)

        except (httpx.HTTPError, OSError, UnicodeError, ValueError):
            return None

    return None


def _fetch_html(client, url):
    """Backward-compatible HTML fetch helper."""
    result = _fetch_html_with_final_url(client, url)
    return result[0] if result else None


def _enrich_one(candidate):
    website = _normalize_website(candidate.get("website"))

    if not website:
        return None

    headers = {
        "User-Agent": settings.osm_user_agent,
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

        homepage_result = _fetch_html_with_final_url(client, website)

        if not homepage_result:
            return None

        homepage, final_website = homepage_result
        data = _parse_page(final_website, homepage)

        # Fetch at most one same-domain contact/about/team page.
        contact_url = data.pop("contact_url")

        if (
            contact_url
            and contact_url != final_website
            and _same_host(final_website, contact_url)
        ):
            contact_result = _fetch_html_with_final_url(
                client,
                contact_url,
            )

            if contact_result:
                contact_html, final_contact_url = contact_result
                contact_data = _parse_page(
                    final_contact_url,
                    contact_html,
                )

                data["emails"] = list(
                    sorted(set(data["emails"] + contact_data["emails"]))
                )[:MAX_EMAILS]

                data["phones"] = dedupe_phones(
                    data["phones"] + contact_data["phones"]
                )[:MAX_PHONES]

                data["decision_makers"] = (
                    data["decision_makers"]
                    + contact_data["decision_makers"]
                )[:MAX_DECISION_MAKERS]

        return data


def enrich_candidates(candidates: list[dict]) -> dict:
    """Enrich a bounded number of leads from publicly available company pages."""

    report = {
        "attempted": 0,
        "enriched": 0,
        "errors": 0,
        "skipped": 0,
    }

    if not settings.website_enrichment_enabled:
        report["skipped"] = len(candidates)
        return report

    eligible = [
        item for item in candidates
        if item.get("website")
    ]

    maximum = max(0, settings.website_enrichment_max_leads)
    selected = eligible[:maximum]

    report["attempted"] = len(selected)
    report["skipped"] = len(candidates) - len(selected)

    if not selected:
        return report

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(_enrich_one, candidate): candidate
            for candidate in selected
        }

        for future in as_completed(futures):
            candidate = futures[future]

            try:
                result = future.result()

                if not result:
                    report["errors"] += 1
                    continue

                for field in ("emails", "phones", "decision_makers"):
                    existing = candidate.get(field) or []
                    incoming = result.get(field) or []

                    if field == "phones":
                        candidate[field] = dedupe_phones(
                            existing + incoming
                        )

                    elif field == "emails":
                        candidate[field] = list(
                            dict.fromkeys(existing + incoming)
                        )

                    else:
                        people = existing + incoming
                        seen = set()
                        unique = []

                        for person in people:
                            key = (
                                person.get("name", "").casefold(),
                                person.get("title", "").casefold(),
                            )

                            if key not in seen:
                                seen.add(key)
                                unique.append(person)

                        candidate[field] = unique[:MAX_DECISION_MAKERS]

                if not candidate.get("description") and result.get("description"):
                    candidate["description"] = result["description"]

                if (
                    result.get("emails")
                    or result.get("phones")
                    or result.get("decision_makers")
                    or result.get("description")
                ):
                    candidate["source_names"] = list(
                        dict.fromkeys(
                            candidate.get("source_names", [])
                            + ["Company Website"]
                        )
                    )

                    candidate["source_urls"] = list(
                        dict.fromkeys(
                            candidate.get("source_urls", [])
                            + [_normalize_website(candidate["website"])]
                        )
                    )

                    report["enriched"] += 1

            except Exception:
                report["errors"] += 1

    return report
