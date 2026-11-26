from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON
from app.db.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    industry: Mapped[str] = mapped_column(String(100), nullable=False)
    location: Mapped[str] = mapped_column(String(180), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    targeting: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    leads: Mapped[list[Lead]] = relationship(back_populates="campaign", cascade="all, delete-orphan")
    jobs: Mapped[list[DiscoveryJob]] = relationship(back_populates="campaign", cascade="all, delete-orphan")


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("campaign_id", "dedupe_key", name="uq_lead_campaign_dedupe"),
        Index("ix_leads_campaign_score", "campaign_id", "score"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    company_name: Mapped[str] = mapped_column(String(240), nullable=False)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    website_status: Mapped[str] = mapped_column(String(32), default="not_checked", server_default=text("'not_checked'"), nullable=False)
    website_status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    website_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    website_evidence: Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'"), nullable=False)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(120), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    region: Mapped[str | None] = mapped_column(String(120), nullable=True)
    country: Mapped[str | None] = mapped_column(String(120), nullable=True)
    phones: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    emails: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    decision_makers: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    employee_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    employee_range: Mapped[str | None] = mapped_column(String(80), nullable=True)
    annual_revenue: Mapped[str | None] = mapped_column(String(120), nullable=True)
    founded_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    company_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    headquarters: Mapped[str | None] = mapped_column(String(500), nullable=True)
    firmographic_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    firmographic_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    public_data: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )
    industry_match: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    location_match: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_names: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    source_urls: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="needs_review", nullable=False)
    validation_notes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    # AI analysis (optional; empty until AI runs for this lead).
    ai_industry_match: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ai_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_fit_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_icebreaker: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ai_input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ai_analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Outreach pipeline: new -> contacted -> replied -> meeting -> won / lost
    outreach_stage: Mapped[str] = mapped_column(String(24), default="new", server_default=text("'new'"), nullable=False)
    outreach_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    outreach_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    campaign: Mapped[Campaign] = relationship(back_populates="leads")


class DiscoveryJob(Base):
    __tablename__ = "discovery_jobs"
    __table_args__ = (Index("ix_jobs_campaign_created", "campaign_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    requested_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    discovered_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inserted_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    providers_used: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    provider_logs: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    campaign: Mapped[Campaign] = relationship(back_populates="jobs")

class GetProspectSearchCache(Base):
    """Persistent cross-campaign cache for people search providers.

    Provider identity is included in criteria_key so PDL and GetProspect records
    can never share cache entries.
    """

    __tablename__ = "getprospect_search_cache"
    __table_args__ = (
        UniqueConstraint(
            "domain",
            "company_key",
            "criteria_key",
            name="uq_getprospect_cache_account_criteria",
        ),
        Index("ix_getprospect_cache_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    company_key: Mapped[str] = mapped_column(String(500), nullable=False)
    criteria_key: Mapped[str] = mapped_column(String(64), nullable=False)
    people: Mapped[list] = mapped_column(
        JSON,
        default=list,
        server_default=text("'[]'"),
        nullable=False,
    )
    searched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

class WebsiteEnrichmentCache(Base):
    """Persistent cache of publicly extracted company website information."""

    __tablename__ = "website_enrichment_cache"
    __table_args__ = (
        UniqueConstraint(
            "domain",
            "company_key",
            name="uq_website_cache_domain_company",
        ),
        Index("ix_website_cache_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    company_key: Mapped[str] = mapped_column(String(500), nullable=False)
    emails: Mapped[list] = mapped_column(
        JSON, default=list, server_default=text("'[]'"), nullable=False
    )
    phones: Mapped[list] = mapped_column(
        JSON, default=list, server_default=text("'[]'"), nullable=False
    )
    decision_makers: Mapped[list] = mapped_column(
        JSON, default=list, server_default=text("'[]'"), nullable=False
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    employee_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    employee_range: Mapped[str | None] = mapped_column(String(80), nullable=True)
    annual_revenue: Mapped[str | None] = mapped_column(String(120), nullable=True)
    founded_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    company_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    headquarters: Mapped[str | None] = mapped_column(String(500), nullable=True)
    firmographic_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    firmographic_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow,
        onupdate=utcnow, nullable=False
    )


class EmailFinderLookup(Base):
    """Privacy-minimised operational record for a user-selected email lookup."""

    __tablename__ = "email_finder_lookups"
    __table_args__ = (
        Index("ix_email_finder_lookups_created_at", "created_at"),
        Index("ix_email_finder_lookups_provider_created", "provider", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    lead_id: Mapped[int] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE"), nullable=False
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    cached: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    estimated_credits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_credits_max: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(500), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_user_session_token_hash"),
        Index("ix_user_sessions_user_expiry", "user_id", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Invitation(Base):
    __tablename__ = "user_invitations"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_user_invitation_token_hash"),
        Index("ix_user_invitations_email_expiry", "email", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)



class CampaignApifyActor(Base):
    """An Actor shortlisted for a campaign. This record never authorizes execution."""

    __tablename__ = "campaign_apify_actors"
    __table_args__ = (
        UniqueConstraint("campaign_id", "actor_id", name="uq_campaign_apify_actor"),
        Index("ix_campaign_apify_actors_campaign_created", "campaign_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[str] = mapped_column(String(180), nullable=False)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    username: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    actor_url: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    categories: Mapped[list] = mapped_column(
        JSON, default=list, server_default=text("'[]'"), nullable=False
    )
    pricing_model: Mapped[str] = mapped_column(String(40), default="UNKNOWN", nullable=False)
    total_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_users: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    modified_at: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    input_schema: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    input_config: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )
    input_schema_fetched_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class CampaignApifyExecutionPolicy(Base):
    """Owner-managed cost and resource policy. This record never starts an Actor."""

    __tablename__ = "campaign_apify_execution_policies"
    __table_args__ = (
        UniqueConstraint("campaign_id", name="uq_campaign_apify_execution_policy"),
        Index("ix_campaign_apify_execution_policy_campaign", "campaign_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    free_only: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    max_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"), nullable=False)
    campaign_budget_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"), nullable=False)
    spent_to_date_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"), nullable=False)
    reserved_spend_usd: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"), nullable=False)
    reserved_run_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    max_concurrent_runs: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"), nullable=False)
    max_runtime_seconds: Mapped[int] = mapped_column(Integer, default=300, server_default=text("300"), nullable=False)
    max_memory_mb: Mapped[int] = mapped_column(Integer, default=1024, server_default=text("1024"), nullable=False)
    max_result_items: Mapped[int] = mapped_column(Integer, default=1000, server_default=text("1000"), nullable=False)
    allowed_actor_ids: Mapped[list] = mapped_column(
        JSON, default=list, server_default=text("'[]'"), nullable=False
    )
    allowed_pricing_models: Mapped[list] = mapped_column(
        JSON, default=lambda: ["FREE"], server_default=text("'[\"FREE\"]'"), nullable=False
    )
    # This latch is deliberately not editable through the policy API.
    execution_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    updated_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )



class CampaignApifyRunRequest(Base):
    """An owner-reviewed Actor run intent. APPROVED_STAGED is not executable."""

    __tablename__ = "campaign_apify_run_requests"
    __table_args__ = (
        UniqueConstraint("campaign_id", "idempotency_key", name="uq_campaign_apify_request_idempotency"),
        Index("ix_campaign_apify_requests_campaign_status", "campaign_id", "status"),
        Index("ix_campaign_apify_requests_created", "campaign_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[str] = mapped_column(String(180), nullable=False)
    actor_title: Mapped[str] = mapped_column(String(180), nullable=False)
    pricing_model: Mapped[str] = mapped_column(String(40), nullable=False)
    input_config: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )
    request_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING_APPROVAL", nullable=False)
    requested_cost_cap_usd: Mapped[float] = mapped_column(Numeric(14, 6), default=0, nullable=False)
    reserved_cost_usd: Mapped[float] = mapped_column(Numeric(14, 6), default=0, nullable=False)
    actual_cost_usd: Mapped[float | None] = mapped_column(Numeric(14, 6), nullable=True)
    budget_overrun: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    requested_by_email: Mapped[str] = mapped_column(String(320), nullable=False)
    approved_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    reviewed_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    approval_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    apify_run_id: Mapped[str | None] = mapped_column(String(120), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class CampaignApifySpendLedger(Base):
    """Append-only Apify reservation and actual-cost accounting events."""

    __tablename__ = "campaign_apify_spend_ledger"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_apify_spend_ledger_idempotency"),
        Index("ix_apify_spend_ledger_campaign_created", "campaign_id", "created_at"),
        Index("ix_apify_spend_ledger_request", "run_request_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    run_request_id: Mapped[int] = mapped_column(
        ForeignKey("campaign_apify_run_requests.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[str] = mapped_column(String(180), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False)
    amount_usd: Mapped[float] = mapped_column(Numeric(14, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default=text("'USD'"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)
    apify_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_email: Mapped[str] = mapped_column(String(320), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class CampaignApifyDatasetItem(Base):
    """Auditable raw Actor dataset item with an idempotent lead-import outcome."""

    __tablename__ = "campaign_apify_dataset_items"
    __table_args__ = (
        UniqueConstraint("run_request_id", "item_key", name="uq_apify_dataset_request_item"),
        Index("ix_apify_dataset_items_campaign_status", "campaign_id", "import_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False
    )
    run_request_id: Mapped[int] = mapped_column(
        ForeignKey("campaign_apify_run_requests.id", ondelete="CASCADE"), nullable=False
    )
    item_key: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    normalized_dedupe_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    imported_lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id", ondelete="SET NULL"), nullable=True
    )
    import_status: Mapped[str] = mapped_column(
        String(24), default="PENDING", server_default=text("'PENDING'"), nullable=False
    )
    import_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class ApifyWorkerHeartbeat(Base):
    """Singleton heartbeat used to detect whether the isolated Actor worker is alive."""

    __tablename__ = "apify_worker_heartbeat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    execution_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    api_token_configured: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_result: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )


class PublicCompanyDataCache(Base):
    """Thirty-day cache for free public-company and government-record lookups."""

    __tablename__ = "public_company_data_cache"
    identity_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict] = mapped_column(
        JSON, default=dict, server_default=text("'{}'"), nullable=False
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow,
        onupdate=utcnow, nullable=False
    )


class AIUsageDaily(Base):
    """Per-day request counters for each free AI model (powers the usage meter)."""

    __tablename__ = "ai_usage_daily"
    __table_args__ = (UniqueConstraint("day", "model", name="uq_ai_usage_day_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # YYYY-MM-DD (UTC)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(160), nullable=False)
    requests: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class ClientProfile(Base):
    """Who we hunt signals for: RINGO itself or one of its B2B clients."""

    __tablename__ = "client_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    offer: Mapped[str | None] = mapped_column(Text, nullable=True)
    icp: Mapped[str | None] = mapped_column(Text, nullable=True)
    signal_types: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    keywords: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    locations: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_self: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Signal(Base):
    """A dated buying signal found on the public web for one company."""

    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint("client_id", "dedupe_key", name="uq_signal_client_dedupe"),
        Index("ix_signals_client_created", "client_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client_profiles.id", ondelete="CASCADE"), nullable=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(String(400), nullable=False)
    company: Mapped[str] = mapped_column(String(240), nullable=False)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(180), nullable=True)
    signal_type: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    why_relevant: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    source: Mapped[str | None] = mapped_column(String(160), nullable=True)
    published: Mapped[str | None] = mapped_column(String(40), nullable=True)
    strength: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="new", server_default=text("'new'"), nullable=False)
    found_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Mailbox(Base):
    """A connected sending inbox (Gmail, Outlook or SMTP/IMAP). Secrets are encrypted."""

    __tablename__ = "mailboxes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)  # gmail | outlook | smtp
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted JSON credentials
    settings: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # smtp host/port etc. (no secrets)
    daily_limit: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    min_gap_seconds: Mapped[int] = mapped_column(Integer, default=150, nullable=False)
    sent_today: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active | paused | error
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class OutreachSequence(Base):
    """An email sequence: who to write to, what to pitch, which inboxes and follow-up steps."""

    __tablename__ = "outreach_sequences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client_profiles.id", ondelete="SET NULL"), nullable=True)
    brief: Mapped[str | None] = mapped_column(Text, nullable=True)
    sender_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    footer: Mapped[str | None] = mapped_column(Text, nullable=True)
    title_keywords: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    use_company_emails: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    mailbox_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    steps: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # [{"wait_days": 0, "goal": "..."}]
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active | paused | archived
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class OutreachMessage(Base):
    """One email to one prospect for one step. Nothing is sent before a person approves it."""

    __tablename__ = "outreach_messages"
    __table_args__ = (
        UniqueConstraint("sequence_id", "to_email", "step", name="uq_outreach_seq_email_step"),
        Index("ix_outreach_status_scheduled", "status", "scheduled_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sequence_id: Mapped[int] = mapped_column(ForeignKey("outreach_sequences.id", ondelete="CASCADE"), nullable=False)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    step: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    to_email: Mapped[str] = mapped_column(String(320), nullable=False)
    to_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    to_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company: Mapped[str | None] = mapped_column(String(240), nullable=True)
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # draft -> approved (queued) -> sent | failed ; replied | bounced | skipped | stopped
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    verification: Mapped[str | None] = mapped_column(String(20), nullable=True)  # valid | risky | invalid | unknown
    verification_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mailbox_id: Mapped[int | None] = mapped_column(ForeignKey("mailboxes.id", ondelete="SET NULL"), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    thread_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    rfc_message_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reply_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Suppression(Base):
    """Do-not-contact list: unsubscribes, bounces, replies asking to stop, manual blocks."""

    __tablename__ = "suppressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)  # email or @domain
    reason: Mapped[str] = mapped_column(String(40), default="manual", nullable=False)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EmailCheck(Base):
    """Cached verification result for an address."""

    __tablename__ = "email_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    result: Mapped[str] = mapped_column(String(20), nullable=False)  # valid | risky | invalid | unknown
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CrmLink(Base):
    """One contact sent from RINGO SCRAPER to RINGO CRM (one scraper company can become several CRM leads)."""

    __tablename__ = "crm_links"
    __table_args__ = (
        UniqueConstraint("lead_id", "person_key", "crm_client_id", name="uq_crm_link_person_client"),
        Index("ix_crm_links_crm_lead", "crm_lead_id"),
        Index("ix_crm_links_email", "email"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), nullable=False)
    person_key: Mapped[str] = mapped_column(String(320), nullable=False)  # email, name:<name> or main
    contact_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    crm_lead_id: Mapped[str] = mapped_column(String(64), nullable=False)
    crm_client_id: Mapped[str] = mapped_column(String(64), nullable=False)
    crm_client_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    crm_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    crm_temperature: Mapped[str | None] = mapped_column(String(20), nullable=True)
    crm_do_not_call: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    crm_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    crm_assigned_to: Mapped[str | None] = mapped_column(String(200), nullable=True)
    replies_logged: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # outreach message ids
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ============================================================== Autopilot (goal -> meetings)

class AutopilotMission(Base):
    """One goal ("book 10 meetings with roofers in Miami for X") that RINGO runs day by day.

    Nothing is sent without a person approving it: Autopilot only finds, checks and drafts.
    """

    __tablename__ = "autopilot_missions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    goal_text: Mapped[str] = mapped_column(Text, nullable=False)
    # draft -> running <-> paused -> done | stopped
    status: Mapped[str] = mapped_column(String(20), default="draft", nullable=False)
    target_meetings: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    deadline: Mapped[str | None] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD
    plan: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # editable plan (see autopilot.py)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client_profiles.id", ondelete="SET NULL"), nullable=True)
    angles: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # [{key,name,pitch,sequence_id,weight,paused}]
    state: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # working memory (searched ids, rates…)
    busy: Mapped[str | None] = mapped_column(String(160), nullable=True)  # what it is doing right now
    last_daily_run: Mapped[str | None] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD (prospect time)
    created_by_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    launched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class AutopilotEvent(Base):
    """'What Autopilot did' log line."""

    __tablename__ = "autopilot_events"
    __table_args__ = (Index("ix_autopilot_events_mission", "mission_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("autopilot_missions.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)  # found|people|wrote|sent|reply|meeting|learned|...
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AutopilotBatch(Base):
    """A daily batch of drafted first emails waiting for approval."""

    __tablename__ = "autopilot_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("autopilot_missions.id", ondelete="CASCADE"), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    message_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)  # pending|approved|rejected
    approved_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutopilotReply(Base):
    """A prospect's reply, sorted by AI, with a suggested answer waiting for approval."""

    __tablename__ = "autopilot_replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("autopilot_missions.id", ondelete="CASCADE"), nullable=False)
    message_id: Mapped[int] = mapped_column(ForeignKey("outreach_messages.id", ondelete="CASCADE"), nullable=False, unique=True)
    # interested|question|meeting_time|not_now|not_interested|out_of_office|referral|unsubscribe|other
    category: Mapped[str] = mapped_column(String(30), default="other", nullable=False)
    summary: Mapped[str | None] = mapped_column(String(400), nullable=True)
    proposed_time: Mapped[str | None] = mapped_column(String(40), nullable=True)  # ISO time the prospect agreed to
    slots: Mapped[list] = mapped_column(JSON, default=list, nullable=False)  # ISO starts offered in the draft
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)  # pending|sent|dismissed|failed|info
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutopilotDecision(Base):
    """Something Autopilot wants to change. It always asks first."""

    __tablename__ = "autopilot_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("autopilot_missions.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)  # angle_shift|expand_area|confirm_meeting|goal_reached
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)  # pending|accepted|rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutopilotMeeting(Base):
    """A booked meeting (from a Cal.com booking or a reply the team confirmed)."""

    __tablename__ = "autopilot_meetings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mission_id: Mapped[int | None] = mapped_column(ForeignKey("autopilot_missions.id", ondelete="SET NULL"), nullable=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"), nullable=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("outreach_messages.id", ondelete="SET NULL"), nullable=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company: Mapped[str | None] = mapped_column(String(240), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="reply", nullable=False)  # calcom|reply|manual
    calendar_provider: Mapped[str | None] = mapped_column(String(20), nullable=True)  # google|zoho|calcom
    video_provider: Mapped[str | None] = mapped_column(String(20), nullable=True)  # meet|zoom|zoho|calcom
    event_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    join_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True, unique=True)  # cal.com booking uid
    status: Mapped[str] = mapped_column(String(20), default="booked", nullable=False)  # booked|cancelled|done|no_show
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    crm_logged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class CalendarConnection(Base):
    """Google Calendar, Zoom or Zoho Calendar account used to check free times and book meetings."""

    __tablename__ = "calendar_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)  # google | zoom | zoho
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypted OAuth tokens
    settings: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)  # calendar id, api host (no secrets)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active | error
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
