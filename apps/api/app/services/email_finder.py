from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

from app.core.config import settings
from app.services.decision_makers import normalize_person_name
from app.services.enrichment import is_valid_business_email
from app.services.providers.hunter import HunterProvider, HunterProviderError, normalize_domain


PROVIDER_LABELS = {
    "hunter": "Hunter.io",
    "prospeo": "Prospeo",
    "findymail": "Findymail",
    "dropcontact": "Dropcontact",
    "snov": "Snov.io",
    "apollo": "Apollo",
}
DEFAULT_PROVIDER_ORDER = ("hunter", "prospeo", "findymail", "dropcontact", "snov", "apollo")
PROSPEO_URL = "https://api.prospeo.io/enrich-person"
FINDYMAIL_URL = "https://app.findymail.com/api/search/name"
APOLLO_URL = "https://api.apollo.io/api/v1/people/match"
SNOV_TOKEN_URL = "https://api.snov.io/v1/oauth/access_token"
SNOV_START_URL = "https://api.snov.io/v2/emails-by-domain-by-name/start"
SNOV_RESULT_URL = "https://api.snov.io/v2/emails-by-domain-by-name/result"
DROPCONTACT_URL = "https://api.dropcontact.com/v1/enrich/all"


class EmailFinderOptOut(RuntimeError):
    """A provider reports that the person opted out; stop all further lookups."""


def configured_provider_slugs() -> list[str]:
    configured = {
        "hunter": bool(settings.hunter_api_key.strip()),
        "prospeo": bool(settings.prospeo_api_key.strip()),
        "findymail": bool(settings.findymail_api_key.strip()),
        "dropcontact": bool(settings.dropcontact_api_key.strip()),
        "snov": bool(settings.snov_client_id.strip() and settings.snov_client_secret.strip()),
        "apollo": bool(settings.apollo_api_key.strip()),
    }
    raw_order = str(settings.email_finder_provider_order or "").strip()
    requested = [part.strip().casefold() for part in raw_order.split(",") if part.strip()]
    if not requested:
        requested = list(DEFAULT_PROVIDER_ORDER)
    order = []
    for slug in requested:
        if slug in PROVIDER_LABELS and slug not in order:
            order.append(slug)
    # The preferred waterfall order must never hide a configured provider from
    # the manual provider selector. Unlisted providers follow the configured
    # preference list in the stable provider-catalog order.
    for slug in PROVIDER_LABELS:
        if slug not in order:
            order.append(slug)
    return [slug for slug in order if configured.get(slug, False)]


def configured_email_provider_names() -> list[str]:
    return [PROVIDER_LABELS[slug] for slug in configured_provider_slugs()]


def _timeout() -> float:
    try:
        return max(3.0, min(float(settings.email_finder_timeout_seconds), 45.0))
    except (TypeError, ValueError):
        return 20.0


def _request(method: str, url: str, **kwargs) -> tuple[int, dict]:
    try:
        with httpx.Client(timeout=_timeout()) as client:
            response = client.request(method, url, **kwargs)
    except httpx.TimeoutException:
        return 0, {"error": "Provider request timed out."}
    except httpx.RequestError:
        return 0, {"error": "Provider network request failed."}
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {"data": payload}
    return response.status_code, payload


def _name_parts(full_name: str) -> tuple[str, str]:
    parts = str(full_name or "").split()
    if len(parts) < 2:
        return (parts[0] if parts else "", "")
    return parts[0], " ".join(parts[1:])


def _walk_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _first_value(objects: list[dict], keys: tuple[str, ...]):
    for obj in objects:
        for key in keys:
            value = obj.get(key)
            if value not in (None, ""):
                return value
    return None


def _source_urls(values) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in values or []:
        value = item if isinstance(item, str) else (
            item.get("uri") or item.get("url") or item.get("source_url") or ""
            if isinstance(item, dict) else ""
        )
        value = str(value).strip()
        try:
            parsed = urlsplit(value)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result[:20]


def _email_value(value) -> tuple[str | None, str | None]:
    if isinstance(value, dict):
        email = value.get("email") or value.get("value") or value.get("address")
        status = value.get("status") or value.get("verification_status") or value.get("smtp_status")
        return (str(email).strip().lower() if email else None, str(status).strip() if status else None)
    if isinstance(value, str):
        return value.strip().lower(), None
    return None, None


def _verification(value) -> str:
    status = str(value or "unknown").strip().casefold().replace("-", "_").replace(" ", "_")
    if status in {"verified", "valid", "deliverable", "deliverable_email", "good"}:
        return "valid"
    if status in {"accept_all", "acceptall", "catch_all", "catchall"}:
        return "accept_all"
    if status in {"invalid", "not_valid", "undeliverable", "bad", "disposable"}:
        return "invalid"
    return "unknown"


def _candidate(
    provider: str,
    full_name: str,
    domain: str,
    *,
    person: dict | None = None,
    company: dict | None = None,
    email_value=None,
    verification_value=None,
    source_values=None,
    confidence_value=None,
    provenance: str = "found",
) -> dict:
    person = person if isinstance(person, dict) else {}
    company = company if isinstance(company, dict) else {}
    email, nested_status = _email_value(email_value if email_value is not None else person.get("email"))
    verification = _verification(verification_value or nested_status or person.get("email_status"))
    if not email:
        return {"status": "not_found", "reason": "No email returned."}
    if verification == "invalid":
        return {"status": "rejected", "reason": "Provider marked the email as invalid or undeliverable."}
    if not is_valid_business_email(email):
        return {"status": "rejected", "reason": "Provider returned an invalid or personal email address."}

    email_domain = email.rsplit("@", 1)[-1]
    if email_domain != domain and not email_domain.endswith("." + domain):
        return {"status": "rejected", "reason": "Provider returned an email outside the company domain."}

    returned_name = str(
        person.get("full_name")
        or person.get("name")
        or " ".join(
            str(person.get(key) or "").strip()
            for key in ("first_name", "last_name")
            if person.get(key)
        )
    ).strip()
    if returned_name and normalize_person_name(returned_name) != normalize_person_name(full_name):
        return {"status": "rejected", "reason": "Provider's returned person name did not match the requested decision-maker."}

    returned_company_domain = normalize_domain(
        str(company.get("domain") or company.get("primary_domain") or company.get("website") or "")
    )
    if returned_company_domain and returned_company_domain != domain:
        # Some data vendors report a secondary email domain while the supplied
        # official website remains the target. The email itself must still match
        # the requested domain (checked above).
        pass

    try:
        confidence = int(confidence_value or person.get("confidence") or person.get("score") or 0)
    except (TypeError, ValueError):
        confidence = 0

    return {
        "status": "found",
        "email": email,
        "verification_status": verification,
        "provenance": str(person.get("provenance") or provenance).casefold(),
        "confidence": max(0, min(confidence, 100)),
        "source_urls": _source_urls(source_values or person.get("sources")),
        "provider": PROVIDER_LABELS[provider],
        "estimated_credits": 1,
        "estimated_credits_max": 9 if provider == "apollo" else 1,
    }


def _error_outcome(provider: str, status_code: int, payload: dict) -> dict:
    message = str(
        payload.get("error")
        or payload.get("message")
        or payload.get("reason")
        or payload.get("error_message")
        or ""
    ).strip()
    code = str(payload.get("error_code") or payload.get("code") or payload.get("status") or "").casefold()
    combined = f"{code} {message}".casefold()
    if status_code == 451 or "opted out" in combined or "opt-out" in combined:
        raise EmailFinderOptOut("This person has opted out of email discovery. RINGO stopped all further provider lookups.")
    credit_limit_reported = "credit" in combined and any(
        marker in combined
        for marker in ("exhausted", "limit", "not enough", "insufficient", "reached", "balance")
    )
    if (
        status_code == 402
        or status_code == 423
        or "insufficient_credit" in combined
        or "not_enough_credit" in combined
        or "not enough credit" in combined
        or "credit balance" in combined
        or "subscription is paused" in combined
        or credit_limit_reported
    ):
        return {"status": "exhausted", "reason": "Credits are exhausted or the provider subscription is paused."}
    if status_code == 429:
        return {"status": "rate_limited", "reason": "Provider rate or usage limit reached; RINGO skipped to the next provider."}
    if status_code in {401, 403} or "invalid_api_key" in combined or "unauthorized" in combined:
        return {"status": "unavailable", "reason": "Provider credentials or API access were rejected."}
    if status_code == 400 and ("no_match" in combined or "no match" in combined or "not found" in combined):
        return {"status": "not_found", "reason": "Provider did not find a matching person."}
    if status_code == 0:
        return {"status": "error", "reason": message or "Provider request failed."}
    return {"status": "error", "reason": message or f"Provider returned HTTP {status_code}."}


def _hunter_find(domain: str, full_name: str, linkedin_url: str | None, provider_cls) -> dict:
    try:
        result = provider_cls().email_finder(domain, full_name, linkedin_url)
    except HunterProviderError as exc:
        return _error_outcome("hunter", int(exc.status_code or 0), {"error": str(exc)})
    email = result.get("email")
    return _candidate(
        "hunter", full_name, domain,
        person={
            "full_name": result.get("returned_name") or full_name,
            "email": email,
            "email_status": result.get("verification_status"),
            "provenance": result.get("provenance"),
            "confidence": result.get("confidence"),
        },
        email_value=email,
        verification_value=result.get("verification_status"),
        source_values=result.get("source_urls"),
        confidence_value=result.get("confidence"),
        provenance=str(result.get("provenance") or "found"),
    ) if email else {"status": "rejected" if result.get("verification_status") == "rejected" else "not_found",
                     "reason": result.get("rejection_reason") or "Hunter did not return a matching work email."}


def _prospeo_find(domain: str, full_name: str, linkedin_url: str | None) -> dict:
    first, last = _name_parts(full_name)
    data = {"full_name": full_name, "first_name": first, "last_name": last, "company_website": domain}
    if linkedin_url:
        data["linkedin_url"] = linkedin_url
    status, payload = _request(
        "POST", PROSPEO_URL,
        headers={"X-KEY": settings.prospeo_api_key.strip(), "Accept": "application/json"},
        json={"data": data, "only_verified_email": True},
    )
    if status >= 400 or payload.get("error") is True:
        return _error_outcome("prospeo", status, payload)
    person = payload.get("person") if isinstance(payload.get("person"), dict) else {}
    company = payload.get("company") if isinstance(payload.get("company"), dict) else {}
    email_record = person.get("email")
    email, nested_status = _email_value(email_record)
    return _candidate(
        "prospeo", full_name, domain, person=person, company=company,
        email_value=email, verification_value=nested_status or person.get("email_status"),
        source_values=person.get("sources") or payload.get("sources"),
        confidence_value=person.get("confidence"),
    ) if email else {"status": "not_found", "reason": "Prospeo did not return an email for this person."}


def _findymail_find(domain: str, full_name: str) -> dict:
    status, payload = _request(
        "POST", FINDYMAIL_URL,
        headers={
            "Authorization": f"Bearer {settings.findymail_api_key.strip()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json={"name": full_name, "domain": domain},
    )
    if status >= 400:
        return _error_outcome("findymail", status, payload)
    contact = payload.get("contact") or (payload.get("payload") or {}).get("contact") or payload
    if not isinstance(contact, dict):
        return {"status": "not_found", "reason": "Findymail returned no matching contact."}
    return _candidate(
        "findymail", full_name, domain,
        person={"name": contact.get("name"), "email": contact.get("email"), "email_status": "valid"},
        company={"domain": contact.get("domain")},
        email_value=contact.get("email"),
        verification_value="valid",
        source_values=contact.get("source_urls"),
    ) if contact.get("email") else {"status": "not_found", "reason": "Findymail did not find a verified email."}


def _apollo_find(domain: str, full_name: str) -> dict:
    status, payload = _request(
        "POST", APOLLO_URL,
        headers={
            "x-api-key": settings.apollo_api_key.strip(),
            "Cache-Control": "no-cache",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        params={
            "name": full_name,
            "domain": domain,
            "reveal_personal_emails": "false",
            "reveal_phone_number": "false",
        },
        json={},
    )
    if status >= 400:
        return _error_outcome("apollo", status, payload)
    person = payload.get("person")
    if not isinstance(person, dict):
        return {"status": "not_found", "reason": "Apollo did not match this person."}
    if not person.get("email"):
        return {
            "status": "not_found",
            "reason": "Apollo matched the person but did not return a work email.",
            "estimated_credits": 1,
            "estimated_credits_max": 1,
        }
    result = _candidate(
        "apollo", full_name, domain,
        person=person,
        company=person.get("organization") if isinstance(person.get("organization"), dict) else {},
        email_value=person.get("email"),
        verification_value=person.get("email_status"),
        source_values=person.get("sources"),
        confidence_value=person.get("match_confidence_score"),
    )
    if result.get("status") != "found":
        result["estimated_credits"] = 1
        result["estimated_credits_max"] = 9
    return result


def _snov_token() -> tuple[str | None, dict | None]:
    status, payload = _request(
        "POST", SNOV_TOKEN_URL,
        headers={"Accept": "application/json"},
        data={
            "grant_type": "client_credentials",
            "client_id": settings.snov_client_id.strip(),
            "client_secret": settings.snov_client_secret.strip(),
        },
    )
    if status >= 400:
        return None, _error_outcome("snov", status, payload)
    token = payload.get("access_token")
    if not token:
        return None, _error_outcome("snov", status, payload)
    return str(token), None


def _snov_extract(payload: dict, full_name: str, domain: str) -> dict:
    objects = list(_walk_dicts(payload))
    candidates = []
    for obj in objects:
        raw_email = obj.get("email")
        email, status = _email_value(raw_email)
        if email and "@" in email:
            candidates.append((email, status, obj))
    for email, status, obj in candidates:
        nested_name = (
            obj.get("full_name") or obj.get("name")
            or " ".join(str(obj.get(key) or "").strip() for key in ("first_name", "last_name") if obj.get(key))
        )
        result = _candidate(
            "snov", full_name, domain,
            person={"full_name": nested_name or full_name, "email": email},
            email_value=email,
            verification_value=status or obj.get("smtp_status") or obj.get("status"),
            source_values=obj.get("sources"),
        )
        if result.get("status") == "found":
            return result
    return {"status": "not_found", "reason": "Snov.io returned no matching email."}


def _snov_poll(domain: str, full_name: str, task: dict) -> dict:
    token, error = _snov_token()
    if error:
        return error
    status, payload = _request(
        "GET", SNOV_RESULT_URL,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        params={"task_hash": str(task.get("task_hash") or "")},
    )
    if status >= 400:
        return _error_outcome("snov", status, payload)
    state = str(payload.get("status") or "").casefold()
    if state in {"in_progress", "processing", "pending", "started", "queued"}:
        return {"status": "pending", "reason": "Snov.io is still processing this lookup.", "task": task}
    if state in {"not_enough_credits", "insufficient_credits"}:
        return {"status": "exhausted", "reason": "Snov.io credits are exhausted."}
    if payload.get("success") is False and state not in {"completed", "done", "finished"}:
        return {"status": "error", "reason": str(payload.get("message") or payload.get("error") or "Snov.io could not complete the lookup.")}
    return _snov_extract(payload, full_name, domain)


def _snov_start(domain: str, full_name: str) -> dict:
    token, error = _snov_token()
    if error:
        return error
    first, last = _name_parts(full_name)
    status, payload = _request(
        "POST", SNOV_START_URL,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"},
        json={"rows": [{"first_name": first, "last_name": last, "domain": domain}]},
    )
    if status >= 400:
        return _error_outcome("snov", status, payload)
    state = str(payload.get("status") or "").casefold()
    if state in {"not_enough_credits", "insufficient_credits"}:
        return {"status": "exhausted", "reason": "Snov.io credits are exhausted."}
    task_hash = payload.get("task_hash") or payload.get("taskHash")
    if task_hash:
        return {"status": "pending", "reason": "Snov.io accepted the lookup; results are still processing.", "task": {"provider": "snov", "task_hash": str(task_hash)}}
    return _snov_extract(payload, full_name, domain)


def _dropcontact_extract(payload: dict, full_name: str, domain: str) -> dict:
    objects = list(_walk_dicts(payload))
    for obj in objects:
        email_value = obj.get("email")
        values = email_value if isinstance(email_value, list) else [email_value]
        for raw in values:
            email, qualification = _email_value(raw)
            if not email:
                continue
            returned_name = obj.get("full_name") or obj.get("name") or " ".join(
                str(obj.get(key) or "").strip() for key in ("first_name", "last_name") if obj.get(key)
            )
            result = _candidate(
                "dropcontact", full_name, domain,
                person={"full_name": returned_name or full_name, "email": email},
                email_value=email,
                verification_value=qualification,
                source_values=obj.get("sources"),
            )
            if result.get("status") == "found":
                return result
    return {"status": "not_found", "reason": "Dropcontact returned no matching email."}


def _dropcontact_poll(domain: str, full_name: str, task: dict) -> dict:
    request_id = str(task.get("request_id") or "")
    status, payload = _request(
        "GET", f"{DROPCONTACT_URL}/{request_id}",
        headers={"X-Access-Token": settings.dropcontact_api_key.strip(), "Accept": "application/json"},
    )
    if status >= 400:
        return _error_outcome("dropcontact", status, payload)
    if payload.get("success") is False:
        reason = str(payload.get("reason") or "Dropcontact is still processing this lookup.")
        if "not ready" in reason.casefold() or "try again" in reason.casefold():
            return {"status": "pending", "reason": "Dropcontact is still processing this lookup.", "task": task}
        if "credit" in reason.casefold() and ("not enough" in reason.casefold() or "insufficient" in reason.casefold()):
            return {"status": "exhausted", "reason": "Dropcontact credits are exhausted."}
        return {"status": "error", "reason": reason}
    return _dropcontact_extract(payload, full_name, domain)


def _dropcontact_start(domain: str, full_name: str, linkedin_url: str | None) -> dict:
    first, last = _name_parts(full_name)
    record = {"first_name": first, "last_name": last, "website": domain}
    if linkedin_url:
        record["linkedin"] = linkedin_url
    status, payload = _request(
        "POST", DROPCONTACT_URL,
        headers={
            "X-Access-Token": settings.dropcontact_api_key.strip(),
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json={"data": [record], "language": "en"},
    )
    if status >= 400:
        return _error_outcome("dropcontact", status, payload)
    if payload.get("success") is False or payload.get("error") is True:
        return _error_outcome("dropcontact", status, payload)
    request_id = payload.get("request_id") or payload.get("requestId")
    if request_id:
        return {
            "status": "pending",
            "reason": "Dropcontact accepted the lookup; results are still processing.",
            "task": {"provider": "dropcontact", "request_id": str(request_id)},
        }
    return _dropcontact_extract(payload, full_name, domain)


def find_person_work_email(
    domain: str,
    full_name: str,
    linkedin_url: str | None = None,
    *,
    pending_tasks: list[dict] | None = None,
    prior_attempts: list[dict] | None = None,
    provider_slugs: list[str] | None = None,
    hunter_provider_cls=HunterProvider,
) -> dict:
    """Find one person's work email, optionally restricted to explicitly selected providers."""
    normalized_domain = normalize_domain(domain)
    normalized_name = " ".join(str(full_name or "").split())
    if not normalized_domain or len(normalized_name.split()) < 2:
        return {
            "email": None, "status": "not_found", "provider": None,
            "provider_attempts": [], "pending_tasks": [],
            "verification_status": "not_found", "confidence": 0,
            "estimated_credits": 0,
        }

    pending_by_provider = {
        str(item.get("provider")): item
        for item in (pending_tasks or [])
        if isinstance(item, dict) and item.get("provider")
    }
    prior_by_provider = {
        str(item.get("provider")): item
        for item in (prior_attempts or [])
        if isinstance(item, dict) and item.get("provider")
    }
    attempts: list[dict] = []
    estimated_credits = 0
    estimated_credits_max = 0
    available_slugs = configured_provider_slugs()
    if provider_slugs is None:
        selected_slugs = available_slugs
    else:
        requested_slugs = {str(slug).strip().casefold() for slug in provider_slugs}
        selected_slugs = [slug for slug in available_slugs if slug in requested_slugs]
    for slug in selected_slugs:
        label = PROVIDER_LABELS[slug]
        pending_task = pending_by_provider.get(slug)
        prior_attempt = prior_by_provider.get(label)
        if prior_attempt and not pending_task:
            attempts.append(prior_attempt)
            estimated_credits += int(prior_attempt.get("estimated_credits") or 0)
            estimated_credits_max += int(
                prior_attempt.get("estimated_credits_max")
                or prior_attempt.get("estimated_credits")
                or 0
            )
            continue
        if pending_task:
            if slug == "dropcontact":
                outcome = _dropcontact_poll(normalized_domain, normalized_name, pending_task)
            elif slug == "snov":
                outcome = _snov_poll(normalized_domain, normalized_name, pending_task)
            else:
                outcome = {"status": "not_found", "reason": "The pending provider task is no longer supported."}
        elif slug == "hunter":
            outcome = _hunter_find(normalized_domain, normalized_name, linkedin_url, hunter_provider_cls)
        elif slug == "prospeo":
            outcome = _prospeo_find(normalized_domain, normalized_name, linkedin_url)
        elif slug == "findymail":
            outcome = _findymail_find(normalized_domain, normalized_name)
        elif slug == "apollo":
            outcome = _apollo_find(normalized_domain, normalized_name)
        elif slug == "snov":
            outcome = _snov_start(normalized_domain, normalized_name)
        else:
            outcome = _dropcontact_start(normalized_domain, normalized_name, linkedin_url)

        status = str(outcome.get("status") or "error")
        attempt_credits = int(outcome.get("estimated_credits") or 0)
        attempt_credits_max = int(outcome.get("estimated_credits_max") or attempt_credits)
        estimated_credits += attempt_credits
        estimated_credits_max += attempt_credits_max
        attempts.append({
            "provider": label,
            "status": status,
            "message": str(outcome.get("reason") or ""),
            "estimated_credits": attempt_credits,
            "estimated_credits_max": attempt_credits_max,
        })
        if status == "found":
            outcome["provider_attempts"] = attempts
            outcome["pending_tasks"] = []
            outcome["estimated_credits"] = estimated_credits
            outcome["estimated_credits_max"] = estimated_credits_max
            return outcome
        if status == "pending":
            task = outcome.get("task") or pending_task
            return {
                "email": None,
                "status": "pending",
                "provider": label,
                "verification_status": "pending",
                "provenance": None,
                "confidence": 0,
                "source_urls": [],
                "provider_attempts": attempts,
                "pending_tasks": [task] if task else [],
                "estimated_credits": estimated_credits,
                "estimated_credits_max": estimated_credits_max,
                "rejection_reason": outcome.get("reason"),
            }

    return {
        "email": None,
        "status": "not_found",
        "provider": None,
        "verification_status": "not_found",
        "provenance": None,
        "confidence": 0,
        "source_urls": [],
        "provider_attempts": attempts,
        "pending_tasks": [],
        "estimated_credits": estimated_credits,
        "estimated_credits_max": estimated_credits_max,
        "rejection_reason": "No configured email provider returned a matching company-domain email.",
    }
