from __future__ import annotations

import httpx
from app.core.config import settings
from app.services.providers.base import DiscoveryResult


class FoursquareProvider:
    """Current FSQ Places API. The legacy v3 endpoint was deprecated in May 2026."""
    name = "Foursquare Places"
    endpoint = "https://places-api.foursquare.com/places/search"
    api_version = "2025-06-17"

    def search(self, industry: str, location: str, limit: int) -> list[DiscoveryResult]:
        if not settings.foursquare_api_key:
            return []
        headers = {
            "Authorization": f"Bearer {settings.foursquare_api_key}",
            "X-Places-Api-Version": self.api_version,
            "Accept": "application/json",
        }
        params = {
            "query": industry,
            "near": location,
            "limit": min(limit, 50),
            "fields": "fsq_place_id,name,categories,location,latitude,longitude,tel,email,website",
            "tel_format": "E164",
            "sort": "RELEVANCE",
        }
        with httpx.Client(timeout=settings.provider_timeout_seconds, headers=headers) as client:
            response = client.get(self.endpoint, params=params)
            response.raise_for_status()
            payload = response.json()
        results: list[DiscoveryResult] = []
        for item in payload.get("results", []):
            loc = item.get("location") or {}
            categories = item.get("categories") or []
            category_names = [str(category.get("name", "")) for category in categories]
            name = (item.get("name") or "").strip()
            if not name:
                continue
            fsq_id = item.get("fsq_place_id")
            results.append(DiscoveryResult(
                company_name=name,
                website=item.get("website"),
                industry=category_names[0] if category_names else industry,
                address=", ".join(filter(None, [loc.get("address"), loc.get("locality"), loc.get("region"), loc.get("postcode")])),
                city=loc.get("locality"),
                region=loc.get("region"),
                country=loc.get("country"),
                phones=[item["tel"]] if item.get("tel") else [],
                emails=[item["email"]] if item.get("email") else [],
                source_name=self.name,
                source_url=f"https://foursquare.com/places/{fsq_id}" if fsq_id else None,
                latitude=item.get("latitude"),
                longitude=item.get("longitude"),
                industry_match=any(industry.lower() in category.lower() for category in category_names),
                location_match=bool(loc.get("locality") or loc.get("address")),
            ))
            if len(results) >= limit:
                break
        return results
