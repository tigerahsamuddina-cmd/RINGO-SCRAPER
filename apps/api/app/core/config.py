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

    osm_user_agent: str = "RINGO-SCRAPER/0.1 (local business discovery; configure contact email)"
    nominatim_url: str = "https://nominatim.openstreetmap.org/search"
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    provider_timeout_seconds: float = 25.0
    provider_min_interval_seconds: float = 1.1
    website_enrichment_enabled: bool = True
    website_enrichment_max_leads: int = 12
    website_enrichment_timeout_seconds: float = 8.0
    discovery_default_limit: int = 50
    discovery_max_limit: int = 200

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def cors_origins(self) -> list[str]:
        return [item.strip() for item in self.frontend_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
