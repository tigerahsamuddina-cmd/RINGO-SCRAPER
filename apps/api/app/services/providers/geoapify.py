from __future__ import annotations

from math import ceil
import time
import httpx

from app.core.config import settings
from app.services.providers.base import DiscoveryResult


# Only map labels to categories that Geoapify actually exposes. Its generic
# "service" category is far too broad for trade discovery and caused long,
# low-quality scans when we filtered unrelated services after retrieval.
GEOAPIFY_CATEGORIES = {
    "electrician": "service.electrician",
    "electrical": "service.electrician",
    "electrical contractor": "service.electrician",
    "electrical contractors": "service.electrician",
    "service.electrician": "service.electrician",
    "it services": "office.it",
    "information technology": "office.it",
}

INDUSTRY_TERMS = {
    "electrician": ("electric", "electrician"),
    "electrical": ("electric", "electrician"),
    "electrical contractor": ("electric", "electrician", "electrical contractor", "electrical contractors"),
    "electrical contractors": ("electric", "electrician", "electrical contractor", "electrical contractors"),
    "service.electrician": ("electric", "electrician", "electrical contractor", "electrical contractors"),
    "it services": ("office.it", "information technology", "computer", "software", "it services", "it support"),
    "information technology": ("office.it", "information technology", "computer", "software", "it services", "it support"),
}

BROAD_PLACE_TYPES = {"country", "state", "county", "region"}

GEOCODE_ENDPOINT = "https://api.geoapify.com/v1/geocode/search"
BOUNDARIES_ENDPOINT = "https://api.geoapify.com/v1/boundaries/consists-of"
PLACES_ENDPOINT = "https://api.geoapify.com/v2/places"

PAGE_SIZE = 100
MIN_PAGE_SIZE = 20
MAX_PAGES_PER_AREA = 4
MAX_ADMIN_SUBDIVISIONS = 100


class GeoapifyProvider:
    """Geoapify discovery using supported categories and bounded pagination."""

    name = "Geoapify"
    geocode_endpoint = GEOCODE_ENDPOINT
    boundaries_endpoint = BOUNDARIES_ENDPOINT
    places_endpoint = PLACES_ENDPOINT

    @classmethod
    def supports_industry(cls, industry: str) -> bool:
        return industry.casefold().strip() in GEOAPIFY_CATEGORIES

    @classmethod
    def industry_search_key(cls, industry: str) -> str:
        return GEOAPIFY_CATEGORIES.get(industry.casefold().strip(), "")

    def _get_json(self, client, endpoint, params):
        endpoint_path = httpx.URL(endpoint).path
        last_error = None
        for attempt in range(3):
            try:
                response = client.get(endpoint, params=params)
                if response.status_code in {500, 502, 503, 504} and attempt < 2:
                    time.sleep(min(2 ** attempt, 4))
                    continue
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                raise RuntimeError(
                    f"Geoapify returned HTTP {exc.response.status_code} from {endpoint_path}"
                ) from None
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RequestError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(min(2 ** attempt, 4))
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    reason = "timed out"
                elif isinstance(exc, httpx.NetworkError):
                    reason = "connection failed"
                else:
                    reason = "request failed"
                raise RuntimeError(
                    f"Geoapify request {reason} at {endpoint_path} after retries ({type(exc).__name__})."
                ) from None
        raise RuntimeError(
            f"Geoapify request failed at {endpoint_path}: {type(last_error).__name__ if last_error else 'unknown error'}"
        )

    def _resolve_areas(self, client, location):
        payload = self._get_json(
            client,
            GEOCODE_ENDPOINT,
            {
                "text": location,
                "format": "json",
                "limit": 1,
                "apiKey": settings.geoapify_api_key,
            },
        )

        results = payload.get("results", [])

        if not results:
            raise RuntimeError(f"Geoapify could not resolve '{location}'")

        place = results[0]
        place_id = place.get("place_id")
        result_type = str(place.get("result_type", "")).lower()

        if not place_id:
            if result_type in BROAD_PLACE_TYPES:
                raise RuntimeError("Broad location has no usable boundary ID")
            return [(location, None, place)]

        if result_type not in BROAD_PLACE_TYPES:
            return [(place.get("name") or location, place_id, place)]

        # Get state/county/administrative subdivisions for broad searches.
        boundary_data = self._get_json(
            client,
            BOUNDARIES_ENDPOINT,
            {
                "id": place_id,
                "boundary": "administrative",
                "sublevel": 1,
                "geometry": "point",
                "apiKey": settings.geoapify_api_key,
            },
        )

        areas = []

        for feature in boundary_data.get("features", []):
            properties = feature.get("properties") or {}
            child_id = properties.get("place_id")

            if child_id:
                areas.append((
                    properties.get("name") or "Administrative area",
                    child_id,
                    properties,
                ))

        if not areas:
            raise RuntimeError(
                "Geoapify returned no administrative subdivisions. "
                "Select a smaller geographic area."
            )

        if len(areas) > MAX_ADMIN_SUBDIVISIONS:
            raise RuntimeError(
                f"Location contains {len(areas)} subdivisions. "
                f"Maximum supported per run is {MAX_ADMIN_SUBDIVISIONS}; "
                "select a smaller region."
            )

        return areas

    def _parse_feature(self, feature, industry, keywords):
        props = feature.get("properties") or {}

        name = next(
            (
                value.strip()
                for value in (
                    props.get("name"),
                    props.get("address_line1"),
                )
                if isinstance(value, str) and value.strip()
            ),
            "",
        )

        if not name:
            return None

        categories = props.get("categories") or []
        raw = (props.get("datasource") or {}).get("raw") or {}

        evidence = " ".join([
            name,
            " ".join(categories),
            str(raw.get("craft", "")),
            str(raw.get("office", "")),
            str(raw.get("shop", "")),
        ]).lower()

        industry_match = any(term in evidence for term in keywords)

        if not industry_match:
            return None

        coords = (
            feature.get("geometry", {}).get("coordinates")
            or [None, None]
        )

        phone = raw.get("phone") or raw.get("contact:phone")
        email = raw.get("email") or raw.get("contact:email")

        latitude = coords[1] if len(coords) > 1 else None
        longitude = coords[0] if len(coords) > 0 else None

        return DiscoveryResult(
            company_name=name,
            website=(
                props.get("website")
                or raw.get("website")
                or raw.get("contact:website")
            ),
            industry=", ".join(categories) if categories else industry,
            address=props.get("formatted"),
            city=props.get("city"),
            region=props.get("state"),
            country=props.get("country"),
            phones=[phone] if phone else [],
            emails=[email] if email else [],
            description=props.get("result_type"),
            source_name=self.name,
            source_url=(props.get("datasource") or {}).get("url"),
            latitude=latitude,
            longitude=longitude,
            industry_match=True,
            location_match=True,
        )

    def search(self, industry, location, limit):
        if not settings.geoapify_api_key:
            return []

        normalized_industry = industry.casefold().strip()
        category = GEOAPIFY_CATEGORIES.get(normalized_industry)
        if not category:
            raise ValueError(
                f"Geoapify has no dedicated Places category for '{industry}'. "
                "Select Foursquare Places or Overture Maps for this trade."
            )

        keywords = INDUSTRY_TERMS[normalized_industry]

        headers = {
            "User-Agent": settings.osm_user_agent,
            "Accept": "application/json",
        }

        results = []
        seen_place_ids = set()

        with httpx.Client(
            timeout=httpx.Timeout(min(settings.provider_timeout_seconds, 12.0)),
            headers=headers,
        ) as client:

            areas = self._resolve_areas(client, location)

            for index, (area_name, place_id, place) in enumerate(areas):
                remaining = limit - len(results)

                if remaining <= 0:
                    break

                # Distribute the lead budget across administrative areas.
                areas_remaining = len(areas) - index
                area_budget = max(1, ceil(remaining / areas_remaining))

                offset = 0
                accepted = 0
                pages_requested = 0
                # Fetch a useful page even when the total run limit is tiny.
                # Filtering one result at a time made broad service categories
                # generate hundreds of sequential requests.
                page_limit = min(
                    PAGE_SIZE,
                    max(MIN_PAGE_SIZE, area_budget * 5),
                )

                while (
                    accepted < area_budget
                    and pages_requested < MAX_PAGES_PER_AREA
                ):
                    if place_id:
                        spatial_filter = f"place:{place_id}"
                    else:
                        lat = float(place["lat"])
                        lon = float(place["lon"])
                        spatial_filter = f"circle:{lon},{lat},18000"

                    page = self._get_json(
                        client,
                        PLACES_ENDPOINT,
                        {
                            "categories": category,
                            "filter": spatial_filter,
                            "limit": page_limit,
                            "offset": offset,
                            "apiKey": settings.geoapify_api_key,
                        },
                    )

                    features = page.get("features", [])
                    pages_requested += 1

                    for feature in features:
                        props = feature.get("properties") or {}
                        source_id = props.get("place_id")

                        if source_id and source_id in seen_place_ids:
                            continue

                        candidate = self._parse_feature(
                            feature,
                            industry,
                            keywords,
                        )

                        if candidate is None:
                            continue

                        if source_id:
                            seen_place_ids.add(source_id)

                        results.append(candidate)
                        accepted += 1

                        if len(results) >= limit or accepted >= area_budget:
                            break

                    if len(features) < page_limit:
                        break

                    offset += len(features)

        return results[:limit]
