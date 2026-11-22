from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


def run_migrations(engine: Engine) -> None:
    """Apply small, repeatable schema migrations without deleting user data."""

    inspector = inspect(engine)
    if "campaigns" not in inspector.get_table_names():
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("campaigns")
    }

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

    from app.models.entities import CampaignApifyActor

    CampaignApifyActor.__table__.create(
        bind=engine,
        checkfirst=True,
    )
