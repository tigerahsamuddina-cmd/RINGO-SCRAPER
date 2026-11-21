from __future__ import annotations

import httpx
from app.core.config import settings
from app.services.providers.base import DiscoveryResult


GEOAPIFY_CATEGORIES: dict[str, str] = {
    "hvac": "service",
    "heating and air conditioning": "service",
    "plumbing": "service",
    "plumber": "service",
    "roofing": "service",
    "roofer": "service",
    "electrician": "service.electrician",
    "electrical": "service.electrician",
    "landscaping": "service",
    "landscaper": "service",
    "it services": "office.it",
    "information technology": "office.it",
}

INDUSTRY_TERMS: dict[str, tuple[str, ...]] = {
    "hvac": ("hvac", "heating", "air conditioning", "cooling", "ventilation"),
    "heating and air conditioning": ("hvac", "heating", "air conditioning", "cooling", "ventilation"),
    "plumbing": ("plumb", "plumber"),
    "plumber": ("plumb", "plumber"),
    "roofing": ("roof", "roofer"),
    "roofer": ("roof", "roofer"),
    "electrician": ("electric", "electrician"),
    "electrical": ("electric", "electrician"),
    "landscaping": ("landscape", "landscap", "lawn"),
    "landscaper": ("landscape", "landscap", "lawn"),
    "it services": ("information technology", "computer", "software", "it services", "it support"),
    "information technology": ("information technology", "computer", "software", "it services", "it support"),
}


class GeoapifyProvider:
    """Geoapify Places API, spatially filtered around a resolved target location."""
    name = "Geoapify"
    geocode_endpoint = "https://api.geoapify.com/v1/geocode/search"
    places_endpoint = "https://api.geoapify.com/v2/places"

    def search(self, industry: str, location: str, limit: int) -> list[DiscoveryResult]:
        if not settings.geoapify_api_key:
            return []
        category = GEOAPIFY_CATEGORIES.get(industry.lower().strip(), "service")
        headers = {"User-Agent": settings.osm_user_agent, "Accept": "application/json"}
        timeout = httpx.Timeout(settings.provider_timeout_seconds)
        try:
            with httpx.Client(timeout=timeout, headers=headers) as client:
                geocode = client.get(self.geocode_endpoint, params={
                    "text": location, "format": "json", "limit": 1, "apiKey": settings.geoapify_api_key,
                })
                geocode.raise_for_status()
                place_data = geocode.json().get("results", [])
                if not place_data:
                    raise RuntimeError(f"Geoapify could not resolve target location '{location}'")
                place = place_data[0]
                lat, lon = float(place["lat"]), float(place["lon"])
                response = client.get(self.places_endpoint, params={
                    "categories": category,
                    "filter": f"circle:{lon},{lat},18000",
                    "bias": f"proximity:{lon},{lat}",
                    "limit": min(limit, 100),
                    "apiKey": settings.geoapify_api_key,
                })
                response.raise_for_status()
                features = response.json().get("features", [])
        except httpx.HTTPStatusError as exc:
            # Never include the request URL in errors: the Geoapify key is supplied as a query parameter.
            raise RuntimeError(f"Geoapify returned HTTP {exc.response.status_code}") from None
        except (httpx.TimeoutException, httpx.NetworkError):
            raise RuntimeError("Geoapify request failed due to a network error or timeout") from None

        keywords = INDUSTRY_TERMS.get(industry.lower().strip(), (industry.lower().strip(),))
        results: list[DiscoveryResult] = []
        for feature in features:
            props = feature.get("properties") or {}
            name = (props.get("name") or props.get("address_line1") or "").strip()
            if not name:
                continue
            categories = props.get("categories") or []
            raw = (props.get("datasource") or {}).get("raw") or {}
            evidence = " ".join([name, " ".join(categories), str(raw.get("craft", "")), str(raw.get("office", "")), str(raw.get("shop", ""))]).lower()
            industry_match = any(keyword in evidence for keyword in keywords)
            if not industry_match:
                continue
            coords = feature.get("geometry", {}).get("coordinates") or [None, None]
            phone = raw.get("phone") or raw.get("contact:phone")
            email = raw.get("email") or raw.get("contact:email")
            results.append(DiscoveryResult(
                company_name=name,
                website=props.get("website") or raw.get("website") or raw.get("contact:website"),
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
                latitude=coords[1],
                longitude=coords[0],
                industry_match=industry_match,
                location_match=True,
            ))
            if len(results) >= limit:
                break
        return results
