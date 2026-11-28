from __future__ import annotations

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "RINGO SCRAPER API"
    app_version: str = "0.1.0"
    environment: str = "development"
    database_url: str = "sqlite:///./data/ringo_scraper.db"
    frontend_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    geoapify_api_key: str = ""
    foursquare_api_key: str = ""
    getprospect_api_key: str = ""
    apify_api_token: str = ""
    apify_timeout_seconds: float = 15.0
    # Deployment-level safety latch. Must be explicitly enabled by an operator.
    apify_execution_master_switch: bool = False
    apify_worker_poll_seconds: int = 10
    # Run the Apify worker as a background thread inside the API process, so no
    # second Railway service is needed. It still obeys every execution gate.
    apify_worker_in_api: bool = True
    hunter_api_key: str = ""
    hunter_cache_ttl_days: int = 30
    hunter_timeout_seconds: float = 20.0
    # Person-specific email finder waterfall. Keep secrets in the deployment environment only.
    prospeo_api_key: str = ""
    findymail_api_key: str = ""
    apollo_api_key: str = ""
    snov_client_id: str = ""
    snov_client_secret: str = ""
    dropcontact_api_key: str = ""
    email_finder_provider_order: str = "hunter,prospeo,findymail,dropcontact,snov,apollo"
    email_finder_cache_ttl_days: int = 30
    email_finder_negative_cache_hours: int = 24
    email_finder_timeout_seconds: float = 20.0
    getprospect_cache_ttl_days: int = 30
    peopledatalabs_api_key: str = ""
    peopledatalabs_cache_ttl_days: int = 30
    peopledatalabs_timeout_seconds: float = 20.0

    osm_user_agent: str = "RINGO-SCRAPER/0.1 (local business discovery; configure contact email)"
    nominatim_url: str = "https://nominatim.openstreetmap.org/search"
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    provider_timeout_seconds: float = 25.0
    overpass_request_timeout_seconds: float = 35.0
    provider_min_interval_seconds: float = 1.1
    website_enrichment_enabled: bool = True
    website_enrichment_max_leads: int = 50
    website_enrichment_timeout_seconds: float = 8.0
    website_enrichment_user_agent: str = "Mozilla/5.0 (compatible; RINGO-SCRAPER/1.0)"
    website_enrichment_cache_ttl_days: int = 30
    # Optional key increases Google PageSpeed Insights API request allowance.
    pagespeed_api_key: str = ""
    # Public open-data sources: no subscriptions, paid credits, or API keys.
    open_data_enrichment_enabled: bool = True
    open_data_enrichment_max_leads: int = 50
    open_data_enrichment_cache_ttl_days: int = 30
    discovery_default_limit: int = 50
    discovery_max_limit: int = 1000
    # Free AI lead analysis. Models are tried in order; any provider without
    # a key is skipped. Leave every key blank to disable AI completely.
    ai_enabled: bool = True
    ai_models: str = (
        "groq:openai/gpt-oss-120b,"
        "groq:openai/gpt-oss-20b,"
        "gemini:gemini-3.5-flash-lite"
    )
    groq_api_key: str = ""
    gemini_api_key: str = ""
    openrouter_api_key: str = ""
    ollama_base_url: str = ""
    ai_auto_analyze: bool = True
    ai_batch_size: int = 8
    ai_max_leads_per_run: int = 40
    ai_min_confidence: float = 0.7
    ai_timeout_seconds: float = 60.0
    ai_min_interval_seconds: float = 2.0
    # Approximate free daily request allowance per provider, shown in the
    # dashboard usage meter (provider:requests, comma separated).
    ai_daily_limits: str = "groq:1000,gemini:500,openrouter:50"
    ai_track_usage: bool = True
    # Live web search for buying signals. Tavily works without a key
    # (free, rate-limited); a free key (1,000 searches/month) is more reliable.
    web_search_enabled: bool = True
    tavily_api_key: str = ""
    # Lead import + email outreach. Mailboxes connect over HTTPS APIs (Gmail/Outlook)
    # because Railway's Hobby plan blocks outbound SMTP. All optional.
    public_app_url: str = ""  # e.g. https://app.ringooutbound.com (OAuth callbacks, unsubscribe links)
    ringo_secret_key: str = ""  # encrypts mailbox tokens; any long random string
    # Optional HTTPS -> SMTP/IMAP relay (apps/mail-relay-vercel, a free Vercel function) so
    # SMTP mailboxes such as Hostinger work on hosts that block mail ports (Railway Hobby).
    mail_relay_url: str = ""
    mail_relay_secret: str = ""
    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    microsoft_oauth_client_id: str = ""
    microsoft_oauth_client_secret: str = ""
    # Autopilot meetings: calendars + video (all free tiers). Google reuses the Gmail OAuth client above.
    zoom_oauth_client_id: str = ""
    zoom_oauth_client_secret: str = ""
    zoho_oauth_client_id: str = ""
    zoho_oauth_client_secret: str = ""
    zoho_accounts_url: str = "https://accounts.zoho.com"  # .in / .eu accounts are detected from the sign-in reply
    calcom_webhook_secret: str = ""  # Cal.com -> Settings -> Developer -> Webhooks -> Secret
    autopilot_enabled: bool = True
    reoon_api_key: str = ""  # free email verification (20/day)
    # RINGO CRM (Supabase) sync — manual buttons only. Values live in Railway Variables, never in code.
    crm_supabase_url: str = ""  # https://<project-ref>.supabase.co
    crm_supabase_anon_key: str = ""  # the public "anon" key (safe to use with the secret below)
    crm_sync_secret: str = ""  # long random string; the CRM stores only its hash
    crm_timeout_seconds: float = 60.0
    outreach_worker_enabled: bool = True
    outreach_worker_interval_seconds: float = 20.0
    outreach_reply_check_minutes: float = 10.0
    web_search_timeout_seconds: float = 20.0

    auth_session_ttl_days: int = 7
    auth_cookie_secure: bool = False
    auth_cookie_domain: str = ""
    auth_session_cookie_name: str = "ringo_session"
    auth_csrf_cookie_name: str = "ringo_csrf"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origins(self) -> list[str]:
        return [item.strip() for item in self.frontend_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
