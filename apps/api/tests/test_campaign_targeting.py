import json

from sqlalchemy import create_engine, inspect, text

from app.db.migrations import run_migrations
from app.schemas.entities import CampaignCreate, CampaignTargeting


def test_campaign_targeting_defaults_are_backward_compatible():
    payload = CampaignCreate(
        name="Legacy campaign",
        industry="Information Technology",
        location="United States",
    )

    assert payload.targeting.country is None
    assert payload.targeting.states == []
    assert payload.targeting.cities == []
    assert payload.targeting.max_decision_makers_per_company == 3


def test_campaign_targeting_normalizes_and_deduplicates_lists():
    targeting = CampaignTargeting(
        country=" United States ",
        states=[" Texas ", "texas", "California"],
        cities=["Austin, Texas", " Austin, Texas "],
        keywords=[" SaaS ", "saas", "Custom software"],
    )

    assert targeting.country == "United States"
    assert targeting.states == ["Texas", "California"]
    assert targeting.cities == ["Austin, Texas"]
    assert targeting.keywords == ["SaaS", "Custom software"]


def test_existing_campaign_table_is_migrated_without_losing_rows():
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE campaigns ("
            "id INTEGER PRIMARY KEY, name VARCHAR(160) NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO campaigns (id, name) VALUES (1, 'Existing campaign')"
        ))

    run_migrations(engine)

    columns = {
        column["name"]
        for column in inspect(engine).get_columns("campaigns")
    }
    assert "targeting" in columns

    with engine.connect() as connection:
        row = connection.execute(text(
            "SELECT name, targeting FROM campaigns WHERE id = 1"
        )).one()

    assert row.name == "Existing campaign"
    assert json.loads(row.targeting) == {}

    # Running the migration again must be safe.
    run_migrations(engine)

    with engine.connect() as connection:
        count = connection.execute(
            text("SELECT COUNT(*) FROM campaigns")
        ).scalar_one()

    assert count == 1
    engine.dispose()


def test_campaign_search_locations_build_states_cities_and_zip_codes():
    from app.models import Campaign
    from app.services.discovery import _build_campaign_search_locations

    campaign = Campaign(
        name="Texas prospects",
        industry="Healthcare",
        location="United States",
        targeting={
            "country": "United States",
            "states": ["Texas"],
            "cities": ["Austin", "Dallas"],
            "zip_codes": ["78701", "75201"],
        },
    )

    assert _build_campaign_search_locations(campaign) == [
        "Austin, Texas, United States",
        "Dallas, Texas, United States",
        "78701, Texas, United States",
        "75201, Texas, United States",
    ]


def test_multiple_states_require_city_state_pairs():
    import pytest
    from app.models import Campaign
    from app.services.discovery import _build_campaign_search_locations

    campaign = Campaign(
        name="US city prospects",
        industry="Healthcare",
        location="United States",
        targeting={
            "country": "United States",
            "states": ["Texas", "California"],
            "cities": ["Austin"],
        },
    )

    with pytest.raises(ValueError, match="enter each city with its state"):
        _build_campaign_search_locations(campaign)


def test_campaign_industries_and_keyword_filters():
    from app.models import Campaign
    from app.services.discovery import (
        _campaign_search_industries,
        _matches_campaign_keywords,
    )

    campaign = Campaign(
        name="Healthcare and FinTech",
        industry="General",
        location="United States",
        targeting={
            "industries": ["Healthcare", "FinTech"],
            "sub_industries": ["Medical Software"],
            "keywords": ["clinic", "patient"],
            "excluded_keywords": ["recruitment"],
        },
    )

    assert _campaign_search_industries(campaign) == [
        "Healthcare",
        "FinTech",
        "Medical Software",
    ]

    assert _matches_campaign_keywords(
        {
            "company_name": "Austin Patient Systems",
            "industry": "Healthcare",
        },
        campaign.targeting,
    )

    assert not _matches_campaign_keywords(
        {
            "company_name": "Healthcare Recruitment Agency",
            "industry": "Healthcare",
        },
        campaign.targeting,
    )

def test_primary_industry_and_comma_separated_keywords():
    from app.models import Campaign
    from app.services.discovery import (
        _campaign_search_industries,
        _keyword_target_values,
        _matches_campaign_keywords,
    )

    targeting = {
        "industries": ["Local service providers/Businesses"],
        "sub_industries": ["Repairing, Cleaning"],
        "keywords": ["HVAC, AC"],
    }

    campaign = Campaign(
        name="Varien Tech",
        industry="HVAC",
        location="United States",
        targeting=targeting,
    )

    assert _campaign_search_industries(campaign) == [
        "HVAC",
        "Local service providers/Businesses",
        "Repairing, Cleaning",
    ]

    assert _keyword_target_values(targeting["keywords"]) == [
        "HVAC",
        "AC",
    ]

    assert _matches_campaign_keywords(
        {
            "company_name": "Austin Heating and Air",
            "industry": "hvac_service",
        },
        targeting,
    )
