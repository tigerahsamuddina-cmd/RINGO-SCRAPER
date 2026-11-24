from __future__ import annotations

import time
import httpx

from app.core.config import settings
from app.services.providers.base import DiscoveryResult
from app.services.normalization import normalize_company

HVAC_QUERIES = (
    "hvac", "heating and air conditioning", "air conditioning contractor",
    "heating contractor", "mechanical contractor",
)
ROOFING_QUERIES = (
    "roofing contractor", "roofer", "commercial roofing",
    "residential roofing", "roof repair",
)
HOME_SERVICES_QUERIES = (
    "home services", "home improvement contractor", "home repair contractor",
    "handyman service", "general contractor",
)
CONSTRUCTION_QUERIES = (
    "construction company", "general contractor", "building contractor",
    "commercial contractor", "residential contractor",
)

INDUSTRY_QUERY_GROUPS = {
    **{label: HVAC_QUERIES for label in (
        "hvac", "hvac service", "hvac services", "hvac contractor", "hvac contractors",
        "commercial hvac", "residential hvac", "commercial hvac contractor",
        "commercial hvac contractors", "residential hvac contractor",
        "residential hvac contractors", "heating", "heating contractor",
        "heating contractors", "heating and air conditioning", "air conditioning",
        "air conditioning contractor", "air conditioning contractors",
        "mechanical contractor", "mechanical contractors", "ventilation contractor",
        "ventilation contractors"
    )},
    **{label: ROOFING_QUERIES for label in (
        "roofing", "roofing contractor", "roofing contractors", "roofer", "roofers",
        "commercial roofing", "residential roofing", "commercial roofing contractor",
        "residential roofing contractor", "metal roofing", "roof repair",
        "roof installation", "roofing services"
    )},
    **{label: HOME_SERVICES_QUERIES for label in (
        "home services", "home service", "home repair", "home improvement"
    )},
    **{label: CONSTRUCTION_QUERIES for label in (
        "construction", "construction company", "construction companies",
        "general contractor", "general contractors", "building contractor",
        "building contractors"
    )},
}


class FoursquareAuthenticationError(RuntimeError):
    """Foursquare rejected the configured Places service credential."""


class FoursquareTransientError(RuntimeError):
    """Foursquare remained unavailable after bounded transient retries."""


class FoursquareProvider:
    name = "Foursquare Places"
    endpoint = "https://places-api.foursquare.com/places/search"
    api_version = "2025-06-17"
    max_attempts = 3
    retryable_status_codes = {408, 429, 500, 502, 503, 504}

    @classmethod
    def _query_terms(cls, industry: str) -> tuple[str, ...]:
        normalized = str(industry or "").casefold().strip()
        return INDUSTRY_QUERY_GROUPS.get(normalized, (str(industry or "").strip(),))

    @classmethod
    def supports_industry(cls, industry: str) -> bool:
        return bool(str(industry or "").strip())

    @classmethod
    def industry_search_key(cls, industry: str):
        return cls._query_terms(industry)

    def _request(self, client, params):
        for attempt in range(self.max_attempts):
            try:
                response = client.get(self.endpoint, params=params)

                if response.status_code in {401, 403}:
                    raise FoursquareAuthenticationError(
                        f"Foursquare Places rejected FOURSQUARE_API_KEY (HTTP {response.status_code}). "
                        "Use a valid Foursquare Places Service API Key."
                    )

                if response.status_code in self.retryable_status_codes and attempt < self.max_attempts - 1:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except (TypeError, ValueError):
                        delay = 2 ** attempt
                    time.sleep(min(max(delay, 0), 5))
                    continue

                response.raise_for_status()
                return response.json()

            except FoursquareAuthenticationError:
                raise
            except httpx.TransportError as exc:
                if attempt < self.max_attempts - 1:
                    time.sleep(min(2 ** attempt, 4))
                    continue
                raise FoursquareTransientError(
                    f"Foursquare Places connection failed after retries ({type(exc).__name__})."
                ) from None
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status in self.retryable_status_codes:
                    raise FoursquareTransientError(
                        f"Foursquare Places returned HTTP {status} after retries."
                    ) from None
                raise RuntimeError(f"Foursquare Places returned HTTP {status}.") from None

        raise FoursquareTransientError("Foursquare Places request failed after retries.")

    def search(self, industry: str, location: str, limit: int) -> list[DiscoveryResult]:
        self.last_warning = None
        if not settings.foursquare_api_key:
            return []
        requested = min(max(int(limit), 1), 1000)
        headers = {
            "Authorization": f"Bearer {settings.foursquare_api_key}",
            "X-Places-Api-Version": self.api_version,
            "Accept": "application/json",
        }
        results: list[DiscoveryResult] = []
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        errors: list[str] = []
        with httpx.Client(timeout=settings.provider_timeout_seconds, headers=headers) as client:
            for query in self._query_terms(industry):
                remaining = requested - len(results)
                if remaining <= 0:
                    break
                params = {
                    "query": query,
                    "near": location,
                    "limit": min(remaining, 50),
                    "fields": "fsq_place_id,name,categories,location,latitude,longitude,tel,email,website",
                    "tel_format": "E164",
                    "sort": "RELEVANCE",
                }
                try:
                    payload = self._request(client, params)
                except (FoursquareAuthenticationError, FoursquareTransientError):
                    raise
                except RuntimeError as exc:
                    errors.append(f"{query}: {exc}")
                    continue
                for item in payload.get("results", []):
                    loc = item.get("location") or {}
                    categories = item.get("categories") or []
                    category_names = [str(c.get("name", "")) for c in categories if isinstance(c, dict)]
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    fsq_id = str(item.get("fsq_place_id") or "").strip()
                    address = ", ".join(filter(None, [
                        loc.get("address"), loc.get("locality"), loc.get("region"), loc.get("postcode")
                    ]))
                    key = f"id:{fsq_id}" if fsq_id else f"name:{normalize_company(name)}|{address.casefold()}"
                    if (fsq_id and fsq_id in seen_ids) or key in seen_names:
                        continue
                    if fsq_id:
                        seen_ids.add(fsq_id)
                    seen_names.add(key)
                    results.append(DiscoveryResult(
                        company_name=name,
                        website=item.get("website"),
                        industry=category_names[0] if category_names else industry,
                        address=address or None,
                        city=loc.get("locality"),
                        region=loc.get("region"),
                        country=loc.get("country"),
                        phones=[item["tel"]] if item.get("tel") else [],
                        emails=[item["email"]] if item.get("email") else [],
                        source_name=self.name,
                        source_url=f"https://foursquare.com/places/{fsq_id}" if fsq_id else None,
                        latitude=item.get("latitude"),
                        longitude=item.get("longitude"),
                        industry_match=True,
                        location_match=bool(loc.get("locality") or loc.get("address")),
                    ))
                    if len(results) >= requested:
                        break
        if errors:
            self.last_warning = f"{len(errors)} Foursquare search variant(s) failed: " + "; ".join(errors[:3])
        if not results and errors:
            raise RuntimeError(self.last_warning)
        return results
