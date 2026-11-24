"""Independent, no-key website verification signals for web-development leads.

The public Domainee endpoint adds an independent edge check. Google PageSpeed
Insights adds objective mobile Lighthouse quality signals. Neither provider
alone is treated as proof that a company's website is broken.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx


DOMAINEE_STATUS_ENDPOINT = (
    "https://api.domainee.dev/v1/tools/website-status-checker"
)
PAGESPEED_ENDPOINT = (
    "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
)
PAGESPEED_CATEGORIES = (
    "performance",
    "accessibility",
    "best-practices",
    "seo",
)


def extract_pagespeed_scores(payload: dict) -> dict[str, int | None]:
    """Return normalized 0-100 Lighthouse category scores."""
    lighthouse = payload.get("lighthouseResult") or {}
    categories = lighthouse.get("categories") or {}
    scores: dict[str, int | None] = {}
    for name in PAGESPEED_CATEGORIES:
        raw = (categories.get(name) or {}).get("score")
        try:
            scores[name] = max(0, min(100, round(float(raw) * 100))) if raw is not None else None
        except (TypeError, ValueError):
            scores[name] = None
    return scores


def quality_status_from_scores(scores: dict[str, int | None]) -> str:
    """Use conservative Lighthouse thresholds and require a complete scan for a green result."""
    available = [score for score in scores.values() if isinstance(score, int)]
    if not available:
        return "not_analyzed"
    # One low category is already an objective improvement signal, even in a partial scan.
    if any(score < 60 for score in available):
        return "needs_improvement"
    # Missing category scores must not be presented as a clean/green audit.
    if len(available) < len(PAGESPEED_CATEGORIES):
        return "not_analyzed"
    return "no_major_issue_detected"


def _http_failure_details(response: httpx.Response) -> dict:
    """Return concise, safe provider diagnostics without storing raw response bodies."""
    details = {"http_status": response.status_code}
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        details["retry_after"] = retry_after[:40]
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        message = error.get("status") or error.get("code") or error.get("message")
        if message:
            details["error"] = str(message)[:160]
    elif isinstance(error, str):
        details["error"] = error[:160]
    return details


def _domainee_check(url: str, timeout_seconds: float) -> dict:
    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": "RINGO-SCRAPER/1.0 (+website quality verification)"},
        ) as client:
            response = client.get(DOMAINEE_STATUS_ENDPOINT, params={"url": url})
            response.raise_for_status()
            payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not payload.get("ok"):
            error = (payload.get("error") or {}) if isinstance(payload, dict) else {}
            return {
                "provider": "Domainee",
                "status": "unavailable",
                "error": str(error.get("code") or "provider_response_invalid")[:100],
                "message": str(error.get("message") or "")[:160],
            }
        return {
            "provider": "Domainee",
            "status": "success",
            "up": data.get("up") if isinstance(data.get("up"), bool) else None,
            "http_status": data.get("status"),
            "response_time_ms": data.get("responseTimeMs"),
            "final_url": data.get("finalUrl"),
            "status_text": str(data.get("statusText") or "")[:120],
        }
    except httpx.HTTPStatusError as exc:
        return {
            "provider": "Domainee",
            "status": "unavailable",
            **_http_failure_details(exc.response),
        }
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        return {
            "provider": "Domainee",
            "status": "unavailable",
            "error": type(exc).__name__,
        }


def _pagespeed_check(
    url: str,
    timeout_seconds: float,
    api_key: str = "",
) -> dict:
    params: list[tuple[str, str]] = [
        ("url", url),
        ("strategy", "mobile"),
        *[("category", category) for category in PAGESPEED_CATEGORIES],
    ]
    if api_key:
        params.append(("key", api_key))
    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": "RINGO-SCRAPER/1.0"},
        ) as client:
            response = client.get(PAGESPEED_ENDPOINT, params=params)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("lighthouseResult"), dict):
            return {
                "provider": "Google PageSpeed Insights",
                "status": "unavailable",
                "error": "analysis_result_missing",
            }
        scores = extract_pagespeed_scores(payload)
        lighthouse = payload.get("lighthouseResult") or {}
        audits = lighthouse.get("audits") or {}
        metrics = {}
        for key in ("first-contentful-paint", "largest-contentful-paint", "speed-index", "total-blocking-time", "cumulative-layout-shift"):
            audit = audits.get(key) or {}
            if audit.get("displayValue"):
                metrics[key] = str(audit["displayValue"])[:80]
        opportunities = []
        for audit_id, audit in audits.items():
            details = audit.get("details") or {}
            if details.get("type") == "opportunity" and audit.get("score") is not None and audit.get("score") < 0.9:
                opportunities.append({
                    "id": str(audit_id)[:80],
                    "title": str(audit.get("title") or audit_id)[:120],
                    "display_value": str(audit.get("displayValue") or "")[:100],
                })
            if len(opportunities) >= 5:
                break
        return {
            "provider": "Google PageSpeed Insights",
            "status": "success",
            "strategy": "mobile",
            "scores": scores,
            "quality_status": quality_status_from_scores(scores),
            "metrics": metrics,
            "opportunities": opportunities,
            "final_url": str(lighthouse.get("finalUrl") or "")[:500],
            "fetch_time": str(lighthouse.get("fetchTime") or "")[:40],
        }
    except httpx.HTTPStatusError as exc:
        return {
            "provider": "Google PageSpeed Insights",
            "status": "unavailable",
            **_http_failure_details(exc.response),
        }
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        return {
            "provider": "Google PageSpeed Insights",
            "status": "unavailable",
            "error": type(exc).__name__,
        }


def analyze_website_external_signals(
    url: str,
    *,
    timeout_seconds: float = 15.0,
    pagespeed_api_key: str = "",
) -> dict:
    """Run the two available no-key/API-based independent checks concurrently."""
    with ThreadPoolExecutor(max_workers=2) as executor:
        domainee_future = executor.submit(_domainee_check, url, timeout_seconds)
        pagespeed_future = executor.submit(
            _pagespeed_check, url, timeout_seconds, pagespeed_api_key
        )
        domainee = domainee_future.result()
        pagespeed = pagespeed_future.result()

    scores = pagespeed.get("scores") if pagespeed.get("status") == "success" else {}
    quality_status = quality_status_from_scores(scores or {})
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checked_url": url,
        "providers": {
            "domainee": domainee,
            "pagespeed": pagespeed,
        },
        "quality_status": quality_status,
        "quality_threshold_note": (
            "Needs improvement is flagged when at least one mobile Lighthouse category "
            "score is below 60/100. This is a measurable technical signal, not a visual-design judgment."
        ),
    }
