"""Runtime settings overlay: read secrets and config from the app_settings table.

The Settings class in config.py loads from env vars. This module provides
functions to overlay DB-backed values on top, so that API keys and config
values can be managed through the database instead of only env vars.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import AppSetting
from app.core.config import settings


# Mapping of DB key → Settings attribute name.
# This defines which env-var-style keys are manageable through the DB.
SETTING_KEYS: dict[str, dict[str, Any]] = {
    # --- API keys for providers ---
    "GEOAPIFY_API_KEY": {
        "attr": "geoapify_api_key",
        "secret": True,
        "description": "Geoapify places and geocoding API key",
    },
    "FOURSQUARE_API_KEY": {
        "attr": "foursquare_api_key",
        "secret": True,
        "description": "Foursquare Places API key",
    },
    "GETPROSPECT_API_KEY": {
        "attr": "getprospect_api_key",
        "secret": True,
        "description": "GetProspect people search API key",
    },
    "APIFY_API_TOKEN": {
        "attr": "apify_api_token",
        "secret": True,
        "description": "Apify API token",
    },
    "HUNTER_API_KEY": {
        "attr": "hunter_api_key",
        "secret": True,
        "description": "Hunter.io email finder API key",
    },
    "PROSPEO_API_KEY": {
        "attr": "prospeo_api_key",
        "secret": True,
        "description": "Prospeo email finder API key",
    },
    "FINDYMAIL_API_KEY": {
        "attr": "findymail_api_key",
        "secret": True,
        "description": "Findymail email finder API key",
    },
    "APOLLO_API_KEY": {
        "attr": "apollo_api_key",
        "secret": True,
        "description": "Apollo.io enrichment API key",
    },
    "SNOV_CLIENT_ID": {
        "attr": "snov_client_id",
        "secret": True,
        "description": "Snov.io client ID",
    },
    "SNOV_CLIENT_SECRET": {
        "attr": "snov_client_secret",
        "secret": True,
        "description": "Snov.io client secret",
    },
    "DROPCONTACT_API_KEY": {
        "attr": "dropcontact_api_key",
        "secret": True,
        "description": "Dropcontact enrichment API key",
    },
    "PAGESPEED_API_KEY": {
        "attr": "pagespeed_api_key",
        "secret": True,
        "description": "Google PageSpeed Insights API key (optional)",
    },
    # --- AI provider keys ---
    "GROQ_API_KEY": {
        "attr": "groq_api_key",
        "secret": True,
        "description": "Groq API key for free AI lead analysis",
    },
    "GEMINI_API_KEY": {
        "attr": "gemini_api_key",
        "secret": True,
        "description": "Google Gemini API key for free AI lead analysis",
    },
    "OPENROUTER_API_KEY": {
        "attr": "openrouter_api_key",
        "secret": True,
        "description": "OpenRouter API key (free models available)",
    },
    "OLLAMA_BASE_URL": {
        "attr": "ollama_base_url",
        "secret": False,
        "description": "Local Ollama server base URL",
    },
    # --- Config values (non-secret) ---
    "EMAIL_FINDER_PROVIDER_ORDER": {
        "attr": "email_finder_provider_order",
        "secret": False,
        "description": "Order of email finder providers (comma-separated)",
    },
    "AI_MODELS": {
        "attr": "ai_models",
        "secret": False,
        "description": "AI models to try, in order (provider:model format)",
    },
    "FRONTEND_ORIGINS": {
        "attr": "frontend_origins",
        "secret": False,
        "description": "Allowed CORS origins for the API (comma-separated)",
    },
    "OSM_USER_AGENT": {
        "attr": "osm_user_agent",
        "secret": False,
        "description": "User agent for OpenStreetMap requests",
    },
}


def _mask(value: str) -> str:
    """Mask a secret value for display."""
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}...{value[-4:]}"


def get_db_settings(db: Session) -> dict[str, str]:
    """Read all app_settings rows from the DB and return key → value."""
    rows = db.execute(select(AppSetting)).scalars().all()
    return {row.key: row.value for row in rows}


def apply_db_settings(db: Session) -> None:
    """Overlay DB-backed values onto the Settings object.

    DB values take precedence over env-var values. Called once at startup
    and after any settings update.
    """
    db_vals = get_db_settings(db)
    for key, meta in SETTING_KEYS.items():
        if key in db_vals and db_vals[key]:
            setattr(settings, meta["attr"], db_vals[key])


def get_setting_descriptors() -> list[dict]:
    """Return metadata for all manageable settings (without actual values)."""
    descriptors = []
    for key, meta in SETTING_KEYS.items():
        descriptors.append({
            "key": key,
            "attribute": meta["attr"],
            "is_secret": meta["secret"],
            "description": meta["description"],
            "env_var": key,
        })
    return descriptors


def get_setting_value(db: Session, key: str) -> tuple[str | None, bool]:
    """Get a single setting value from DB. Returns (value, is_secret)."""
    if key not in SETTING_KEYS:
        return None, False
    meta = SETTING_KEYS[key]
    row = db.get(AppSetting, key)
    if row is None:
        return "", meta["secret"]
    return row.value, meta["secret"]


def upsert_setting(db: Session, key: str, value: str) -> None:
    """Create or update a setting in the DB."""
    if key not in SETTING_KEYS:
        raise ValueError(f"Unknown setting key: {key}")
    meta = SETTING_KEYS[key]
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(
            key=key,
            value=value,
            is_secret=meta["secret"],
            description=meta["description"],
        )
        db.add(row)
    else:
        row.value = value
    db.commit()


def list_settings_for_api(db: Session) -> list[dict]:
    """Return all settings with masked values for the API response."""
    result = []
    for key, meta in SETTING_KEYS.items():
        row = db.get(AppSetting, key)
        env_value = getattr(settings, meta["attr"], "")
        if row is not None:
            db_value = row.value
            display_value = _mask(db_value) if meta["secret"] else db_value
            source = "database"
            is_set = bool(db_value)
        else:
            # Fall back to env var value if not in DB
            display_value = _mask(env_value) if meta["secret"] else env_value
            source = "environment"
            is_set = bool(env_value)

        result.append({
            "key": key,
            "attribute": meta["attr"],
            "is_secret": meta["secret"],
            "description": meta["description"],
            "env_var": key,
            "value": display_value,
            "source": source,
            "is_set": is_set,
        })
    return result
