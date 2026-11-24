from __future__ import annotations

from threading import Lock
import re
from typing import Any

import httpx

from app.core.config import settings
from app.services.providers.base import DiscoveryResult
from app.services.providers.osm import OpenStreetMapProvider
from app.services.normalization import normalize_company


class OvertureProvider:
    name = "Overture Maps"

    DATABASE_URL = "https://stac.overturemaps.org/latest.ddb"
    # Confidence measures place existence, not business relevance.
    # Keep a moderate floor and retain valid places with no confidence score.
    MIN_CONFIDENCE = 0.45

    # Allow state-scale targets while declining country-scale remote scans.
    MAX_BBOX_AREA_DEGREES = 250.0

    INDUSTRY_CATEGORIES = {
        "hvac": {"hvac_service"},
        "hvac service": {"hvac_service"},
        "hvac services": {"hvac_service"},
        "hvac contractor": {"hvac_service"},
        "hvac contractors": {"hvac_service"},
        "commercial hvac": {"hvac_service"},
        "residential hvac": {"hvac_service"},
        "commercial hvac contractor": {"hvac_service"},
        "commercial hvac contractors": {"hvac_service"},
        "residential hvac contractor": {"hvac_service"},
        "residential hvac contractors": {"hvac_service"},
        "heating": {"hvac_service"},
        "heating contractor": {"hvac_service"},
        "heating contractors": {"hvac_service"},
        "heating and air conditioning": {"hvac_service"},
        "air conditioning": {"hvac_service"},
        "air conditioning contractor": {"hvac_service"},
        "air conditioning contractors": {"hvac_service"},
        "mechanical contractor": {"hvac_service"},
        "mechanical contractors": {"hvac_service"},
        "ventilation contractor": {"hvac_service"},
        "ventilation contractors": {"hvac_service"},
        "plumbing": {"plumbing"},
        "plumber": {"plumbing"},
        "residential plumbing": {"plumbing"},
        "commercial plumbing": {"plumbing"},
        "roofing": {"roofing"},
        "roofing contractor": {"roofing"},
        "roofing contractors": {"roofing"},
        "roofer": {"roofing"},
        "roofers": {"roofing"},
        "residential roofing": {"roofing"},
        "residential roofing contractor": {"roofing"},
        "commercial roofing": {"roofing"},
        "commercial roofing contractor": {"roofing"},
        "metal roofing": {"roofing"},
        "roof repair": {"roofing"},
        "electrical": {
            "electrical_service",
            "electrician",
            "electrical_contractor",
        },
        "electrician": {
            "electrical_service",
            "electrician",
            "electrical_contractor",
        },
        "electrical contractor": {
            "electrical_service",
            "electrician",
            "electrical_contractor",
        },
        "electrical contractors": {
            "electrical_service",
            "electrician",
            "electrical_contractor",
        },
        "home services": {
            "hvac_service",
            "plumbing",
            "roofing",
            "electrical_service",
            "electrician",
            "electrical_contractor",
            "contractor",
        },
        "home repair": {
            "hvac_service",
            "plumbing",
            "roofing",
            "electrical_service",
            "electrician",
            "electrical_contractor",
            "contractor",
        },
        "general contractor": {"contractor"},
        "general contractors": {"contractor"},
        "contractor": {"contractor"},
        "contractors": {"contractor"},
        "construction": {"contractor"},
        "construction company": {"contractor"},
        "construction companies": {"contractor"},
        "building contractor": {"contractor"},
        "building contractors": {"contractor"},
        "it services": {"information_technology_company"},
        "information technology": {"information_technology_company"},
        "software": {"software_development"},
        "software development": {"software_development"},
        "marketing": {"marketing_agency"},
        "marketing agency": {"marketing_agency"},
    }

    def __init__(self) -> None:
        self._osm = OpenStreetMapProvider()
        self._connection = None
        self._connection_lock = Lock()

    @classmethod
    def supports_industry(cls, industry: str) -> bool:
        return bool(cls._categories(industry))

    @classmethod
    def industry_search_key(cls, industry: str) -> tuple[str, ...]:
        """Return a stable key so aliases for the same Overture taxonomy run once."""
        return tuple(sorted(cls._categories(industry)))

    @staticmethod
    def _first(values: Any) -> str | None:
        if not values:
            return None

        if isinstance(values, str):
            return values.strip() or None

        if isinstance(values, (list, tuple)):
            for value in values:
                if isinstance(value, str) and value.strip():
                    return value.strip()

        return None

    @staticmethod
    def _categories(industry: str) -> set[str]:
        normalized = industry.casefold().strip()
        return OvertureProvider.INDUSTRY_CATEGORIES.get(
            normalized, set()
        )

    def _get_connection(self):
        if self._connection is not None:
            return self._connection

        with self._connection_lock:
            if self._connection is not None:
                return self._connection

            try:
                import duckdb
            except ImportError as exc:
                raise RuntimeError(
                    "DuckDB is not installed. Install the project "
                    "requirements before using Overture Maps."
                ) from exc

            connection = duckdb.connect(database=":memory:")

            try:
                connection.execute("LOAD httpfs")
            except Exception:
                connection.execute("INSTALL httpfs")
                connection.execute("LOAD httpfs")

            connection.execute("SET threads=2")
            connection.execute(
                f"ATTACH '{self.DATABASE_URL}' AS overture (READ_ONLY)"
            )

            self._connection = connection
            return connection

    def lookup_company_domains(
        self,
        company_names: list[str],
        location: str,
        limit: int = 200,
    ) -> list[dict]:
        """Find exact-name business POIs and their published official websites.

        The query is constrained to a geocoded city and exact normalized names,
        so it does not return broad category matches or guess a domain.
        """
        lookup_terms = set()
        for company_name in company_names or []:
            raw = re.sub(r"[^a-z0-9]+", "", str(company_name or "").casefold())
            core = normalize_company(company_name)
            if raw:
                lookup_terms.add(raw)
            if core:
                lookup_terms.add(core)
        if not lookup_terms:
            return []

        try:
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
                place = self._osm._geocode(client, location)

            bounding_box = place.get("boundingbox")
            if not bounding_box or len(bounding_box) != 4:
                return []
            south, north, west, east = map(float, bounding_box)
            if south >= north or west >= east:
                return []
            bbox_area = (north - south) * (east - west)
            if bbox_area > self.MAX_BBOX_AREA_DEGREES:
                return []

            connection = self._get_connection()
            terms = sorted(lookup_terms)
            placeholders = ", ".join("?" for _ in terms)
            raw_name_expr = "regexp_replace(lower(names.primary), '[^a-z0-9]+', '', 'g')"
            core_name_expr = (
                "regexp_replace("
                "regexp_replace(lower(names.primary), "
                "'\\b(incorporated|inc|llc|ltd|limited|corp|corporation|company|co)\\b', "
                "'', 'g'), '[^a-z0-9]+', '', 'g')"
            )
            query = f"""
                SELECT
                    id,
                    names.primary,
                    confidence,
                    websites,
                    emails,
                    phones,
                    addresses,
                    operating_status
                FROM overture.place
                WHERE
                    bbox.xmax >= ?
                    AND bbox.xmin <= ?
                    AND bbox.ymax >= ?
                    AND bbox.ymin <= ?
                    AND confidence >= ?
                    AND (
                        {raw_name_expr} IN ({placeholders})
                        OR {core_name_expr} IN ({placeholders})
                    )
                    AND (
                        operating_status IS NULL
                        OR lower(operating_status)
                            NOT IN ('closed', 'permanently_closed')
                    )
                ORDER BY confidence DESC
                LIMIT ?
            """
            parameters = [
                west,
                east,
                south,
                north,
                self.MIN_CONFIDENCE,
                *terms,
                *terms,
                min(max(int(limit), 1), 500),
            ]
            with self._connection_lock:
                rows = connection.execute(query, parameters).fetchall()
        except Exception:
            # Callers can fall back to another free public business source.
            raise

        results = []
        for row in rows:
            (
                overture_id,
                company_name,
                confidence,
                websites,
                emails,
                phones,
                addresses,
                operating_status,
            ) = row
            if not company_name:
                continue

            address_data = (
                addresses[0]
                if isinstance(addresses, (list, tuple)) and addresses
                else {}
            )
            if not isinstance(address_data, dict):
                address_data = {}

            website = self._first(websites)
            if not website:
                continue

            results.append({
                "company_name": str(company_name).strip(),
                "website": website,
                "city": address_data.get("locality") or place.get("name"),
                "region": address_data.get("region") or place.get("address", {}).get("state"),
                "country": address_data.get("country") or place.get("address", {}).get("country"),
                "address": address_data.get("freeform"),
                "phones": [
                    value.strip()
                    for value in (phones or [])
                    if isinstance(value, str) and value.strip()
                ],
                "emails": [
                    value.strip()
                    for value in (emails or [])
                    if isinstance(value, str) and value.strip()
                ],
                "source_name": self.name,
                "source_url": None,
                "confidence": float(confidence or 0),
                "overture_id": overture_id,
                "operating_status": operating_status,
            })
        return results

    def search(
        self,
        industry: str,
        location: str,
        limit: int,
    ) -> list[DiscoveryResult]:

        categories = self._categories(industry)

        if not categories:
            return []

        headers = {
            "User-Agent": settings.osm_user_agent,
            "Accept": "application/json",
        }

        timeout = httpx.Timeout(
            min(settings.provider_timeout_seconds, 12.0)
        )

        with httpx.Client(
            headers=headers,
            timeout=timeout,
            follow_redirects=False,
        ) as client:
            place = self._osm._geocode(client, location)

        bounding_box = place.get("boundingbox")

        if not bounding_box or len(bounding_box) != 4:
            raise RuntimeError(
                f"Nominatim returned no usable bounding box for {location}"
            )

        south, north, west, east = map(float, bounding_box)

        if south >= north or west >= east:
            raise RuntimeError(
                f"Invalid geographic bounding box for {location}"
            )

        bbox_area = (north - south) * (east - west)

        if bbox_area > self.MAX_BBOX_AREA_DEGREES:
            raise RuntimeError(
                "Overture search skipped because the geographic area is "
                f"too broad ({bbox_area:.1f} square degrees). "
                "Use individual cities or smaller geographic areas."
            )

        connection = self._get_connection()

        category_list = sorted(categories)
        placeholders = ", ".join("?" for _ in category_list)

        query = f"""
            SELECT
                id,
                names.primary,
                confidence,
                websites,
                emails,
                phones,
                socials,
                addresses,
                operating_status,
                taxonomy.primary,
                taxonomy.hierarchy
            FROM overture.place
            WHERE
                bbox.xmax >= ?
                AND bbox.xmin <= ?
                AND bbox.ymax >= ?
                AND bbox.ymin <= ?
                AND (confidence IS NULL OR confidence >= ?)
                AND (
                    operating_status IS NULL
                    OR lower(operating_status)
                        NOT IN ('closed', 'permanently_closed')
                )
                AND (
                    taxonomy.primary IN ({placeholders})
                    OR list_has_any(taxonomy.alternates, ?)
                    OR list_has_any(taxonomy.hierarchy, ?)
                )
            ORDER BY
                CASE
                    WHEN COALESCE(array_length(websites), 0) > 0 THEN 1
                    ELSE 0
                END DESC,
                confidence DESC NULLS LAST
            LIMIT ?
        """

        parameters = [
            west,
            east,
            south,
            north,
            self.MIN_CONFIDENCE,
            *category_list,
            category_list,
            category_list,
            min(max(int(limit), 1), 1000),
        ]

        with self._connection_lock:
            rows = connection.execute(
                query, parameters
            ).fetchall()

        results: list[DiscoveryResult] = []

        for row in rows:
            (
                overture_id,
                company_name,
                confidence,
                websites,
                emails,
                phones,
                socials,
                addresses,
                operating_status,
                category,
                hierarchy,
            ) = row

            if not company_name or not str(company_name).strip():
                continue

            address_data = (
                addresses[0]
                if isinstance(addresses, (list, tuple)) and addresses
                else {}
            )

            if not isinstance(address_data, dict):
                address_data = {}

            address = (
                address_data.get("freeform")
                or None
            )

            city = address_data.get("locality")
            region = address_data.get("region")
            country = address_data.get("country")

            if region and "-" in region:
                region = region.rsplit("-", 1)[-1]

            if not address:
                address_parts = [
                    address_data.get("freeform"),
                    city,
                    address_data.get("postcode"),
                    region,
                    country,
                ]
                address = ", ".join(
                    str(part)
                    for part in address_parts
                    if part
                ) or None

            website = self._first(websites)
            phone_list = [
                value.strip()
                for value in (phones or [])
                if isinstance(value, str) and value.strip()
            ]
            email_list = [
                value.strip()
                for value in (emails or [])
                if isinstance(value, str) and value.strip()
            ]

            social_list = [
                value.strip()
                for value in (socials or [])
                if isinstance(value, str) and value.strip()
            ]

            linkedin_url = next(
                (
                    value for value in social_list
                    if "linkedin.com/" in value.casefold()
                ),
                None,
            )

            description = (
                f"Overture Maps listing | "
                f"Category: {category} | "
                f"Confidence: {float(confidence):.2f} | "
                f"Overture ID: {overture_id}"
            )

            if operating_status:
                description += (
                    f" | Status: {operating_status}"
                )

            if hierarchy:
                description += (
                    f" | Category hierarchy: {' > '.join(hierarchy)}"
                )

            results.append(
                DiscoveryResult(
                    company_name=str(company_name).strip(),
                    website=website,
                    industry=str(category),
                    address=address,
                    city=city,
                    region=region,
                    country=country,
                    phones=phone_list,
                    emails=email_list,
                    linkedin_url=linkedin_url,
                    description=description,
                    source_name=self.name,
                    source_url=None,
                    industry_match=True,
                    location_match=True,
                )
            )

        return results
