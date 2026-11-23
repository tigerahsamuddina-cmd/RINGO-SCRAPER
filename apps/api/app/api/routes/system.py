from fastapi import APIRouter, Depends, HTTPException, Query
from importlib.util import find_spec
from app.core.config import settings
from app.services.auth import get_current_user
from app.services.providers.apify import ApifyProvider, ApifyProviderError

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
            "description": "Live domain search adapter with bounded results, cached responses, confidence and verification metadata, and source URLs.",
            "configured": bool(settings.hunter_api_key),
            "implemented": True,
            "status": "ready" if settings.hunter_api_key else "needs_credentials",
            "pricing": "Domain Search may use 1 credit per 1–10 emails returned; RINGO caches results for the configured TTL.",
            "credential_env": "HUNTER_API_KEY",
            "capabilities": ["Domain search", "Email discovery", "Email verification"],
            "setup_url": "https://hunter.io/",
        },
        {
            "name": "Apollo",
            "category": "Decision-maker discovery",
            "description": "Potential integration; requires API access and explicit product/data licensing review.",
            "configured": False,
            "implemented": False,
            "status": "planned_review",
            "pricing": "Plan and API access dependent; not assumed free.",
            "credential_env": None,
            "capabilities": ["People search", "Company intelligence"],
            "setup_url": "https://www.apollo.io/",
        },
        {
            "name": "People Data Labs",
            "category": "Decision-maker discovery",
            "description": "Potential person search and enrichment integration; free-tier field restrictions must be tested.",
            "configured": False,
            "implemented": False,
            "status": "planned",
            "pricing": "Limited free access; paid credits and field restrictions may apply.",
            "credential_env": None,
            "capabilities": ["Person search", "Person enrichment", "Company data"],
            "setup_url": "https://www.peopledatalabs.com/",
        },
        {
            "name": "Snov.io",
            "category": "Email discovery",
            "description": "Potential email and prospect discovery integration.",
            "configured": False,
            "implemented": False,
            "status": "planned",
            "pricing": "Limited free plan; credit limits apply.",
            "credential_env": None,
            "capabilities": ["Email search", "Email verification", "Prospect discovery"],
            "setup_url": "https://snov.io/",
        },
        {
            "name": "Prospeo",
            "category": "Email discovery",
            "description": "Potential email finding and verification integration.",
            "configured": False,
            "implemented": False,
            "status": "planned",
            "pricing": "Free credits may be available; verify current plan.",
            "credential_env": None,
            "capabilities": ["Email finding", "Email verification"],
            "setup_url": "https://prospeo.io/",
        },
        {
            "name": "Dropcontact",
            "category": "Email discovery",
            "description": "Potential business contact enrichment integration.",
            "configured": False,
            "implemented": False,
            "status": "planned",
            "pricing": "Trial or paid usage; verify current plan.",
            "credential_env": None,
            "capabilities": ["Business email enrichment", "Contact data cleaning"],
            "setup_url": "https://dropcontact.com/",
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
    ]


@router.get("/providers", dependencies=[Depends(get_current_user)])
def providers():
    catalog = _provider_catalog()
    return {
        "providers": catalog,
        "summary": {
            "total": len(catalog),
            "implemented": sum(1 for item in catalog if item["implemented"]),
            "ready": sum(1 for item in catalog if item["status"] == "ready"),
            "planned": sum(1 for item in catalog if not item["implemented"]),
        },
        "note": "Free public-company enrichment uses Wikidata, SEC EDGAR, GLEIF and USAspending.gov. These sources are complementary and do not cover every private business. Provider usage policies are respected and results are cached; values are never fabricated. Configured means credentials or local dependencies are available. Planned integrations are catalog entries only; they cannot run until a reviewed adapter is implemented. RINGO never exposes credential values to the frontend.",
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
