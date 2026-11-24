from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock

import httpx
from app.core.config import settings
from app.services.providers.base import DiscoveryResult
from app.services.normalization import normalize_company


HVAC_TAGS = [
    ("craft", "hvac"), ("service", "hvac"), ("craft", "heating"),
    ("craft", "air_conditioning"), ("service", "air_conditioning"),
]
ROOFING_TAGS = [
    ("craft", "roofer"), ("service", "roofer"), ("craft", "roofing"),
]
TRADE_TAGS: dict[str, list[tuple[str, str]]] = {
    "plumbing": [("craft", "plumber"), ("service", "plumber")],
    "plumber": [("craft", "plumber"), ("service", "plumber")],
    "residential plumbing": [("craft", "plumber"), ("service", "plumber")],
    "commercial plumbing": [("craft", "plumber"), ("service", "plumber")],
    "roofing": ROOFING_TAGS, "roofing contractor": ROOFING_TAGS,
    "roofing contractors": ROOFING_TAGS, "roofer": ROOFING_TAGS,
    "commercial roofing": ROOFING_TAGS, "residential roofing": ROOFING_TAGS,
    "commercial roofing contractor": ROOFING_TAGS,
    "residential roofing contractor": ROOFING_TAGS,
    "metal roofing": ROOFING_TAGS, "roof repair": ROOFING_TAGS,
    "hvac": HVAC_TAGS, "hvac contractor": HVAC_TAGS,
    "hvac contractors": HVAC_TAGS, "commercial hvac": HVAC_TAGS,
    "residential hvac": HVAC_TAGS, "commercial hvac contractor": HVAC_TAGS,
    "residential hvac contractor": HVAC_TAGS, "heating": HVAC_TAGS,
    "heating contractor": HVAC_TAGS, "heating and air conditioning": HVAC_TAGS,
    "air conditioning": HVAC_TAGS, "air conditioning contractor": HVAC_TAGS,
    "mechanical contractor": HVAC_TAGS,
    "electrician": [("craft", "electrician"), ("service", "electrician")],
    "electrical": [("craft", "electrician"), ("service", "electrician")],
    "electrical contractor": [("craft", "electrician"), ("service", "electrician")],
    "electrical contractors": [("craft", "electrician"), ("service", "electrician")],
    "landscaping": [("craft", "landscaper"), ("service", "landscaping")],
    "it services": [("office", "it"), ("craft", "computer"), ("shop", "computer")],
    "information technology": [("office", "it"), ("craft", "computer"), ("shop", "computer")],
}
TRADE_TAGS.update({
    "hvac service": HVAC_TAGS,
    "hvac services": HVAC_TAGS,
    "heating contractors": HVAC_TAGS,
    "air conditioning contractors": HVAC_TAGS,
    "mechanical contractors": HVAC_TAGS,
    "ventilation contractor": HVAC_TAGS,
    "ventilation contractors": HVAC_TAGS,
    "commercial heating": HVAC_TAGS,
    "residential heating": HVAC_TAGS,
    "plumbing contractor": [("craft", "plumber"), ("service", "plumber")],
    "plumbing contractors": [("craft", "plumber"), ("service", "plumber")],
    "general plumbing contractor": [("craft", "plumber"), ("service", "plumber")],
    "general plumbing contractors": [("craft", "plumber"), ("service", "plumber")],
    "roofers": ROOFING_TAGS,
    "roofing service": ROOFING_TAGS,
    "roofing services": ROOFING_TAGS,
    "roof installation": ROOFING_TAGS,
    "home services": [],
    "construction": [],
})


class OpenStreetMapTransientError(RuntimeError):
    """A retryable public OSM/Overpass outage that should stop this provider's run."""


class OpenStreetMapProvider:
    name = "OpenStreetMap / Overpass"
    _geocode_cache: dict[str, dict] = {}
    _geocode_lock = Lock()
    _last_geocode_request = 0.0

    RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
    MAX_REQUEST_ATTEMPTS = 3
    MAX_RETRY_DELAY_SECONDS = 10.0
    _overpass_request_lock = Lock()
    _last_overpass_request = 0.0

    @classmethod
    def supports_industry(cls, industry: str) -> bool:
        normalized = str(industry or "").casefold().strip()
        return bool(TRADE_TAGS.get(normalized))

    @classmethod
    def industry_search_key(cls, industry: str):
        normalized = str(industry or "").casefold().strip()
        tags = TRADE_TAGS.get(normalized)
        return tuple(sorted(tags)) if tags else ("generic", normalized)

    @staticmethod
    def _retry_delay(
        attempt: int,
        response: httpx.Response | None = None,
    ) -> float:
        """Calculate a bounded retry delay, honoring Retry-After when valid."""

        fallback = min((2 ** attempt) * 2.0, 10.0)

        if response is None:
            return fallback

        retry_after = response.headers.get("Retry-After")

        if not retry_after:
            return fallback

        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(retry_after)

                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)

                delay = (
                    retry_at - datetime.now(timezone.utc)
                ).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return fallback

        if not math.isfinite(delay):
            return fallback

        return min(
            max(delay, 0.0),
            OpenStreetMapProvider.MAX_RETRY_DELAY_SECONDS,
        )

    def _request(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        **kwargs,
    ) -> httpx.Response:
        last_error: Exception | None = None

        for attempt in range(self.MAX_REQUEST_ATTEMPTS):
            try:
                response = client.request(method, url, **kwargs)

                if response.status_code == 429:
                    raise OpenStreetMapTransientError(
                        "OpenStreetMap/Overpass rate limit reached (HTTP 429). "
                        "The remaining searches were stopped to avoid repeated requests."
                    )

                if (
                    response.status_code in self.RETRYABLE_STATUS_CODES
                    and attempt + 1 < self.MAX_REQUEST_ATTEMPTS
                ):
                    time.sleep(self._retry_delay(attempt, response))
                    continue

                response.raise_for_status()
                return response

            except OpenStreetMapTransientError:
                raise
            except (
                httpx.TimeoutException,
                httpx.HTTPStatusError,
                httpx.NetworkError,
            ) as exc:
                last_error = exc

                if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code == 429
                ):
                    raise OpenStreetMapTransientError(
                        "OpenStreetMap/Overpass rate limit reached (HTTP 429). "
                        "The remaining searches were stopped to avoid repeated requests."
                    ) from exc

                if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code
                    not in self.RETRYABLE_STATUS_CODES
                ):
                    raise

                if attempt + 1 < self.MAX_REQUEST_ATTEMPTS:
                    retry_response = (
                        exc.response
                        if isinstance(exc, httpx.HTTPStatusError)
                        else None
                    )

                    time.sleep(self._retry_delay(attempt, retry_response))

        raise OpenStreetMapTransientError(
            f"OpenStreetMap request failed after retries: {last_error}"
        )

    def _wait_for_overpass_slot(self) -> None:
        """Throttle shared public Overpass traffic across concurrent searches."""
        with self._overpass_request_lock:
            required_interval = max(
                2.0,
                float(settings.provider_min_interval_seconds),
            )
            wait = max(
                0.0,
                required_interval
                - (time.monotonic() - self._last_overpass_request),
            )
            if wait:
                time.sleep(wait)
            self.__class__._last_overpass_request = time.monotonic()

    def _geocode(self, client: httpx.Client, location: str) -> dict:
        key = location.casefold().strip()
        cached = self._geocode_cache.get(key)
        if cached:
            return cached
        with self._geocode_lock:
            cached = self._geocode_cache.get(key)
            if cached:
                return cached
            # Nominatim's public service has a strict application-wide limit of one request/second.
            required_interval = max(1.1, settings.provider_min_interval_seconds)
            wait = max(0.0, required_interval - (time.monotonic() - self._last_geocode_request))
            if wait:
                time.sleep(wait)
            response = self._request(
                client,
                "GET",
                settings.nominatim_url,
                params={"q": location, "format": "jsonv2", "limit": 1, "addressdetails": 1},
            )
            self.__class__._last_geocode_request = time.monotonic()
            data = response.json()
            if not data:
                raise RuntimeError(f"Could not locate '{location}' using Nominatim")
            self._geocode_cache[key] = data[0]
            return data[0]

    def _query(self, lat: float, lon: float, industry: str, limit: int) -> str:
        radius = 18000
        normalized = industry.lower().strip()
        tags = TRADE_TAGS.get(normalized, [])
        selectors: list[str] = []
        for key, value in tags:
            value = value.replace('"', '')
            for element in ("node", "way", "relation"):
                selectors.append(f'{element}["{key}"="{value}"](around:{radius},{lat},{lon});')
        if not selectors:
            # Generic fallback gathers named business-like places only; qualification still checks the requested trade.
            for element in ("node", "way", "relation"):
                selectors.extend([
                    f'{element}["office"="company"]["name"](around:{radius},{lat},{lon});',
                    f'{element}["shop"]["name"](around:{radius},{lat},{lon});',
                    f'{element}["craft"]["name"](around:{radius},{lat},{lon});',
                ])
        selector_block = "\n".join(selectors)
        return f"[out:json][timeout:25];({selector_block});out center tags {min(limit, 200)};"

    @staticmethod
    def _domain_lookup_variants(company_name: str) -> list[str]:
        """Build conservative exact-name variants for public business listings."""
        raw = re.sub(r"\s+", " ", str(company_name or "")).strip()
        if not raw:
            return []
        variants = [raw]
        core = re.sub(
            r"\s+(?:incorporated|inc|llc|ltd|limited|corp|corporation|company|co)\.?$",
            "",
            raw,
            flags=re.IGNORECASE,
        ).strip()
        if core and core.casefold() != raw.casefold():
            variants.append(core)
        if " - " in raw:
            prefix = raw.split(" - ", 1)[0].strip()
            if prefix:
                variants.append(prefix)
        result = []
        seen = set()
        for value in variants:
            key = normalize_company(value)
            if key and key not in seen:
                result.append(value)
                seen.add(key)
        return result

    def lookup_company_domains(
        self,
        company_names: list[str],
        location: str,
        limit: int = 100,
    ) -> list[dict]:
        """Look up exact business-name matches with published website tags.

        This uses the public Overpass dataset, not a search-engine result scraper.
        Queries are bounded to one geocoded locality and use the provider's
        shared request pacing to protect community infrastructure.
        """
        aliases = []
        alias_to_key = {}
        for company_name in company_names or []:
            key = normalize_company(company_name)
            if not key:
                continue
            for alias in self._domain_lookup_variants(company_name):
                alias_key = normalize_company(alias)
                if alias_key and alias_key not in alias_to_key:
                    aliases.append(alias)
                    alias_to_key[alias_key] = key

        if not aliases:
            return []

        # Keep one request bounded even for large campaigns.
        aliases = aliases[:40]
        escaped = [
            re.escape(alias).replace('"', r'\"')
            for alias in aliases
        ]
        pattern = "^(?:" + "|".join(escaped) + ")$"
        ql_pattern = pattern.replace("\\", "\\\\").replace('"', '\\"')
        headers = {
            "User-Agent": settings.osm_user_agent,
            "Accept": "application/json",
        }
        timeout = httpx.Timeout(min(settings.provider_timeout_seconds, 12.0))

        with httpx.Client(
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
        ) as client:
            place = self._geocode(client, location)
            addresstype = str(place.get("addresstype", "")).lower()
            if (
                addresstype in {"country", "state", "county", "region"}
                or (
                    place.get("class") == "boundary"
                    and place.get("type") == "administrative"
                )
            ):
                return []

            lat, lon = float(place["lat"]), float(place["lon"])
            radius = 18000
            selectors = []
            for key in ("name", "brand"):
                selectors.append(
                    f'nwr["{key}"~"{ql_pattern}",i](around:{radius},{lat},{lon});'
                )
            query = (
                "[out:json][timeout:25];("
                + "".join(selectors)
                + f");out center tags {min(max(int(limit), 1), 200)};"
            )

            self._wait_for_overpass_slot()
            response = self._request(
                client,
                "POST",
                settings.overpass_url,
                data={"data": query},
                timeout=httpx.Timeout(
                    max(1.0, min(float(settings.overpass_request_timeout_seconds), 45.0))
                ),
            )
            payload = response.json()

        results = []
        seen = set()
        fallback_address = place.get("address") or {}
        for element in payload.get("elements", []):
            tags = element.get("tags") or {}
            matched_name = None
            for field in ("name", "brand"):
                value = str(tags.get(field) or "").strip()
                if value and normalize_company(value) in alias_to_key:
                    matched_name = value
                    break
            if not matched_name:
                continue

            website = tags.get("contact:website") or tags.get("website")
            if not website:
                continue

            key = (normalize_company(matched_name), str(website).casefold().strip())
            if key in seen:
                continue
            seen.add(key)

            center = element.get("center") or element
            address_parts = [
                tags.get("addr:housenumber"),
                tags.get("addr:street"),
                tags.get("addr:city"),
                tags.get("addr:state"),
                tags.get("addr:postcode"),
            ]
            results.append({
                "company_name": matched_name,
                "website": website,
                "city": tags.get("addr:city") or place.get("name"),
                "region": tags.get("addr:state") or fallback_address.get("state"),
                "country": tags.get("addr:country") or fallback_address.get("country"),
                "address": ", ".join(part for part in address_parts if part) or None,
                "phones": [
                    value for value in [
                        tags.get("contact:phone"), tags.get("phone")
                    ] if value
                ],
                "emails": [
                    value for value in [
                        tags.get("contact:email"), tags.get("email")
                    ] if value
                ],
                "source_name": self.name,
                "source_url": f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
                "match_field": "name" if tags.get("name") else "brand",
            })
        return results

    def search(self, industry: str, location: str, limit: int) -> list[DiscoveryResult]:
        normalized = str(industry or "").casefold().strip()
        if not TRADE_TAGS.get(normalized):
            return []

        headers = {"User-Agent": settings.osm_user_agent, "Accept": "application/json"}
        timeout = httpx.Timeout(min(settings.provider_timeout_seconds, 12.0))
        with httpx.Client(headers=headers, timeout=timeout, follow_redirects=False) as client:
            place = self._geocode(client, location)

            addresstype = str(place.get("addresstype", "")).lower()

            if (
                addresstype in {"country", "state", "county", "region"}
                or (
                    place.get("class") == "boundary"
                    and place.get("type") == "administrative"
                )
            ):
                raise RuntimeError(
                    "Public OpenStreetMap discovery is restricted to local "
                    "searches. Use Geoapify administrative-area discovery "
                    "or provide individual city locations."
                )

            lat, lon = float(place["lat"]), float(place["lon"])
            query = self._query(lat, lon, industry, limit)
            overpass_timeout_seconds = max(
                1.0,
                min(float(settings.overpass_request_timeout_seconds), 90.0),
            )

            # Public Overpass instances are shared community infrastructure.
            # Space requests across all discovery jobs in this API process so
            # multi-industry campaigns do not send a burst to one endpoint.
            self._wait_for_overpass_slot()

            response = self._request(
                client,
                "POST",
                settings.overpass_url,
                data={"data": query},
                timeout=httpx.Timeout(overpass_timeout_seconds),
            )
            payload = response.json()

        results: list[DiscoveryResult] = []
        for element in payload.get("elements", []):
            tags = element.get("tags") or {}
            name = (tags.get("name") or "").strip()
            if not name:
                continue
            website = tags.get("contact:website") or tags.get("website")
            phone = tags.get("contact:phone") or tags.get("phone")
            email = tags.get("contact:email") or tags.get("email")
            center = element.get("center") or element
            address_parts = [
                tags.get("addr:housenumber"), tags.get("addr:street"), tags.get("addr:city"),
                tags.get("addr:state"), tags.get("addr:postcode"), tags.get("addr:country"),
            ]
            address = ", ".join(part for part in address_parts if part)
            results.append(DiscoveryResult(
                company_name=name,
                website=website,
                industry=industry,
                address=address or None,
                city=tags.get("addr:city") or place.get("name"),
                region=tags.get("addr:state") or place.get("address", {}).get("state"),
                country=tags.get("addr:country") or place.get("address", {}).get("country"),
                phones=[phone] if phone else [],
                emails=[email] if email else [],
                description=tags.get("description") or tags.get("operator"),
                source_name=self.name,
                source_url=f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
                latitude=float(center["lat"]) if center.get("lat") else None,
                longitude=float(center["lon"]) if center.get("lon") else None,
                industry_match=any(tags.get(key) == value for key, value in TRADE_TAGS.get(industry.lower().strip(), [])),
                location_match=True,
            ))
            if len(results) >= limit:
                break
        return results
