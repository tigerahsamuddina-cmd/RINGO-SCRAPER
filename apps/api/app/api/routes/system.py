from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models import EmailFinderLookup
from importlib.util import find_spec
from app.core.config import settings
from app.services.ai import AIUnavailableError, ai_available, ai_status, draft_campaign
from app.schemas.entities import AICampaignDraftRequest
from app.services.auth import get_current_user
from app.services.providers.apify import ApifyProvider, ApifyProviderError
from app.services.email_finder import PROVIDER_LABELS, configured_email_provider_names, configured_provider_slugs

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"status": "ok", "service": settings.app_name, "version": settings.app_version}


def _provider_catalog():
    """Capability registry for current and planned integrations.

    A provider is only marked implemented when RINGO has a working adapter.
    Credentials alone never imply that an integration can run.
    """
    duckdb_ready = find_spec("duckdb") is not None
    return [
        {
            "name": "OpenStreetMap / Overpass",
            "category": "Company discovery",
            "description": "Open geographic business discovery using OSM data and Overpass queries.",
            "configured": True,
            "implemented": True,
            "status": "ready",
            "pricing": "Free/open data; public endpoints have strict usage limits.",
            "credential_env": None,
            "capabilities": ["Company discovery", "Business location", "Public phone and website"],
            "setup_url": "https://www.openstreetmap.org/",
        },
        {
            "name": "Overture Maps Places",
            "category": "Company discovery",
            "description": "Open global places dataset queried through the local DuckDB adapter.",
            "configured": duckdb_ready,
            "implemented": True,
            "status": "ready" if duckdb_ready else "dependency_missing",
            "pricing": "Open dataset; infrastructure and query costs may apply.",
            "credential_env": None,
            "capabilities": ["Company discovery", "Business location"],
            "setup_url": "https://overturemaps.org/",
        },
        {
            "name": "Geoapify",
            "category": "Company discovery",
            "description": "Places and geocoding discovery with bounded geographic pagination.",
            "configured": bool(settings.geoapify_api_key),
            "implemented": True,
            "status": "ready" if settings.geoapify_api_key else "needs_credentials",
            "pricing": "Free tier available; daily quotas and paid usage may apply.",
            "credential_env": "GEOAPIFY_API_KEY",
            "capabilities": ["Company discovery", "Geocoding", "Location boundaries"],
            "setup_url": "https://myprojects.geoapify.com/",
        },
        {
            "name": "Foursquare Places",
            "category": "Company discovery",
            "description": "Business and place discovery through the current Places API.",
            "configured": bool(settings.foursquare_api_key),
            "implemented": True,
            "status": "ready" if settings.foursquare_api_key else "needs_credentials",
            "pricing": "Usage-limited free access; check current plan and billing.",
            "credential_env": "FOURSQUARE_API_KEY",
            "capabilities": ["Company discovery", "Business category", "Public contact fields"],
            "setup_url": "https://foursquare.com/developers/",
        },
        {
            "name": "GetProspect People Search",
            "category": "Decision-maker discovery",
            "description": "Professional people search with company-domain matching and title filters.",
            "configured": bool(settings.getprospect_api_key),
            "implemented": True,
            "status": "ready" if settings.getprospect_api_key else "needs_credentials",
            "pricing": "Credit-based; usage depends on account plan.",
            "credential_env": "GETPROSPECT_API_KEY",
            "capabilities": ["People search", "Job titles", "Company matching", "Profile URLs"],
            "setup_url": "https://getprospect.com/",
        },
        {
            "name": "RINGO Website Intelligence",
            "category": "Website intelligence",
            "description": "RINGO's bounded public-site enrichment for company contact and leadership evidence.",
            "configured": bool(settings.website_enrichment_enabled),
            "implemented": True,
            "status": "ready" if settings.website_enrichment_enabled else "disabled",
            "pricing": "Included in RINGO; uses network and compute resources.",
            "credential_env": None,
            "capabilities": ["Public website pages", "Business email and phone", "Structured data", "Source evidence"],
            "setup_url": None,
        },
        {
            "name": "Wikidata",
            "category": "Free public firmographics",
            "description": "Public knowledge graph lookup for explicitly published employee counts, revenue, founding dates and official website identity.",
            "configured": bool(settings.open_data_enrichment_enabled),
            "implemented": True,
            "status": "ready" if settings.open_data_enrichment_enabled else "disabled",
            "pricing": "Free public data; fair-use throttling and a 30-day RINGO cache apply.",
            "credential_env": None,
            "capabilities": ["Published employee count", "Published revenue", "Founding year", "Company identity"],
            "setup_url": "https://www.wikidata.org/",
        },
        {
            "name": "SEC EDGAR",
            "category": "Free public firmographics",
            "description": "Official public issuer filings and XBRL facts. Exact issuer-name matches only; employee figures and revenue are taken from reported filings.",
            "configured": bool(settings.open_data_enrichment_enabled),
            "implemented": True,
            "status": "ready" if settings.open_data_enrichment_enabled else "disabled",
            "pricing": "Free public API; 10 requests/second maximum, declared User-Agent and RINGO cache.",
            "credential_env": None,
            "capabilities": ["Reported employee count", "Reported annual revenue", "SEC filing evidence", "Public-company verification"],
            "setup_url": "https://www.sec.gov/edgar/search/",
        },
        {
            "name": "GLEIF LEI",
            "category": "Free public company verification",
            "description": "Global public legal-entity register for exact legal-name and jurisdiction matches, LEI and registered address evidence.",
            "configured": bool(settings.open_data_enrichment_enabled),
            "implemented": True,
            "status": "ready" if settings.open_data_enrichment_enabled else "disabled",
            "pricing": "Free CC0 public data; requests are throttled and cached.",
            "credential_env": None,
            "capabilities": ["Legal entity verification", "LEI", "Registered address", "Entity status"],
            "setup_url": "https://www.gleif.org/en/lei-data/gleif-api/",
        },
        {
            "name": "USAspending.gov",
            "category": "Free public company verification",
            "description": "U.S. federal award-recipient lookup for exact name matches, UEI/DUNS and trailing-12-month federal contract award amount. It does not infer headcount.",
            "configured": bool(settings.open_data_enrichment_enabled),
            "implemented": True,
            "status": "ready" if settings.open_data_enrichment_enabled else "disabled",
            "pricing": "Free public API; no API key or paid credits required.",
            "credential_env": None,
            "capabilities": ["Federal award-recipient verification", "UEI/DUNS", "Federal contract award amount"],
            "setup_url": "https://www.usaspending.gov/",
        },
        {
            "name": "Apify Actors",
            "category": "Scraping Actors",
            "description": "Read-only account diagnostics, monthly usage limits, public Store browsing, campaign Actor shortlists and input preparation are implemented. Actor execution and run approvals remain disabled.",
            "configured": bool(settings.apify_api_token),
            "implemented": True,
            "status": "ready" if settings.apify_api_token else "public_catalog_only",
            "execution_enabled": False,
            "pricing": "Public catalog browsing does not start Actors; Actor runs may incur usage charges.",
            "credential_env": "APIFY_API_TOKEN",
            "capabilities": ["Account connection test", "Read monthly account usage and limits", "Browse public Actor Store", "Inspect Actor input schemas", "Stage campaign Actor settings", "Filter by pricing model"],
            "setup_url": "https://console.apify.com/",
        },
        {
            "name": "Hunter.io",
            "category": "Email discovery",
            "description": "Person-specific Email Finder and bounded domain search. Available as an individually selected provider.",
            "configured": bool(settings.hunter_api_key),
            "implemented": True,
            "status": "ready" if settings.hunter_api_key else "needs_credentials",
            "pricing": "Credit-based; RINGO skips the provider when Hunter reports a usage limit.",
            "credential_env": "HUNTER_API_KEY",
            "capabilities": ["Person-specific email finder", "Domain search", "Email verification", "Source evidence"],
            "setup_url": "https://hunter.io/",
        },
        {
            "name": "Prospeo",
            "category": "Email discovery",
            "description": "Person enrichment using full name, company website and optional LinkedIn profile. RINGO does not request mobiles.",
            "configured": bool(settings.prospeo_api_key),
            "implemented": True,
            "status": "ready" if settings.prospeo_api_key else "needs_credentials",
            "pricing": "Credit-based; email enrichment is generally charged when an email is returned. No mobile reveal is requested.",
            "credential_env": "PROSPEO_API_KEY",
            "capabilities": ["Person-specific email finder", "Email verification", "Company-domain matching"],
            "setup_url": "https://prospeo.io/",
        },
        {
            "name": "Findymail",
            "category": "Email discovery",
            "description": "Name-and-domain email finder. RINGO uses the email-only endpoint and skips credit-exhausted or paused accounts.",
            "configured": bool(settings.findymail_api_key),
            "implemented": True,
            "status": "ready" if settings.findymail_api_key else "needs_credentials",
            "pricing": "Credit-based or usage-based depending on account plan; finder calls request email only.",
            "credential_env": "FINDYMAIL_API_KEY",
            "capabilities": ["Person-specific email finder", "Verified email discovery", "Company-domain matching"],
            "setup_url": "https://www.findymail.com/",
        },
        {
            "name": "Dropcontact",
            "category": "Email discovery",
            "description": "Business contact enrichment by name, company website and optional LinkedIn profile. Asynchronous results are resumed from cache.",
            "configured": bool(settings.dropcontact_api_key),
            "implemented": True,
            "status": "ready" if settings.dropcontact_api_key else "needs_credentials",
            "pricing": "Credit-based; RINGO only stores the email result and does not use phone fields.",
            "credential_env": "DROPCONTACT_API_KEY",
            "capabilities": ["Person-specific email finder", "Email qualification", "Company-domain matching"],
            "setup_url": "https://www.dropcontact.com/",
        },
        {
            "name": "Snov.io",
            "category": "Email discovery",
            "description": "Name-and-domain email finder using Snov.io's asynchronous task API. RINGO resumes pending tasks before submitting duplicates.",
            "configured": bool(settings.snov_client_id and settings.snov_client_secret),
            "implemented": True,
            "status": "ready" if settings.snov_client_id and settings.snov_client_secret else "needs_credentials",
            "pricing": "Credit-based; plan eligibility for API access depends on the Snov.io account.",
            "credential_env": "SNOV_CLIENT_ID + SNOV_CLIENT_SECRET",
            "capabilities": ["Person-specific email finder", "SMTP status", "Company-domain matching"],
            "setup_url": "https://snov.io/",
        },
        {
            "name": "Apollo",
            "category": "Email discovery",
            "description": "Name-and-company-domain people enrichment. Phone and personal-email reveal are disabled; placed after lower-cost sources by default.",
            "configured": bool(settings.apollo_api_key),
            "implemented": True,
            "status": "ready" if settings.apollo_api_key else "needs_credentials",
            "pricing": "Potentially 1–9 enrichment credits per matched person depending on returned data; RINGO does not request phone numbers.",
            "credential_env": "APOLLO_API_KEY",
            "capabilities": ["Person-specific email finder", "Email status", "Company-domain matching"],
            "setup_url": "https://www.apollo.io/",
        },
        {
            "name": "People Data Labs",
            "category": "Decision-maker discovery",
            "description": "Selectable Person Search for current employees matched by company website and job title. RINGO requests names, titles, employer domain, LinkedIn and location only; no email or phone fields.",
            "configured": bool(settings.peopledatalabs_api_key),
            "implemented": True,
            "status": "ready" if settings.peopledatalabs_api_key else "needs_credentials",
            "pricing": "Free plan includes up to 100 monthly profile credits; one credit per returned profile. RINGO limits one action to 8 companies and 3 profiles per company.",
            "credential_env": "PEOPLEDATALABS_API_KEY",
            "capabilities": ["Person Search", "Current job title", "Company-domain matching", "LinkedIn profile", "Work location"],
            "setup_url": "https://www.peopledatalabs.com/",
        },
        {
            "name": "ZoomInfo",
            "category": "Decision-maker discovery",
            "description": "Enterprise data platform candidate; integration requires contract and licensing approval.",
            "configured": False,
            "implemented": False,
            "status": "planned_review",
            "pricing": "Enterprise / sales-led; not a free integration.",
            "credential_env": None,
            "capabilities": ["Company intelligence", "Contact intelligence"],
            "setup_url": "https://www.zoominfo.com/",
        },
        {
            "name": "AI Lead Analysis (free tier)",
            "category": "AI qualification",
            "description": "Free Groq / Gemini models verify industry fit and write a summary, fit reason and cold-email opening line for each lead.",
            "configured": ai_available(),
            "implemented": True,
            "status": "ready" if ai_available() else "needs_credentials",
            "pricing": "Free tiers (rate limited). Unchanged leads are cached and never re-sent.",
            "credential_env": "GROQ_API_KEY or GEMINI_API_KEY",
            "capabilities": ["Industry verification", "Company summary", "Fit reason", "Cold-email icebreaker"],
            "setup_url": "https://console.groq.com/keys",
        },
    ]


@router.get("/providers", dependencies=[Depends(get_current_user)])
def providers():
    catalog = _provider_catalog()
    return {
        "providers": catalog,
        "email_finder_order": configured_email_provider_names(),
        "summary": {
            "total": len(catalog),
            "implemented": sum(1 for item in catalog if item["implemented"]),
            "ready": sum(1 for item in catalog if item["status"] == "ready"),
            "planned": sum(1 for item in catalog if not item["implemented"]),
        },
        "note": "Free public-company enrichment uses Wikidata, SEC EDGAR, GLEIF and USAspending.gov. These sources are complementary and do not cover every private business. Provider usage policies are respected and results are cached; values are never fabricated. Configured means credentials or local dependencies are available. Planned integrations are catalog entries only; they cannot run until a reviewed adapter is implemented. RINGO never exposes credential values to the frontend.",
    }



@router.get("/provider-activity", dependencies=[Depends(get_current_user)])
def provider_activity(
    days: int = Query(default=30, ge=1, le=365),
    db: Session = Depends(get_db),
):
    """Return privacy-minimised usage observations from user-initiated email lookups."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.execute(
        select(
            EmailFinderLookup.provider.label("provider"),
            func.count(EmailFinderLookup.id).label("lookups"),
            func.sum(case((EmailFinderLookup.cached.is_(True), 1), else_=0)).label("cache_hits"),
            func.sum(case((EmailFinderLookup.cached.is_(False), 1), else_=0)).label("api_calls"),
            func.sum(case((EmailFinderLookup.outcome == "found", 1), else_=0)).label("found"),
            func.sum(case((
                EmailFinderLookup.outcome.in_(("not_found", "rejected", "exhausted")),
                1,
            ), else_=0)).label("no_match"),
            func.sum(case((EmailFinderLookup.outcome == "pending", 1), else_=0)).label("pending"),
            func.sum(case((EmailFinderLookup.outcome == "error", 1), else_=0)).label("errors"),
            func.sum(case((
                EmailFinderLookup.outcome != "pending",
                EmailFinderLookup.estimated_credits,
            ), else_=0)).label("estimated_credits"),
            func.sum(case((
                EmailFinderLookup.outcome != "pending",
                EmailFinderLookup.estimated_credits_max,
            ), else_=0)).label("estimated_credits_max"),
            func.sum(case((EmailFinderLookup.outcome == "pending", 1), else_=0)).label(
                "pending_credit_lookups"
            ),
            func.max(EmailFinderLookup.created_at).label("last_used_at"),
        )
        .where(EmailFinderLookup.created_at >= since)
        .group_by(EmailFinderLookup.provider)
    ).all()

    aggregates = {str(row.provider): row for row in rows}
    configured = set(configured_provider_slugs())
    providers = []
    for slug, label in PROVIDER_LABELS.items():
        row = aggregates.get(slug)
        providers.append({
            "slug": slug,
            "name": label,
            "configured": slug in configured,
            "connection_status": "credentials_present" if slug in configured else "not_configured",
            "lookups": int(row.lookups or 0) if row else 0,
            "api_calls": int(row.api_calls or 0) if row else 0,
            "found": int(row.found or 0) if row else 0,
            "no_match": int(row.no_match or 0) if row else 0,
            "pending": int(row.pending or 0) if row else 0,
            "errors": int(row.errors or 0) if row else 0,
            "cache_hits": int(row.cache_hits or 0) if row else 0,
            "estimated_credits": int(row.estimated_credits or 0) if row else 0,
            "estimated_credits_max": int(row.estimated_credits_max or 0) if row else 0,
            "pending_credit_lookups": int(row.pending_credit_lookups or 0) if row else 0,
            "last_used_at": row.last_used_at.isoformat() if row and hasattr(row.last_used_at, "isoformat") else (
                row.last_used_at if row else None
            ),
        })

    recent_rows = db.scalars(
        select(EmailFinderLookup)
        .where(EmailFinderLookup.created_at >= since)
        .order_by(EmailFinderLookup.created_at.desc(), EmailFinderLookup.id.desc())
        .limit(25)
    ).all()
    recent = [{
        "provider": item.provider,
        "provider_name": PROVIDER_LABELS.get(item.provider, item.provider),
        "domain": item.domain,
        "outcome": item.outcome,
        "cached": bool(item.cached),
        "estimated_credits": None if item.outcome == "pending" else int(item.estimated_credits or 0),
        "estimated_credits_max": None if item.outcome == "pending" else int(item.estimated_credits_max or 0),
        "duration_ms": int(item.duration_ms or 0),
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item in recent_rows]

    totals = {
        key: sum(item[key] for item in providers)
        for key in (
            "lookups", "api_calls", "found", "no_match", "pending",
            "errors", "cache_hits", "estimated_credits", "estimated_credits_max",
            "pending_credit_lookups",
        )
    }
    return {
        "period_days": days,
        "since": since.isoformat(),
        "totals": totals,
        "providers": providers,
        "recent": recent,
        "note": (
            "RINGO records only lookups initiated from this workspace. Credit figures are adapter estimates, "
            "not vendor billing statements or live balances. Pending asynchronous lookups are excluded from credit "
            "totals and shown as unknown until a final provider result is returned; this does not mean zero credits. "
            "Pending counts are recorded attempts, not deduplicated open tasks. Cached results are separated from "
            "provider API calls. Check each provider's own dashboard for authoritative usage and remaining credits. "
            "Credentials present means the required variables exist; it does not prove that a live API request has succeeded."
        ),
    }


@router.post("/integrations/apify/connection", dependencies=[Depends(get_current_user)])
def test_apify_connection():
    """Verify the configured Apify token without starting an Actor or incurring run usage."""
    try:
        account = ApifyProvider().account_info()
    except ApifyProviderError as exc:
        status_code = 503 if exc.status_code is None else (
            401 if exc.status_code == 401 else 502
        )
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"connected": True, **account, "actor_execution_enabled": False}



@router.get("/integrations/apify/store", dependencies=[Depends(get_current_user)])
def search_apify_store(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=20, ge=1, le=25),
    sort_by: str = Query(default="popularity"),
    free_only: bool = Query(default=False),
):
    """Browse public Store metadata only; this endpoint cannot start an Actor run."""
    allowed_sorts = {"relevance", "popularity", "newest", "lastUpdate"}
    if sort_by not in allowed_sorts:
        raise HTTPException(status_code=422, detail="Unsupported Apify Store sort option.")
    try:
        result = ApifyProvider().store_search(
            search=search,
            limit=limit,
            sort_by=sort_by,
            free_only=free_only,
        )
    except ApifyProviderError as exc:
        status_code = 503 if exc.status_code is None else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {
        "source": "Apify Store",
        **result,
        "actor_execution_enabled": False,
        "notice": "Catalog browsing only. Selecting or shortlisting an Actor does not execute it or incur Actor run charges.",
    }



@router.get("/integrations/apify/usage", dependencies=[Depends(get_current_user)])
def get_apify_account_usage():
    """Read account-wide Apify usage and limits. Does not update any billing preferences."""
    try:
        usage = ApifyProvider().account_limits()
    except ApifyProviderError as exc:
        status_code = 503 if exc.status_code is None else (
            exc.status_code if exc.status_code in {401, 403, 429} else 502
        )
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    return {
        "source": "Apify account limits",
        **usage,
        "account_wide": True,
        "actor_execution_enabled": False,
        "notice": (
            "Read-only account-wide Apify usage. It includes activity outside RINGO and does not "
            "change your Apify billing limits or enable Actor execution."
        ),
    }


@router.get("/ai/status", dependencies=[Depends(get_current_user)])
def ai_status_route():
    """Which free AI models are configured and whether any are rate limited."""

    return ai_status()


@router.post("/ai/campaign-draft", dependencies=[Depends(get_current_user)])
def ai_campaign_draft(payload: AICampaignDraftRequest):
    """Turn a plain-English request into a campaign draft. Nothing is saved."""

    if not ai_available():
        raise HTTPException(
            status_code=503,
            detail="AI is not configured. Add a free GROQ_API_KEY or GEMINI_API_KEY to the API environment variables.",
        )
    try:
        draft, model = draft_campaign(payload.prompt)
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail="RINGO AI couldn't draft that campaign right now. Try rephrasing, or fill in the form manually.",
        ) from exc
    return {"draft": draft, "model": model}
