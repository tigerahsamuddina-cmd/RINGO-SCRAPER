from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import (
    Campaign,
    CampaignApifyActor,
    CampaignApifyDatasetItem,
    CampaignApifyExecutionPolicy,
    CampaignApifyRunRequest,
    ApifyWorkerHeartbeat,
    Lead,
)
from app.services.apify_accounting import (
    ApifyAccountingError,
    mark_apify_run_started,
    settle_apify_run,
)
from app.services.providers.apify import ApifyProvider, ApifyProviderError
from app.services.scoring import score_lead
from app.services.ai import ai_fields

logger = logging.getLogger("ringo.apify.worker")
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}
DEFINITE_START_REJECTIONS = {400, 401, 402, 403, 404, 422, 429}
EMAIL_RE = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _domain(value: object) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parsed.hostname or "").lower().strip(".")
    except ValueError:
        return None
    if not host or "." not in host or len(host) > 253:
        return None
    if host == "localhost" or re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host):
        return None
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    return host[4:] if host.startswith("www.") else host


def _first_value(record: dict, keys: tuple[str, ...]) -> object | None:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return value
    return None


def _string_list(value: object, keys: tuple[str, ...] = ()) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, list) else [value]
    result: list[str] = []
    seen: set[str] = set()
    for item in values[:100]:
        if isinstance(item, dict):
            item = _first_value(item, keys)
        candidate = str(item or "").strip()
        if not candidate:
            continue
        key = candidate.casefold()
        if key not in seen:
            result.append(candidate[:500])
            seen.add(key)
    return result


def _emails(record: dict) -> list[str]:
    raw = _first_value(record, ("emails", "email", "businessEmail", "business_email", "companyEmail", "company_email"))
    candidates = _string_list(raw, ("email", "value", "address"))
    return [value for value in candidates if EMAIL_RE.fullmatch(value)][:30]


def _phones(record: dict) -> list[str]:
    raw = _first_value(record, ("phones", "phone", "phoneUnformatted", "phoneNumber", "phone_number", "telephone", "businessPhone", "business_phone"))
    candidates = _string_list(raw, ("phone", "value", "number"))
    return [value for value in candidates if sum(char.isdigit() for char in value) >= 7][:20]


def _decision_makers(record: dict) -> list[dict]:
    raw = _first_value(record, ("decisionMakers", "decision_makers", "contacts", "people", "employees"))
    entries = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    top_name = _first_value(record, ("contactName", "contact_name", "personName", "person_name", "fullName"))
    top_title = _first_value(record, ("contactTitle", "contact_title", "jobTitle", "job_title", "title"))
    if top_name:
        entries.append({"name": top_name, "title": top_title,
                        "email": _first_value(record, ("contactEmail", "contact_email")),
                        "linkedin_url": _first_value(record, ("linkedinUrl", "linkedin_url"))})
    output = []
    seen = set()
    for entry in entries[:50]:
        if not isinstance(entry, dict):
            continue
        name = _first_value(entry, ("name", "fullName", "full_name", "personName"))
        title = _first_value(entry, ("title", "jobTitle", "job_title", "position", "role"))
        email = _first_value(entry, ("email", "businessEmail", "business_email"))
        if not name or not (title or email):
            continue
        normalized_email = str(email).strip() if email else ""
        if normalized_email and not EMAIL_RE.fullmatch(normalized_email):
            normalized_email = ""
        linkedin = _first_value(entry, ("linkedinUrl", "linkedin_url", "linkedin"))
        linkedin_url = str(linkedin).strip()[:500] if linkedin else ""
        try:
            parsed = urlsplit(linkedin_url)
            if parsed.scheme != "https" or parsed.hostname not in {"linkedin.com", "www.linkedin.com"}:
                linkedin_url = ""
        except ValueError:
            linkedin_url = ""
        person = {
            "name": str(name).strip()[:180],
            "title": str(title).strip()[:160] if title else "",
            "email": normalized_email,
            "linkedin_url": linkedin_url,
            "source": "Apify Actor dataset",
        }
        key = (person["name"].casefold(), person["title"].casefold(), normalized_email.casefold())
        if key not in seen:
            output.append(person)
            seen.add(key)
    return output[:30]


LISTING_HOSTS = (
    "google.com", "maps.google.com", "goo.gl", "g.page", "yelp.com", "facebook.com",
    "instagram.com", "linkedin.com", "apify.com", "tripadvisor.com", "yellowpages.com",
)


def _is_listing_url(value) -> bool:
    """True for map/directory/social links that are not the business's own website."""
    try:
        host = (urlsplit(str(value).strip()).hostname or "").lower().strip(".")
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("google.") or ".google." in host:
        return True
    return any(host == item or host.endswith("." + item) for item in LISTING_HOSTS)


def _looks_like_place(record: dict) -> bool:
    """Business listing records (Google Maps, Yelp, directories) rather than people."""
    if any(record.get(key) for key in ("fullName", "full_name", "firstName", "first_name", "jobTitle", "job_title")):
        return False
    return any(record.get(key) not in (None, "", [], {}) for key in (
        "placeId", "place_id", "cid", "fid", "categoryName", "categories", "totalScore",
        "reviewsCount", "rating", "street", "plusCode", "location", "openingHours",
    ))


def normalize_dataset_record(record: dict) -> dict | None:
    """Map common public business dataset fields to RINGO's conservative lead shape."""
    if not isinstance(record, dict):
        return None
    website_value = _first_value(record, (
        "website", "companyWebsite", "company_website", "websiteUrl", "website_url",
        "domain", "companyDomain", "company_domain",
    ))
    if not website_value:
        fallback_url = _first_value(record, ("url",))
        if fallback_url and not _is_listing_url(fallback_url):
            website_value = fallback_url
    domain = _domain(website_value)
    if domain and _is_listing_url("https://" + domain):
        domain = None
        website_value = None
    website = None
    if domain:
        raw_website = str(website_value).strip()
        if raw_website.startswith("https://") or raw_website.startswith("http://"):
            website = raw_website[:500]
        else:
            website = "https://" + domain

    name = _first_value(record, (
        "companyName", "company_name", "businessName", "business_name",
        "organizationName", "organization_name", "organization", "company", "business",
    ))
    phones = _phones(record)
    if not name and (domain or phones):
        name = _first_value(record, ("name",))
    if not name and (domain or phones) and _looks_like_place(record):
        # Google Maps / Yelp style Actors put the business name in "title".
        name = _first_value(record, ("title", "placeName", "place_name"))
    company_name = str(name or "").strip()[:240]
    emails = _emails(record)
    if not company_name or not (domain or phones):
        return None

    city = _first_value(record, ("city", "locality", "town"))
    region = _first_value(record, ("state", "region", "province", "stateCode"))
    country = _first_value(record, ("country", "countryName", "country_code", "countryCode"))
    address = _first_value(record, ("address", "streetAddress", "street_address", "fullAddress", "street"))
    industry = _first_value(record, ("industry", "category", "categoryName", "businessType", "business_type"))
    if not industry and isinstance(record.get("categories"), list):
        industry = next((str(item) for item in record["categories"] if isinstance(item, str) and item.strip()), None)
    description = _first_value(record, ("description", "about", "summary"))
    source_url = _first_value(record, ("sourceUrl", "source_url", "profileUrl", "profile_url"))
    if not source_url and _looks_like_place(record):
        source_url = _first_value(record, ("url", "placeUrl", "googleMapsUrl"))
    source_urls = []
    for candidate in [source_url, website]:
        if candidate:
            candidate = str(candidate).strip()
            try:
                parsed = urlsplit(candidate)
                if parsed.scheme in {"http", "https"} and parsed.hostname:
                    source_urls.append(candidate[:500])
            except ValueError:
                pass

    return {
        "company_name": company_name,
        "website": website,
        "domain": domain,
        "industry": str(industry or "")[:120] or None,
        "address": str(address or "")[:500] or None,
        "city": str(city or "")[:120] or None,
        "region": str(region or "")[:120] or None,
        "country": str(country or "")[:120] or None,
        "phones": phones,
        "emails": emails,
        "decision_makers": _decision_makers(record),
        "description": str(description or "")[:5000] or None,
        "source_urls": list(dict.fromkeys(source_urls)),
    }


def _lead_dedupe_key(normalized: dict) -> str:
    if normalized.get("domain"):
        return f"domain:{normalized['domain']}"[:300]
    digits = re.sub(r"\D", "", (normalized.get("phones") or [""])[0])
    return f"phone:{digits}"[:300]


def import_dataset_items(
    db,
    request_record: CampaignApifyRunRequest,
    actor: CampaignApifyActor,
    items: list[dict],
) -> dict:
    """Idempotently retain source records and merge supported company fields into leads."""
    campaign = db.get(Campaign, request_record.campaign_id)
    if campaign is None:
        return {"seen": 0, "inserted": 0, "updated": 0, "skipped": 0}
    result = {"seen": len(items), "inserted": 0, "updated": 0, "skipped": 0}
    actor_source = f"Apify Actor: {actor.title}"[:180]
    for record in items:
        if not isinstance(record, dict):
            result["skipped"] += 1
            continue
        try:
            serialized = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            result["skipped"] += 1
            continue
        if len(serialized.encode("utf-8")) > 200_000:
            result["skipped"] += 1
            continue
        item_key = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        already = db.scalar(select(CampaignApifyDatasetItem).where(
            CampaignApifyDatasetItem.run_request_id == request_record.id,
            CampaignApifyDatasetItem.item_key == item_key,
        ))
        if already is not None:
            continue

        normalized = normalize_dataset_record(record)
        audit = CampaignApifyDatasetItem(
            campaign_id=request_record.campaign_id,
            run_request_id=request_record.id,
            item_key=item_key,
            payload=record,
            normalized_dedupe_key=_lead_dedupe_key(normalized) if normalized else None,
            import_status="PENDING",
        )
        db.add(audit)
        if normalized is None:
            audit.import_status = "SKIPPED"
            audit.import_note = "No reliable company name plus website/domain or business phone was present."
            result["skipped"] += 1
            continue

        dedupe_key = _lead_dedupe_key(normalized)
        lead = db.scalar(select(Lead).where(
            Lead.campaign_id == request_record.campaign_id,
            Lead.dedupe_key == dedupe_key,
        ))
        is_new = lead is None
        if is_new:
            lead = Lead(
                campaign_id=request_record.campaign_id,
                dedupe_key=dedupe_key,
                company_name=normalized["company_name"],
                website=normalized["website"],
                domain=normalized["domain"],
                industry=normalized["industry"],
                address=normalized["address"],
                city=normalized["city"],
                region=normalized["region"],
                country=normalized["country"],
                phones=[],
                emails=[],
                decision_makers=[],
                industry_match=False,
                location_match=False,
                description=normalized["description"],
                source_names=[],
                source_urls=[],
                score=0,
                status="needs_review",
                validation_notes=["Imported from an Apify Actor dataset; verify independently before outreach."],
            )
            db.add(lead)
            db.flush()
        else:
            for field in ("website", "domain", "industry", "address", "city", "region", "country", "description"):
                if not getattr(lead, field) and normalized.get(field):
                    setattr(lead, field, normalized[field])

        def merge_strings(existing, incoming):
            values = list(existing or [])
            seen = {str(value).casefold() for value in values}
            for value in incoming or []:
                if str(value).casefold() not in seen:
                    values.append(value)
                    seen.add(str(value).casefold())
            return values

        lead.phones = merge_strings(lead.phones, normalized["phones"])
        lead.emails = merge_strings(lead.emails, normalized["emails"])
        lead.source_names = merge_strings(lead.source_names, [actor_source])
        lead.source_urls = merge_strings(lead.source_urls, [actor.actor_url, *normalized["source_urls"]])
        existing_people = list(lead.decision_makers or [])
        known_people = {
            (str(person.get("name") or "").casefold(), str(person.get("title") or "").casefold(),
             str(person.get("email") or "").casefold())
            for person in existing_people if isinstance(person, dict)
        }
        for person in normalized["decision_makers"]:
            key = (person["name"].casefold(), person["title"].casefold(), person["email"].casefold())
            if key not in known_people:
                existing_people.append(person)
                known_people.add(key)
        lead.decision_makers = existing_people
        score, status, notes = score_lead(
            {
                **ai_fields(lead),
                "company_name": lead.company_name,
                "website": lead.website,
                "phones": lead.phones,
                "emails": lead.emails,
                "decision_makers": lead.decision_makers,
                "industry": lead.industry,
                "description": lead.description,
                "industry_match": False,
                "location_match": False,
                "country": lead.country,
            },
            campaign.industry,
            campaign.location,
        )
        # Apify is an external discovery source, not RINGO's qualification
        # workflow. A newly imported company must remain pending review even
        # when the raw dataset happens to contain contact details that score well.
        # Also do not promote an existing unqualified lead based only on an
        # Actor payload; preserve a pre-existing qualified status.
        was_already_qualified = not is_new and lead.status == "qualified"
        if not was_already_qualified:
            score = min(score, 74)
            status = "needs_review" if is_new else (lead.status or "needs_review")

        lead.score = score
        lead.status = status
        lead.validation_notes = list(dict.fromkeys(
            (lead.validation_notes or []) + notes
        ))[:30]
        audit.imported_lead_id = lead.id
        audit.import_status = "IMPORTED" if is_new else "MERGED"
        audit.import_note = "Company fields were imported with Apify Actor source attribution; lead remains unqualified pending review."
        result["inserted" if is_new else "updated"] += 1
    db.commit()
    return result


APIFY_DATASET_PAGE_SIZE = 250


def import_run_dataset(
    db,
    request_record: CampaignApifyRunRequest,
    actor: CampaignApifyActor,
    provider: ApifyProvider,
    dataset_id: str,
    max_items: int,
    heartbeat_callback=None,
) -> dict:
    """Read and commit a bounded dataset in pages; retries are safe via item hashes."""
    try:
        total_limit = max(1, min(int(max_items), 10000))
    except (TypeError, ValueError, OverflowError):
        total_limit = 1000
    aggregate = {"seen": 0, "inserted": 0, "updated": 0, "skipped": 0}
    offset = 0
    while offset < total_limit:
        page_limit = min(APIFY_DATASET_PAGE_SIZE, total_limit - offset)
        if heartbeat_callback is not None:
            heartbeat_callback()
        page = provider.dataset_items(dataset_id, limit=page_limit, offset=offset)
        if not page:
            break
        result = import_dataset_items(db, request_record, actor, page)
        for key in aggregate:
            aggregate[key] += int(result.get(key, 0))
        offset += len(page)
        if len(page) < page_limit:
            break
    return aggregate


def _release_failed_start(db, request_record: CampaignApifyRunRequest, actor_email: str, reason: str) -> None:
    policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
        CampaignApifyExecutionPolicy.campaign_id == request_record.campaign_id
    ).with_for_update())
    if policy is not None:
        reservation = float(request_record.reserved_cost_usd or 0)
        policy.reserved_spend_usd = max(0.0, float(policy.reserved_spend_usd or 0) - reservation)
        policy.reserved_run_count = max(0, int(policy.reserved_run_count or 0) - 1)
        from app.models import CampaignApifySpendLedger
        db.add(CampaignApifySpendLedger(
            campaign_id=request_record.campaign_id,
            run_request_id=request_record.id,
            actor_id=request_record.actor_id,
            entry_type="RELEASE",
            amount_usd=reservation,
            idempotency_key=f"run:{request_record.id}:release:start-failed",
            note="Reservation released after Apify definitively rejected the start request.",
            created_by_email=actor_email,
        ))
    request_record.reserved_cost_usd = 0
    request_record.status = "START_FAILED"
    request_record.approval_note = reason[:500]
    request_record.finished_at = datetime.now(timezone.utc)
    db.commit()


def _claim_next_request(session_factory) -> int | None:
    with session_factory() as db:
        statement = (
            select(CampaignApifyRunRequest)
            .join(
                CampaignApifyExecutionPolicy,
                CampaignApifyExecutionPolicy.campaign_id == CampaignApifyRunRequest.campaign_id,
            )
            .where(
                CampaignApifyRunRequest.status == "APPROVED_STAGED",
                CampaignApifyExecutionPolicy.execution_enabled.is_(True),
            )
            .order_by(CampaignApifyRunRequest.created_at.asc(), CampaignApifyRunRequest.id.asc())
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        request_record = db.scalar(statement)
        if request_record is None:
            return None
        # Persist this claim before making the external request. A crash leaves STARTING
        # for manual reconciliation and cannot silently trigger a duplicate paid run.
        request_record.status = "STARTING"
        db.commit()
        return request_record.id


def _start_claimed_request(session_factory, request_id: int, provider: ApifyProvider) -> bool:
    with session_factory() as db:
        request_record = db.get(CampaignApifyRunRequest, request_id)
        if request_record is None or request_record.status != "STARTING":
            return False
        policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
            CampaignApifyExecutionPolicy.campaign_id == request_record.campaign_id
        ))
        actor = db.scalar(select(CampaignApifyActor).where(
            CampaignApifyActor.campaign_id == request_record.campaign_id,
            CampaignApifyActor.actor_id == request_record.actor_id,
        ))
        if (
            not settings.apify_execution_master_switch
            or not settings.apify_api_token
            or policy is None
            or not policy.execution_enabled
            or actor is None
            or request_record.actor_id not in (policy.allowed_actor_ids or [])
            or request_record.pricing_model not in (policy.allowed_pricing_models or [])
            or (policy.free_only and request_record.pricing_model != "FREE")
            or policy.max_cost_usd <= 0
            or policy.campaign_budget_usd <= 0
            or float(request_record.reserved_cost_usd or 0) <= 0
            or float(request_record.reserved_cost_usd or 0) != float(request_record.requested_cost_cap_usd or 0)
            or float(policy.spent_to_date_usd or 0) + float(policy.reserved_spend_usd or 0) > float(policy.campaign_budget_usd or 0)
            or int(policy.reserved_run_count or 0) < 1
        ):
            # Revert only if no external request has been issued by this worker.
            request_record.status = "APPROVED_STAGED"
            db.commit()
            return False
        actor_id = request_record.actor_id
        input_config = dict(request_record.input_config or {})
        timeout_seconds = int(policy.max_runtime_seconds)
        memory_mb = int(policy.max_memory_mb)
        max_items = int(policy.max_result_items)
        max_cost = float(request_record.requested_cost_cap_usd)
        owner_email = request_record.approved_by_email or request_record.requested_by_email

    try:
        started = provider.start_actor(
            actor_id=actor_id,
            input_config=input_config,
            timeout_seconds=timeout_seconds,
            memory_mb=memory_mb,
            max_items=max_items,
            max_total_charge_usd=max_cost,
        )
    except ApifyProviderError as exc:
        if exc.status_code in DEFINITE_START_REJECTIONS:
            with session_factory() as db:
                request_record = db.get(CampaignApifyRunRequest, request_id)
                if request_record is not None and request_record.status == "STARTING":
                    _release_failed_start(db, request_record, owner_email, str(exc))
        # Network errors, timeouts and provider 5xx responses remain STARTING.
        # They are intentionally not retried because the provider may have accepted the POST.
        logger.warning("Apify start for request %s requires review: %s", request_id, str(exc))
        return False

    with session_factory() as db:
        try:
            # Link the returned run ID before any further checks. If the provider
            # response is anomalous, the worker can still abort and account for it.
            mark_apify_run_started(db, request_id, started["run_id"])
        except ApifyAccountingError:
            logger.exception("Could not link Apify run to approved request %s", request_id)
            # Do not reissue the start request. The STARTING record is a recovery marker.
            return False

    if started["actor_id"] != actor_id:
        try:
            provider.abort_actor_run(started["run_id"])
        except ApifyProviderError:
            logger.exception("Could not abort mismatched Actor run for request %s", request_id)
        logger.error("Apify returned a mismatched Actor ID for request %s; it was linked for safe monitoring", request_id)
        return False
    return True


def _monitor_running_requests(session_factory, provider: ApifyProvider) -> dict:
    outcomes = {"checked": 0, "aborted": 0, "settled": 0, "imported": 0}
    with session_factory() as db:
        records = list(db.scalars(
            select(CampaignApifyRunRequest)
            .where(CampaignApifyRunRequest.status == "RUNNING")
            .order_by(CampaignApifyRunRequest.started_at.asc())
            .limit(100)
        ).all())
        snapshots = [
            (item.id, item.campaign_id, item.actor_id, item.apify_run_id)
            for item in records
        ]

    for request_id, campaign_id, actor_id, run_id in snapshots:
        record_worker_heartbeat(session_factory, {
            "state": "MONITORING_RUN",
            "request_id": request_id,
        })
        if not run_id:
            continue
        outcomes["checked"] += 1
        with session_factory() as db:
            request_record = db.get(CampaignApifyRunRequest, request_id)
            policy = db.scalar(select(CampaignApifyExecutionPolicy).where(
                CampaignApifyExecutionPolicy.campaign_id == campaign_id
            ))
        if request_record is None or policy is None:
            continue
        try:
            run_info = provider.actor_run_info(run_id)
        except ApifyProviderError as exc:
            logger.warning("Could not refresh tracked Apify run %s: %s", run_id, str(exc))
            continue
        actor_mismatch = run_info["actor_id"] != actor_id
        if actor_mismatch:
            logger.error("Tracked Apify run %s has an unexpected Actor ID; aborting and recording any confirmed charge", run_id)

        started_at = _parse_datetime(run_info.get("started_at"))
        elapsed = (datetime.now(timezone.utc) - started_at).total_seconds() if started_at else 0
        should_abort = (
            run_info["status"] in {"READY", "RUNNING"}
            and (
                actor_mismatch
                or not settings.apify_execution_master_switch
                or not policy.execution_enabled
                or elapsed > int(policy.max_runtime_seconds or 0)
            )
        )
        if should_abort:
            if actor_mismatch:
                stop_reason = "Apify reported a different Actor for this run."
            elif not settings.apify_execution_master_switch:
                stop_reason = "APIFY_EXECUTION_MASTER_SWITCH was turned off on Railway."
            elif not policy.execution_enabled:
                stop_reason = "campaign execution was disabled or the campaign limits were saved while it ran."
            else:
                stop_reason = f"it reached the {int(policy.max_runtime_seconds or 0) // 60} minute time limit. Raise Max time in Run now."
            try:
                provider.abort_actor_run(run_id)
                outcomes["aborted"] += 1
                with session_factory() as db:
                    stopped = db.get(CampaignApifyRunRequest, request_id)
                    if stopped is not None and not str(stopped.approval_note or "").startswith("Stopped by RINGO"):
                        stopped.approval_note = f"Stopped by RINGO because {stop_reason}"[:500]
                        db.commit()
            except ApifyProviderError as exc:
                logger.warning("Could not abort Apify run %s: %s", run_id, str(exc))
            continue

        if run_info["status"] not in TERMINAL_STATUSES:
            continue
        finished_at = _parse_datetime(run_info.get("finished_at"))
        if (
            finished_at is None
            or datetime.now(timezone.utc).timestamp() < finished_at.timestamp() + 10
            or run_info.get("usage_total_usd") is None
        ):
            continue

        final_status = "SUCCEEDED" if run_info["status"] == "SUCCEEDED" and not actor_mismatch else "FAILED"
        with session_factory() as db:
            request_record = db.get(CampaignApifyRunRequest, request_id)
            if request_record is None or request_record.status != "RUNNING":
                continue
            try:
                settled = settle_apify_run(
                    db,
                    request_id,
                    run_id,
                    actual_cost_usd=run_info["usage_total_usd"],
                    final_status=final_status,
                    actor_email=request_record.approved_by_email or "ringo-apify-worker",
                    finished_at=finished_at,
                )
            except ApifyAccountingError as exc:
                logger.error("Apify settlement blocked for run %s: %s", run_id, str(exc))
                continue
            outcomes["settled"] += 1
            if final_status == "FAILED":
                # Keep Apify's own explanation so the owner sees why, not just "failed".
                reason = (
                    "Apify reported a different Actor for this run."
                    if actor_mismatch else
                    (run_info.get("status_message") or f"The Actor ended as {run_info['status']}.")
                )
                failed_record = db.get(CampaignApifyRunRequest, request_id)
                if failed_record is not None and not str(failed_record.approval_note or "").startswith("Stopped by RINGO"):
                    failed_record.approval_note = f"Apify says: {reason}"[:500]
                    db.commit()

        # Import partial results too: a run stopped early (time limit, abort) keeps what it found.
        if not actor_mismatch and run_info.get("dataset_id"):
            with session_factory() as db:
                request_record = db.get(CampaignApifyRunRequest, request_id)
                actor = db.scalar(select(CampaignApifyActor).where(
                    CampaignApifyActor.campaign_id == campaign_id,
                    CampaignApifyActor.actor_id == actor_id,
                ))
                if request_record is None or actor is None:
                    continue
                try:
                    imported = import_run_dataset(
                        db,
                        request_record,
                        actor,
                        provider,
                        run_info["dataset_id"],
                        int(policy.max_result_items or 1000),
                        heartbeat_callback=lambda: record_worker_heartbeat(
                            session_factory,
                            {"state": "IMPORTING_DATASET", "request_id": request_id},
                        ),
                    )
                    outcomes["imported"] += imported["inserted"] + imported["updated"]
                    kept = imported["inserted"] + imported["updated"]
                    if final_status != "SUCCEEDED" and kept:
                        note = str(request_record.approval_note or "")
                        request_record.approval_note = (
                            f"{note} It stopped early, but the {kept} result{'s' if kept != 1 else ''} it found {'were' if kept != 1 else 'was'} added to leads."
                        ).strip()[:500]
                        db.commit()
                except ApifyProviderError as exc:
                    logger.warning("Dataset import for Apify run %s can be retried: %s", run_id, str(exc))
    return outcomes


def record_worker_heartbeat(session_factory, result: dict | None = None) -> None:
    """Persist the dedicated worker's health without ever exposing provider secrets."""
    try:
        with session_factory() as db:
            heartbeat = db.get(ApifyWorkerHeartbeat, 1)
            if heartbeat is None:
                heartbeat = ApifyWorkerHeartbeat(id=1)
                db.add(heartbeat)
            heartbeat.last_seen_at = datetime.now(timezone.utc)
            heartbeat.execution_enabled = bool(settings.apify_execution_master_switch)
            heartbeat.api_token_configured = bool(settings.apify_api_token)
            heartbeat.last_result = dict(result or {})
            db.commit()
    except Exception:
        logger.exception("Could not persist Apify worker heartbeat")


def run_worker_once(session_factory=SessionLocal, provider: ApifyProvider | None = None) -> dict:
    """One durable worker tick. Runs from the dedicated worker or the opt-out in-API thread."""
    provider = provider or ApifyProvider()
    record_worker_heartbeat(session_factory, {"state": "TICK_STARTED"})
    if not settings.apify_api_token:
        result = {
            "enabled": False,
            "started": False,
            "reason": "Apify token is not configured.",
        }
        record_worker_heartbeat(session_factory, result)
        return result

    monitored = _monitor_running_requests(session_factory, provider)
    if not settings.apify_execution_master_switch:
        result = {
            "enabled": False,
            "started": False,
            "monitor": monitored,
            "reason": "Deployment execution latch is disabled.",
        }
        record_worker_heartbeat(session_factory, result)
        return result

    request_id = _claim_next_request(session_factory)
    started = _start_claimed_request(session_factory, request_id, provider) if request_id is not None else False
    result = {
        "enabled": True,
        "started": started,
        "request_id": request_id,
        "monitor": monitored,
    }
    record_worker_heartbeat(session_factory, result)
    return result


_embedded_thread: threading.Thread | None = None
_embedded_stop = threading.Event()
_embedded_wake = threading.Event()


def wake_embedded_worker() -> None:
    """Ask the in-process worker to run its next tick now instead of waiting for the poll."""
    _embedded_wake.set()


def _embedded_loop(interval: int) -> None:
    logger.info("RINGO Apify worker running inside the API; deployment execution latch=%s", settings.apify_execution_master_switch)
    while not _embedded_stop.is_set():
        try:
            run_worker_once()
        except Exception:
            logger.exception("Unhandled RINGO Apify embedded worker tick failure")
        _embedded_wake.wait(interval)
        _embedded_wake.clear()


def start_embedded_worker() -> bool:
    """Start the worker thread in this process when configured. Every execution gate still applies."""
    global _embedded_thread
    if not settings.apify_worker_in_api or not settings.apify_api_token:
        return False
    if _embedded_thread is not None and _embedded_thread.is_alive():
        return True
    interval = max(5, min(int(settings.apify_worker_poll_seconds or 10), 60))
    _embedded_stop.clear()
    _embedded_thread = threading.Thread(target=_embedded_loop, args=(interval,), name="ringo-apify", daemon=True)
    _embedded_thread.start()
    return True


def stop_embedded_worker() -> None:
    _embedded_stop.set()
    _embedded_wake.set()


def run_worker_forever(poll_seconds: int | None = None) -> None:
    interval = max(5, min(int(poll_seconds or settings.apify_worker_poll_seconds), 60))
    logger.info("RINGO Apify worker started; deployment execution latch=%s", settings.apify_execution_master_switch)
    while True:
        try:
            run_worker_once()
        except Exception:
            logger.exception("Unhandled RINGO Apify worker tick failure")
        time.sleep(interval)
