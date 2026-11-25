from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.core.config import settings


class CampaignTargeting(BaseModel):
    """Structured campaign criteria persisted with each campaign."""

    country: str | None = Field(default=None, max_length=120)
    states: list[str] = Field(default_factory=list, max_length=50)
    cities: list[str] = Field(default_factory=list, max_length=100)
    zip_codes: list[str] = Field(default_factory=list, max_length=100)
    radius_miles: int | None = Field(default=None, ge=1, le=100)

    industries: list[str] = Field(default_factory=list, max_length=25)
    sub_industries: list[str] = Field(default_factory=list, max_length=50)
    keywords: list[str] = Field(default_factory=list, max_length=50)
    excluded_keywords: list[str] = Field(default_factory=list, max_length=50)

    company_sizes: list[str] = Field(default_factory=list, max_length=10)
    company_types: list[str] = Field(default_factory=list, max_length=10)
    require_website: bool = False

    decision_maker_departments: list[str] = Field(default_factory=list, max_length=20)
    decision_maker_titles: list[str] = Field(default_factory=list, max_length=50)
    seniority_levels: list[str] = Field(default_factory=list, max_length=10)
    max_decision_makers_per_company: int = Field(default=3, ge=1, le=10)

    @field_validator(
        "states",
        "cities",
        "zip_codes",
        "industries",
        "sub_industries",
        "keywords",
        "excluded_keywords",
        "company_sizes",
        "company_types",
        "decision_maker_departments",
        "decision_maker_titles",
        "seniority_levels",
        mode="before",
    )
    @classmethod
    def normalize_lists(cls, values):
        if values is None:
            return []
        if isinstance(values, str):
            values = values.splitlines()

        result = []
        seen = set()

        for raw in values:
            value = str(raw).strip()
            if not value:
                continue
            if len(value) > 180:
                raise ValueError("Targeting entries must be 180 characters or fewer")

            key = value.casefold()
            if key not in seen:
                result.append(value)
                seen.add(key)

        return result

    @field_validator("country")
    @classmethod
    def normalize_country(cls, value):
        if value is None:
            return None
        value = value.strip()
        return value or None


class CampaignCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    industry: str = Field(min_length=2, max_length=100)
    location: str = Field(min_length=2, max_length=180)
    description: str | None = Field(default=None, max_length=3000)
    targeting: CampaignTargeting = Field(default_factory=CampaignTargeting)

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
    targeting: CampaignTargeting = Field(default_factory=CampaignTargeting)
    status: str
    created_at: datetime
    lead_count: int = 0


class DiscoveryRequest(BaseModel):
    limit: int = Field(default=settings.discovery_default_limit, ge=1, le=settings.discovery_max_limit)
    locations: list[str] = Field(default_factory=list, max_length=100)
    providers: list[str] = Field(default_factory=list, min_length=1, max_length=4)

    @field_validator("providers")
    @classmethod
    def validate_providers(cls, values: list[str]) -> list[str]:
        allowed = {
            "Geoapify",
            "Foursquare Places",
            "OpenStreetMap / Overpass",
            "Overture Maps",
        }
        result = []
        seen = set()
        for raw in values:
            value = raw.strip()
            if value not in allowed:
                raise ValueError(f"Unsupported discovery provider: {value}")
            if value not in seen:
                result.append(value)
                seen.add(value)
        if not result:
            raise ValueError("Select at least one discovery provider.")
        return result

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


class LeadBulkDeleteRequest(BaseModel):
    """Owner-authorized bulk deletion of explicitly selected campaign leads."""

    ids: list[int] = Field(min_length=1, max_length=100)

    @field_validator("ids")
    @classmethod
    def validate_selected_ids(cls, values: list[int]) -> list[int]:
        normalized = []
        seen = set()
        for value in values:
            if value < 1:
                raise ValueError("Lead IDs must be positive integers.")
            if value not in seen:
                normalized.append(value)
                seen.add(value)
        if not normalized:
            raise ValueError("Select at least one lead.")
        return normalized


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
    website_status: str = "not_checked"
    website_status_reason: str | None = None
    website_checked_at: datetime | None = None
    website_evidence: dict = Field(default_factory=dict)
    industry: str | None
    address: str | None
    city: str | None
    region: str | None
    country: str | None
    phones: list[str]
    emails: list[str]
    linkedin_url: str | None
    decision_makers: list[dict]
    employee_count: int | None = None
    employee_range: str | None = None
    annual_revenue: str | None = None
    founded_year: int | None = None
    company_type: str | None = None
    headquarters: str | None = None
    firmographic_source: str | None = None
    firmographic_confidence: float | None = None
    public_data: dict = Field(default_factory=dict)
    industry_match: bool
    location_match: bool
    description: str | None
    source_names: list[str]
    score: int
    status: str
    validation_notes: list[str]
    ai_industry_match: bool | None = None
    ai_confidence: float | None = None
    ai_summary: str | None = None
    ai_fit_reason: str | None = None
    ai_icebreaker: str | None = None
    ai_model: str | None = None
    outreach_stage: str = "new"
    outreach_note: str | None = None
    outreach_updated_at: datetime | None = None
    ai_analyzed_at: datetime | None = None
    created_at: datetime


class DashboardSummary(BaseModel):
    campaigns: int
    leads: int
    qualified: int
    needs_review: int
    with_email: int
    with_phone: int
    recent_jobs: list[JobRead]



class ApifyActorSelectionCreate(BaseModel):
    """Validated metadata snapshot for a campaign's Actor shortlist."""

    actor_id: str = Field(min_length=1, max_length=180)
    title: str = Field(min_length=1, max_length=180)
    name: str = Field(default="", max_length=120)
    username: str = Field(default="", max_length=120)
    actor_url: str = Field(min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=700)
    categories: list[str] = Field(default_factory=list, max_length=8)
    pricing_model: str = Field(default="UNKNOWN", max_length=40)
    total_runs: int = Field(default=0, ge=0)
    total_users: int = Field(default=0, ge=0)
    modified_at: str = Field(default="", max_length=40)
    rating: float | None = Field(default=None, ge=0, le=5)
    review_count: int = Field(default=0, ge=0)

    @field_validator("actor_id", "title")
    @classmethod
    def strip_required_actor_fields(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank")
        return value

    @field_validator("actor_url")
    @classmethod
    def validate_apify_url(cls, value: str) -> str:
        value = value.strip()
        try:
            parsed = urlsplit(value)
        except ValueError as exc:
            raise ValueError("Actor URL is invalid") from exc
        if parsed.scheme != "https" or parsed.hostname not in {"apify.com", "www.apify.com"}:
            raise ValueError("Actor URL must point to the official Apify website")
        if parsed.username or parsed.password:
            raise ValueError("Actor URL cannot contain embedded credentials")
        return value

    @field_validator("categories", mode="before")
    @classmethod
    def normalize_actor_categories(cls, values):
        result = []
        seen = set()
        for raw in values or []:
            value = str(raw).strip()[:60]
            key = value.casefold()
            if value and key not in seen:
                result.append(value)
                seen.add(key)
        return result


class ApifyActorSelectionRead(ApifyActorSelectionCreate):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    selected_by_email: str | None
    input_config: dict[str, Any] = Field(default_factory=dict)
    input_schema_fetched_at: str | None = None
    created_at: datetime
    updated_at: datetime


class ApifyActorInputConfigUpdate(BaseModel):
    """Non-secret JSON input values saved for a campaign Actor."""

    input_config: dict[str, Any] = Field(default_factory=dict)


class ApifyActorInputConfigRead(BaseModel):
    actor_id: str
    input_config: dict[str, Any]
    updated_at: datetime


class ApifyActorInputSchemaRead(BaseModel):
    actor_id: str
    schema_available: bool
    input_schema: dict[str, Any] | None = None
    fetched_at: str
    message: str



APIFY_PRICING_MODELS = (
    "FREE",
    "PRICE_PER_DATASET_ITEM",
    "PAY_PER_EVENT",
)


class ApifyExecutionPolicyUpdate(BaseModel):
    """Staged safety controls. Updating this policy never starts an Actor."""

    free_only: bool = True
    max_cost_usd: float = Field(default=0.0, ge=0.0, le=250.0)
    campaign_budget_usd: float = Field(default=0.0, ge=0.0, le=10000.0)
    max_concurrent_runs: int = Field(default=1, ge=1, le=3)
    max_runtime_seconds: int = Field(default=300, ge=60, le=3600)
    max_memory_mb: int = Field(default=1024, ge=128, le=32768)
    max_result_items: int = Field(default=1000, ge=1, le=10000)
    allowed_actor_ids: list[str] = Field(default_factory=list, max_length=100)
    allowed_pricing_models: list[str] = Field(default_factory=lambda: ["FREE"], min_length=1, max_length=4)

    @field_validator("max_memory_mb")
    @classmethod
    def validate_memory_size(cls, value: int) -> int:
        if value & (value - 1):
            raise ValueError("Memory must be a power of two (128 MB or higher)")
        return value

    @field_validator("allowed_actor_ids", mode="before")
    @classmethod
    def normalize_allowed_actor_ids(cls, values):
        result = []
        seen = set()
        for raw in values or []:
            value = str(raw).strip()
            if not value or len(value) > 180:
                raise ValueError("Actor IDs must be non-empty and 180 characters or fewer")
            if value not in seen:
                result.append(value)
                seen.add(value)
        return result

    @field_validator("allowed_pricing_models", mode="before")
    @classmethod
    def normalize_allowed_pricing_models(cls, values):
        result = []
        seen = set()
        for raw in values or []:
            value = str(raw).strip().upper()
            if value not in APIFY_PRICING_MODELS:
                raise ValueError("Unsupported Apify pricing model")
            if value not in seen:
                result.append(value)
                seen.add(value)
        if not result:
            raise ValueError("At least one pricing model must be explicitly allowed")
        return result

    @model_validator(mode="after")
    def enforce_spend_policy(self):
        paid_models = set(self.allowed_pricing_models) - {"FREE"}
        if self.free_only and paid_models:
            raise ValueError("Free-only mode can allow only FREE Actors")
        if not self.free_only and not paid_models:
            raise ValueError("Paid mode must explicitly allow at least one paid pricing model")

        # Actor Store pricing and Apify platform usage are separate cost layers.
        # FREE Actors can still incur compute, transfer, proxy and storage charges.
        if (self.max_cost_usd == 0) != (self.campaign_budget_usd == 0):
            raise ValueError("Set both the per-run cost ceiling and campaign budget, or leave both at $0")
        if self.max_cost_usd > self.campaign_budget_usd:
            raise ValueError("Per-run cost ceiling cannot exceed the total campaign budget")
        if not self.free_only and (self.max_cost_usd <= 0 or self.campaign_budget_usd <= 0):
            raise ValueError("Paid pricing models require positive per-run and campaign USD ceilings")
        return self


class ApifyExecutionPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    free_only: bool = True
    max_cost_usd: float = 0.0
    campaign_budget_usd: float = 0.0
    spent_to_date_usd: float = 0.0
    reserved_spend_usd: float = 0.0
    reserved_run_count: int = 0
    max_concurrent_runs: int = 1
    max_runtime_seconds: int = 300
    max_memory_mb: int = 1024
    max_result_items: int = 1000
    allowed_actor_ids: list[str] = Field(default_factory=list)
    allowed_pricing_models: list[str] = Field(default_factory=lambda: ["FREE"])
    execution_enabled: bool = False
    requires_explicit_approval: bool = True
    updated_by_email: str | None = None
    updated_at: datetime | None = None



class ApifyRunRequestCreate(BaseModel):
    actor_id: str = Field(min_length=5, max_length=180)
    idempotency_key: str = Field(min_length=16, max_length=100)
    request_note: str | None = Field(default=None, max_length=500)

    @field_validator("actor_id", "idempotency_key")
    @classmethod
    def trim_required_tokens(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("This field cannot be blank")
        return normalized

    @field_validator("request_note")
    @classmethod
    def trim_optional_note(cls, value: str | None) -> str | None:
        return value.strip()[:500] or None if value is not None else None


class ApifyRunApproval(BaseModel):
    approval_note: str | None = Field(default=None, max_length=500)

    @field_validator("approval_note")
    @classmethod
    def trim_approval_note(cls, value: str | None) -> str | None:
        return value.strip()[:500] or None if value is not None else None


class ApifyRunRejection(BaseModel):
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 3:
            raise ValueError("Please provide a brief rejection reason")
        return normalized[:500]


class ApifyRunRequestRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    actor_id: str
    actor_title: str
    pricing_model: str
    input_config: dict[str, Any]
    request_note: str | None = None
    status: str
    requested_cost_cap_usd: float
    reserved_cost_usd: float
    actual_cost_usd: float | None = None
    budget_overrun: bool = False
    requested_by_email: str
    approved_by_email: str | None = None
    reviewed_by_email: str | None = None
    approval_note: str | None = None
    apify_run_id: str | None = None
    created_at: datetime
    approved_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ApifySpendLedgerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    run_request_id: int
    actor_id: str
    entry_type: str
    amount_usd: float
    currency: str
    idempotency_key: str
    apify_run_id: str | None = None
    note: str | None = None
    created_by_email: str
    created_at: datetime


OUTREACH_STAGES = ("new", "contacted", "replied", "meeting", "won", "lost")


class LeadOutreachUpdate(BaseModel):
    stage: Literal["new", "contacted", "replied", "meeting", "won", "lost"]
    note: str | None = Field(default=None, max_length=2000)


class AICampaignDraftRequest(BaseModel):
    prompt: str = Field(min_length=4, max_length=400)

    @field_validator("prompt")
    @classmethod
    def strip_prompt(cls, value: str) -> str:
        value = " ".join(value.split())
        if len(value) < 4:
            raise ValueError("Describe the companies you want to find")
        return value
