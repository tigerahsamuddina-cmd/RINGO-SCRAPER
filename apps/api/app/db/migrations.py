from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


def run_migrations(engine: Engine) -> None:
    """Apply small, repeatable schema migrations without deleting user data."""

    inspector = inspect(engine)
    if "campaigns" not in inspector.get_table_names():
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("campaigns")
    }

    _add_lead_ai_columns(engine)
    _add_lead_outreach_columns(engine)

    if "targeting" not in columns:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "ALTER TABLE campaigns "
                    "ADD COLUMN targeting JSON NOT NULL DEFAULT '{}'"
                )
            )

    # Create the persistent GetProspect cache without deleting existing data.
    from app.models.entities import GetProspectSearchCache

    GetProspectSearchCache.__table__.create(
        bind=engine,
        checkfirst=True,
    )

    from app.models.entities import WebsiteEnrichmentCache

    WebsiteEnrichmentCache.__table__.create(
        bind=engine,
        checkfirst=True,
    )

    from app.models.entities import EmailFinderLookup

    EmailFinderLookup.__table__.create(bind=engine, checkfirst=True)

    # Add optional firmographic fields without disturbing existing prospect data.
    existing_tables = set(inspect(engine).get_table_names())
    lead_columns = (
        {column["name"] for column in inspect(engine).get_columns("leads")}
        if "leads" in existing_tables else set()
    )
    cache_columns = {column["name"] for column in inspect(engine).get_columns("website_enrichment_cache")}
    firmographic_columns = {
        "employee_count": "INTEGER",
        "employee_range": "VARCHAR(80)",
        "annual_revenue": "VARCHAR(120)",
        "founded_year": "INTEGER",
        "company_type": "VARCHAR(120)",
        "headquarters": "VARCHAR(500)",
        "firmographic_source": "VARCHAR(120)",
        "firmographic_confidence": "FLOAT",
    }
    with engine.begin() as connection:
        for column_name, column_type in firmographic_columns.items():
            if "leads" in existing_tables and column_name not in lead_columns:
                connection.execute(text(
                    f"ALTER TABLE leads ADD COLUMN {column_name} {column_type}"
                ))
            if column_name not in cache_columns:
                connection.execute(text(
                    f"ALTER TABLE website_enrichment_cache ADD COLUMN {column_name} {column_type}"
                ))

    # Public-data enrichment metadata is additive; preserve all existing leads.
    refreshed_lead_columns = {
        column["name"] for column in inspect(engine).get_columns("leads")
    } if "leads" in set(inspect(engine).get_table_names()) else set()
    if "leads" in set(inspect(engine).get_table_names()) and "public_data" not in refreshed_lead_columns:
        with engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE leads ADD COLUMN public_data JSON NOT NULL DEFAULT '{}'")
            )


    # Website-development qualification is additive; existing prospect rows remain intact.
    website_columns = {
        column["name"] for column in inspect(engine).get_columns("leads")
    } if "leads" in set(inspect(engine).get_table_names()) else set()
    website_additions = {
        "website_status": "VARCHAR(32) NOT NULL DEFAULT 'not_checked'",
        "website_status_reason": "TEXT",
        "website_checked_at": "TIMESTAMP WITH TIME ZONE",
        "website_evidence": "JSON NOT NULL DEFAULT '{}'",
    }
    if "leads" in set(inspect(engine).get_table_names()):
        with engine.begin() as connection:
            for column_name, column_type in website_additions.items():
                if column_name not in website_columns:
                    connection.execute(text(
                        f"ALTER TABLE leads ADD COLUMN {column_name} {column_type}"
                    ))

    from app.models.entities import PublicCompanyDataCache
    PublicCompanyDataCache.__table__.create(bind=engine, checkfirst=True)

    from app.models.entities import CampaignApifyExecutionPolicy

    CampaignApifyExecutionPolicy.__table__.create(
        bind=engine,
        checkfirst=True,
    )

    policy_columns = {
        column["name"]
        for column in inspect(engine).get_columns("campaign_apify_execution_policies")
    }
    if "reserved_spend_usd" not in policy_columns or "reserved_run_count" not in policy_columns:
        with engine.begin() as connection:
            if "reserved_spend_usd" not in policy_columns:
                connection.execute(
                    text(
                        "ALTER TABLE campaign_apify_execution_policies "
                        "ADD COLUMN reserved_spend_usd FLOAT NOT NULL DEFAULT 0"
                    )
                )
            if "reserved_run_count" not in policy_columns:
                connection.execute(
                    text(
                        "ALTER TABLE campaign_apify_execution_policies "
                        "ADD COLUMN reserved_run_count INTEGER NOT NULL DEFAULT 0"
                    )
                )

    from app.models.entities import CampaignApifyRunRequest, CampaignApifySpendLedger

    CampaignApifyRunRequest.__table__.create(bind=engine, checkfirst=True)
    CampaignApifySpendLedger.__table__.create(bind=engine, checkfirst=True)

    request_columns = {
        column["name"]
        for column in inspect(engine).get_columns("campaign_apify_run_requests")
    }
    with engine.begin() as connection:
        if "reviewed_by_email" not in request_columns:
            connection.execute(
                text(
                    "ALTER TABLE campaign_apify_run_requests "
                    "ADD COLUMN reviewed_by_email VARCHAR(320)"
                )
            )
        if "started_at" not in request_columns:
            timestamp_type = (
                "TIMESTAMP WITH TIME ZONE"
                if engine.dialect.name == "postgresql"
                else "DATETIME"
            )
            connection.execute(
                text(
                    "ALTER TABLE campaign_apify_run_requests "
                    f"ADD COLUMN started_at {timestamp_type}"
                )
            )

    policy_columns = {
        column["name"]
        for column in inspect(engine).get_columns("campaign_apify_execution_policies")
    }
    with engine.begin() as connection:
        for column_name in ("campaign_budget_usd", "spent_to_date_usd"):
            if column_name not in policy_columns:
                connection.execute(
                    text(
                        "ALTER TABLE campaign_apify_execution_policies "
                        f"ADD COLUMN {column_name} FLOAT NOT NULL DEFAULT 0"
                    )
                )

    from app.models.entities import CampaignApifyActor

    CampaignApifyActor.__table__.create(
        bind=engine,
        checkfirst=True,
    )

    if "leads" in set(inspect(engine).get_table_names()):
        # A 404/410 proves only that the listed URL is unavailable. It does not
        # prove that the company has no website or that the URL was its official domain.
        # Downgrade earlier classifications that were made without domain-identity proof.
        from app.models.entities import Lead

        with Session(engine) as db:
            legacy_broken = db.scalars(
                select(Lead).where(Lead.website_status == "broken_website")
            ).all()
            for lead in legacy_broken:
                evidence = dict(lead.website_evidence or {})
                verification = evidence.get("official_domain_verification", {})
                if isinstance(verification, dict) and verification.get("status") == "verified":
                    continue
                lead.website_status = "listed_url_unavailable"
                lead.website_status_reason = (
                    "The listed URL previously returned HTTP 404/410, but RINGO has not "
                    "verified that it is the company's official domain. Treat this as an "
                    "unavailable listed URL, not a confirmed broken company website."
                )
                evidence["classification_review"] = {
                    "previous_status": "broken_website",
                    "new_status": "listed_url_unavailable",
                    "reason": "A dead listed URL is not proof that the company's official website is broken.",
                }
                lead.website_evidence = evidence

            # Verified correction: Insco Distributing's current official website is
            # insco.com. The old inscohvac.com listing is obsolete; both the official
            # company site and a current public vendor-contract record identify insco.com.
            insco_leads = db.scalars(
                select(Lead).where(
                    func.lower(Lead.company_name).like("%insco distributing%"),
                    func.lower(Lead.website).like("%inscohvac.com%"),
                )
            ).all()
            for lead in insco_leads:
                previous_website = lead.website
                evidence = dict(lead.website_evidence or {})
                evidence["official_domain_verification"] = {
                    "status": "verified",
                    "official_website": "https://www.insco.com/",
                    "previous_listed_website": previous_website,
                    "verification_sources": [
                        {
                            "name": "Insco Distributing official website",
                            "url": "https://www.insco.com/",
                        },
                        {
                            "name": "Cameron County vendor contract information",
                            "url": "https://www.cameroncountytx.gov/wp-content/uploads/2026/03/1998.pdf",
                        },
                    ],
                    "note": "The official company website identifies Insco as an HVAC distributor; the public vendor record identifies INSCO Distributing Inc and lists www.insco.com.",
                    "verified_at": datetime.now(timezone.utc).isoformat(),
                }
                lead.website = "https://www.insco.com/"
                lead.domain = "insco.com"
                lead.website_status = "has_website"
                lead.website_status_reason = (
                    "Official Insco Distributing website verified at insco.com. "
                    "The previous inscohvac.com listing was obsolete."
                )
                lead.website_checked_at = datetime.now(timezone.utc)
                lead.website_evidence = evidence

            if legacy_broken or insco_leads:
                db.commit()

    actor_columns = {
        column["name"]
        for column in inspect(engine).get_columns("campaign_apify_actors")
    }
    actor_column_migrations = {
        "input_schema": "JSON",
        "input_config": "JSON NOT NULL DEFAULT '{}'",
        "input_schema_fetched_at": "VARCHAR(40)",
    }
    with engine.begin() as connection:
        for column_name, column_type in actor_column_migrations.items():
            if column_name not in actor_columns:
                connection.execute(
                    text(
                        f"ALTER TABLE campaign_apify_actors "
                        f"ADD COLUMN {column_name} {column_type}"
                    )
                )


def _add_lead_ai_columns(engine: Engine) -> None:
    """Add nullable AI analysis columns to existing lead tables."""

    inspector = inspect(engine)
    if "leads" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("leads")}
    is_postgres = engine.dialect.name == "postgresql"
    timestamp = "TIMESTAMP WITH TIME ZONE" if is_postgres else "DATETIME"
    floating = "DOUBLE PRECISION" if is_postgres else "FLOAT"

    columns = {
        "ai_industry_match": "BOOLEAN",
        "ai_confidence": floating,
        "ai_summary": "TEXT",
        "ai_fit_reason": "TEXT",
        "ai_icebreaker": "TEXT",
        "ai_model": "VARCHAR(120)",
        "ai_input_hash": "VARCHAR(64)",
        "ai_analyzed_at": timestamp,
    }

    missing = [(name, kind) for name, kind in columns.items() if name not in existing]
    if not missing:
        return

    with engine.begin() as connection:
        for name, kind in missing:
            connection.execute(text(f"ALTER TABLE leads ADD COLUMN {name} {kind} NULL"))


def _add_lead_outreach_columns(engine: Engine) -> None:
    """Add outreach pipeline columns to existing lead tables."""

    inspector = inspect(engine)
    if "leads" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("leads")}
    is_postgres = engine.dialect.name == "postgresql"
    timestamp = "TIMESTAMP WITH TIME ZONE" if is_postgres else "DATETIME"

    with engine.begin() as connection:
        if "outreach_stage" not in existing:
            connection.execute(text("ALTER TABLE leads ADD COLUMN outreach_stage VARCHAR(24) NOT NULL DEFAULT 'new'"))
        if "outreach_note" not in existing:
            connection.execute(text("ALTER TABLE leads ADD COLUMN outreach_note TEXT NULL"))
        if "outreach_updated_at" not in existing:
            connection.execute(text(f"ALTER TABLE leads ADD COLUMN outreach_updated_at {timestamp} NULL"))
