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
    r"\b(Chief Executive Officer|CEO|Founder|Co-Founder|Co Founder|"
    r"Owner|President|Managing Director|Managing Partner|Principal|Partner|"
    r"Chief Technology Officer|CTO|Chief Information Officer|CIO|"
    r"Chief Information Security Officer|CISO|"
    r"Chief Operating Officer|COO|Chief Financial Officer|CFO|"
    r"Chief Marketing Officer|CMO|Chief Revenue Officer|CRO|"
    r"Chief Commercial Officer|CCO|Chief People Officer|"
    r"Chief Product Officer|CPO|Finance Director|General Manager|"
    r"vCIO|IT Director|Director of IT|IT Manager|Manager of IT|"
    r"Head of IT|Head of Technology|Vice President of IT|VP of IT|"
    r"Vice President of Sales|VP of Sales|"
    r"Vice President of Marketing|VP of Marketing|"
    r"Sales Director|Marketing Director)\b",
    re.IGNORECASE,
)





PERSON_NAME_PATTERN = re.compile(
    r"^[A-Z?-??-?][A-Za-z?-??-??-?'?.-]{1,30}"
    r"(?:\s+(?:[A-Z?-??-?][A-Za-z?-??-??-?'?.-]{1,30}"
    r"|de|van|von|del|da|dos)){1,3}$"
)

MAX_PAGE_BYTES = 1_000_000
MAX_EMAILS = 10
MAX_PHONES = 5
MAX_DECISION_MAKERS = 10
MAX_PAGES_PER_WEBSITE = 5
MAX_CANDIDATE_LINKS = 150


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
                people[name.casefold()] = {
                    "name": name,
                    "title": title,
                    "source": "public_company_website_jsonld",
                    "source_url": page_url,
                    "confidence": 0.98,
                    "linkedin_url": _extract_linkedin_url(
                        node.get("sameAs") or []
                    ),
                }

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

    return list(people.values())[:MAX_DECISION_MAKERS]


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

        people[name.casefold()] = {
            "name": name,
            "title": " / ".join(title_parts),
            "source": "public_company_website_html",
            "source_url": page_url,
            "confidence": 0.84,
            "linkedin_url": None,
        }

    return list(people.values())[:MAX_DECISION_MAKERS]




def _merge_decision_makers(*groups):
    merged = {}

    for group in groups:
        for person in group or []:
            name = str(person.get("name", "")).strip()

            if not name:
                continue

            key = name.casefold()
            current = merged.get(key)

            if current is None:
                merged[key] = dict(person)
                continue

            if float(person.get("confidence", 0)) > float(
                current.get("confidence", 0)
            ):
                merged[key].update(person)

            if not merged[key].get("linkedin_url") and person.get(
                "linkedin_url"
            ):
                merged[key]["linkedin_url"] = person["linkedin_url"]

    return sorted(
        merged.values(),
        key=lambda person: float(person.get("confidence", 0)),
        reverse=True,
    )[:MAX_DECISION_MAKERS]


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

    return {
        "emails": emails[:MAX_EMAILS],
        "phones": phones[:MAX_PHONES],
        "decision_makers": _merge_decision_makers(
            jsonld_people, html_people
        ),
        "description": parser.description.strip() or None,
        "contact_url": contact_urls[0] if contact_urls else None,
        "contact_urls": contact_urls,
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

        page_urls = data.pop("contact_urls", [])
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
            page_data = _parse_page(final_page_url, page_html)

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
