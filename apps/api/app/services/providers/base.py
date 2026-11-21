from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class DiscoveryResult:
    company_name: str
    website: str | None = None
    industry: str | None = None
    address: str | None = None
    city: str | None = None
    region: str | None = None
    country: str | None = None
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    linkedin_url: str | None = None
    description: str | None = None
    source_name: str = "unknown"
    source_url: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    industry_match: bool = False
    location_match: bool = False


class DiscoveryProvider(Protocol):
    name: str

    def search(self, industry: str, location: str, limit: int) -> list[DiscoveryResult]: ...
