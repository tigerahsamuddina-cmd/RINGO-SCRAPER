from __future__ import annotations

from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.config import settings


class CampaignCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    industry: str = Field(min_length=2, max_length=100)
    location: str = Field(min_length=2, max_length=180)
    description: str | None = Field(default=None, max_length=3000)

    @field_validator("name", "industry", "location")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank")
        return value


class CampaignRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    industry: str
    location: str
    description: str | None
    status: str
    created_at: datetime


class DiscoveryRequest(BaseModel):
    limit: int = Field(default=settings.discovery_default_limit, ge=1, le=settings.discovery_max_limit)
    locations: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("locations")
    @classmethod
    def normalize_locations(cls, values: list[str]) -> list[str]:
        result = []
        seen = set()
        for raw in values:
            location = raw.strip()
            if not location:
                continue
            if len(location) > 180:
                raise ValueError("Each location must be 180 characters or fewer")
            key = location.casefold()
            if key not in seen:
                result.append(location)
                seen.add(key)
        return result


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    campaign_id: int
    status: str
    requested_limit: int
    discovered_count: int
    inserted_count: int
    updated_count: int
    providers_used: list[str]
    provider_logs: list[dict]
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class LeadRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    campaign_id: int
    company_name: str
    website: str | None
    industry: str | None
    address: str | None
    city: str | None
    region: str | None
    country: str | None
    phones: list[str]
    emails: list[str]
    linkedin_url: str | None
    decision_makers: list[dict]
    industry_match: bool
    location_match: bool
    description: str | None
    source_names: list[str]
    score: int
    status: str
    validation_notes: list[str]
    created_at: datetime


class DashboardSummary(BaseModel):
    campaigns: int
    leads: int
    qualified: int
    needs_review: int
    with_email: int
    with_phone: int
    recent_jobs: list[JobRead]
