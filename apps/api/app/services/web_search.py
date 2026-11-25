"""Free live web search used by Signals and RINGO AI.

Provider chain (all free, no card):
1. Tavily: with TAVILY_API_KEY (1,000 searches/month free) or keyless mode
   (free, rate-limited, no account needed).
2. Google News RSS: news headlines, no key.
3. GDELT DOC API: global news index, no key (max one request per 5 seconds).
"""
from __future__ import annotations

import html
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.parse import quote_plus, urlparse

import httpx

from app.core.config import settings

USER_AGENT = "Mozilla/5.0 (compatible; RINGO-SCRAPER/1.0; +https://ringooutbound.com)"
TAVILY_URL = "https://api.tavily.com/search"
CACHE_SECONDS = 30 * 60
MAX_RESULTS = 10

_cache: dict[tuple, tuple[float, dict]] = {}
_cache_lock = threading.Lock()
_gdelt_lock = threading.Lock()
_gdelt_last = 0.0
_tavily_cooldown_until = 0.0
_tavily_lock = threading.Lock()
_tavily_last = 0.0



def _has_key() -> bool:
    return bool((getattr(settings, "tavily_api_key", "") or "").strip())


def parallel_searches() -> int:
    """How many searches to run at once (keyless mode is stricter)."""

    return 4 if _has_key() else 2

# Tests replace this with a fake: fn(query, news, days, max_results, include_domains) -> dict
_backend: Callable[..., dict] | None = None


class WebSearchError(RuntimeError):
    pass


def set_backend(fn: Callable[..., dict] | None) -> None:
    global _backend
    _backend = fn
    with _cache_lock:
        _cache.clear()


def web_search_status() -> dict:
    key = bool((getattr(settings, "tavily_api_key", "") or "").strip())
    return {
        "enabled": bool(getattr(settings, "web_search_enabled", True)),
        "provider": "Tavily" + (" (free key)" if key else " (keyless free mode)"),
        "fallbacks": ["Google News RSS", "GDELT"],
        "has_key": key,
    }


def _timeout() -> float:
    return float(getattr(settings, "web_search_timeout_seconds", 20.0) or 20.0)


def _domain(url: str | None) -> str:
    host = urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _clean(text: Any, limit: int = 600) -> str:
    value = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def _iso_date(value: Any) -> str | None:
    """Normalise ISO or RFC-822 dates ("Mon, 29 Jul 2026 ...") to YYYY-MM-DD."""

    text = str(value or "").strip()
    if not text:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def _result(title: Any, url: Any, snippet: Any = "", published: Any = None, source: Any = None) -> dict | None:
    url = str(url or "").strip()
    if not url.startswith("http"):
        return None
    return {
        "title": _clean(title, 300) or _domain(url),
        "url": url,
        "snippet": _clean(snippet, 600),
        "published": _iso_date(published),
        "source": _clean(source, 120) or _domain(url),
    }


def _tavily(query: str, news: bool, days: int | None, max_results: int, include_domains: list[str] | None) -> list[dict]:
    global _tavily_cooldown_until
    remaining = _tavily_cooldown_until - time.time()
    if remaining > 20:
        raise WebSearchError("Tavily is cooling down after a rate limit")
    if remaining > 0:
        time.sleep(remaining)  # short cooldown: wait our turn instead of failing
    key = (getattr(settings, "tavily_api_key", "") or "").strip()
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    payload: dict[str, Any] = {
        "query": query[:380],
        "search_depth": "basic",
        "max_results": max_results,
        "topic": "news" if news else "general",
        "include_answer": False,
    }
    if days:
        payload["time_range"] = "day" if days <= 1 else "week" if days <= 7 else "month" if days <= 31 else "year"
    if include_domains:
        payload["include_domains"] = include_domains[:20]
    response = None
    for attempt in range(2):
        global _tavily_last
        with _tavily_lock:  # keyless mode is rate-limited: pace requests a little
            wait = (0.2 if key else 6.0) - (time.time() - _tavily_last)
            if wait > 0:
                time.sleep(wait)
            _tavily_last = time.time()
        response = httpx.post(TAVILY_URL, json=payload, headers=headers, timeout=_timeout())
        if response.status_code != 429 or attempt:
            break
        time.sleep(8.0)
    if response.status_code in (429, 432, 433):
        _tavily_cooldown_until = time.time() + 15
        raise WebSearchError(f"Tavily limit reached ({response.status_code})")
    if response.status_code >= 400:
        raise WebSearchError(f"Tavily error {response.status_code}")
    data = response.json()
    rows = []
    for item in data.get("results") or []:
        row = _result(item.get("title"), item.get("url"), item.get("content"), item.get("published_date"))
        if row:
            rows.append(row)
    return rows


def _google_news(query: str, days: int | None, max_results: int) -> list[dict]:
    q = query + (f" when:{min(days, 365)}d" if days else "")
    url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"
    response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=_timeout(), follow_redirects=True)
    if response.status_code >= 400:
        raise WebSearchError(f"Google News error {response.status_code}")
    root = ET.fromstring(response.content)
    rows = []
    for item in root.iter("item"):
        published = None
        raw_date = item.findtext("pubDate")
        if raw_date:
            try:
                published = parsedate_to_datetime(raw_date).date().isoformat()
            except (TypeError, ValueError):
                published = None
        source = item.find("source")
        title = item.findtext("title") or ""
        source_name = source.text if source is not None else None
        if source_name and title.endswith(f" - {source_name}"):
            title = title[: -len(source_name) - 3]
        row = _result(title, item.findtext("link"), item.findtext("description"), published, source_name)
        if row:
            rows.append(row)
        if len(rows) >= max_results:
            break
    return rows


def _gdelt(query: str, days: int | None, max_results: int) -> list[dict]:
    global _gdelt_last
    with _gdelt_lock:
        wait = 5.2 - (time.time() - _gdelt_last)
        if wait > 0:
            time.sleep(wait)
        _gdelt_last = time.time()
    span = f"{min(days or 30, 90)}d"
    url = (
        "https://api.gdeltproject.org/api/v2/doc/doc?query="
        + quote_plus(f"{query} sourcelang:english")
        + f"&mode=artlist&format=json&maxrecords={max_results}&timespan={span}"
    )
    response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=_timeout())
    if response.status_code >= 400 or not response.text.strip().startswith("{"):
        raise WebSearchError("GDELT unavailable")
    rows = []
    for item in response.json().get("articles") or []:
        seen = str(item.get("seendate") or "")
        published = f"{seen[:4]}-{seen[4:6]}-{seen[6:8]}" if len(seen) >= 8 else None
        row = _result(item.get("title"), item.get("url"), "", published, item.get("domain"))
        if row:
            rows.append(row)
    return rows


def _within_days(row: dict, days: int | None) -> bool:
    if not days or not row.get("published"):
        return True
    try:
        published = datetime.fromisoformat(row["published"]).replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return published >= datetime.now(timezone.utc) - timedelta(days=days + 1)


def search_web(
    query: str,
    *,
    news: bool = False,
    days: int | None = None,
    max_results: int = 8,
    include_domains: list[str] | None = None,
) -> dict:
    """Search the live web. Returns ``{query, provider, results, errors}``."""

    query = re.sub(r"\s+", " ", str(query or "")).strip()
    if not query:
        raise WebSearchError("Search query is empty")
    if not bool(getattr(settings, "web_search_enabled", True)):
        raise WebSearchError("Web search is disabled (WEB_SEARCH_ENABLED=false)")
    max_results = max(1, min(int(max_results or 8), MAX_RESULTS))
    days = int(days) if days else None
    domains = [d.strip().lower() for d in (include_domains or []) if str(d).strip()] or None
    key = (query.lower(), news, days, max_results, tuple(domains or ()))

    with _cache_lock:
        cached = _cache.get(key)
        if cached and time.time() - cached[0] < CACHE_SECONDS:
            return cached[1]

    if _backend is not None:
        output = _backend(query, news, days, max_results, domains)
    else:
        errors: list[str] = []
        rows: list[dict] = []
        provider = ""
        tavily = ("Tavily", lambda: _tavily(query, news, days, max_results, domains))
        gnews = ("Google News", lambda: _google_news(query, days or (30 if news else None), max_results))
        attempts: list[tuple[str, Callable[[], list[dict]]]] = [tavily]
        if not domains:
            # Without a Tavily key, send news searches to Google News first: it is
            # free, fast and not rate-limited, which saves keyless Tavily calls
            # for job boards and forums.
            attempts = [gnews, tavily] if news and not _has_key() else [tavily, gnews]
            if news:
                attempts.append(("GDELT", lambda: _gdelt(query, days, max_results)))
        for name, attempt in attempts:
            try:
                rows = [row for row in attempt() if _within_days(row, days)]
            except (httpx.HTTPError, WebSearchError, ET.ParseError, ValueError) as exc:
                errors.append(f"{name}: {str(exc)[:120]}")
                continue
            provider = name
            if rows:
                break
        if not provider:
            raise WebSearchError("All free web search providers failed: " + "; ".join(errors))
        output = {"query": query, "provider": provider, "results": rows[:max_results], "errors": errors}

    with _cache_lock:
        _cache[key] = (time.time(), output)
    return output


def fetch_text(url: str, max_chars: int = 6000) -> tuple[str, str]:
    """Fetch a public page; returns (visible text, raw html)."""

    if not str(url or "").startswith("http"):
        url = "https://" + str(url or "").strip().lstrip("/")
    response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=12.0, follow_redirects=True)
    if response.status_code >= 400:
        raise WebSearchError(f"{_domain(url)} returned {response.status_code}")
    raw = response.text[:600_000]
    body = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    return _clean(body, max_chars), raw
