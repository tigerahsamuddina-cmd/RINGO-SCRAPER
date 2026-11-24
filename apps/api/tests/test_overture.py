import sys
from types import SimpleNamespace

import pytest

import app.services.providers.overture as overture_module
from app.services.providers.base import DiscoveryResult
from app.services.providers.overture import OvertureProvider


class FakeHttpClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeQueryConnection:
    def __init__(self, rows):
        self.rows = rows
        self.query = None
        self.parameters = None

    def execute(self, query, parameters=None):
        self.query = query
        self.parameters = parameters
        return self

    def fetchall(self):
        return self.rows


def prepare_search(monkeypatch, provider, rows, place):
    monkeypatch.setattr(
        overture_module.httpx,
        "Client",
        FakeHttpClient,
    )

    monkeypatch.setattr(
        provider._osm,
        "_geocode",
        lambda client, location: place,
    )

    connection = FakeQueryConnection(rows)

    monkeypatch.setattr(
        provider,
        "_get_connection",
        lambda: connection,
    )

    return connection


@pytest.mark.parametrize(
    "industry",
    [
        "Heating Contractors", "Air Conditioning Contractors",
        "Mechanical Contractors", "Ventilation Contractors",
        "Commercial HVAC", "Residential HVAC", "Roofing Contractors",
        "Metal Roofing", "General Contractors", "Construction Companies",
    ],
)
def test_campaign_alias_industries_have_overture_taxonomy(industry):
    assert OvertureProvider.supports_industry(industry)


@pytest.mark.parametrize(
    ("industry", "expected"),
    [
        ("HVAC", {"hvac_service"}),
        (" HVAC Contractors ", {"hvac_service"}),
        ("Heating", {"hvac_service"}),
        (" Heating and Air Conditioning ", {"hvac_service"}),
        ("Plumber", {"plumbing"}),
        ("Residential Plumbing", {"plumbing"}),
        ("Commercial Roofing", {"roofing"}),
        ("Electrical Contractors", {
            "electrical_service", "electrician", "electrical_contractor",
        }),
        ("Home Services", {
            "hvac_service", "plumbing", "roofing", "electrical_service",
            "electrician", "electrical_contractor", "contractor",
        }),
        ("ROOFING", {"roofing"}),
        ("Software Development", {"software_development"}),
        ("Marketing Agency", {"marketing_agency"}),
        ("Unknown Industry", set()),
    ],
)
def test_industry_categories(industry, expected):
    assert OvertureProvider._categories(industry) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (None, None),
        ("", None),
        ("  https://example.com  ", "https://example.com"),
        (["", " first ", "second"], "first"),
        ((" first ", "second"), "first"),
        ([], None),
        ([None, 123], None),
    ],
)
def test_first_value(values, expected):
    assert OvertureProvider._first(values) == expected


def test_unknown_industry_returns_without_geocoding(monkeypatch):
    provider = OvertureProvider()

    def unexpected_geocode(*args, **kwargs):
        pytest.fail("Unknown industries must not trigger geocoding.")

    monkeypatch.setattr(
        provider._osm,
        "_geocode",
        unexpected_geocode,
    )

    assert provider.search("Unknown Industry", "Austin, Texas", 10) == []


def test_search_maps_overture_records(monkeypatch):
    provider = OvertureProvider()

    rows = [
        (
            "ov-001",
            "Austin Heating & Air",
            0.93,
            [" https://austinheating.example "],
            ["sales@example.com", " ", None],
            [" +1 512 555 0100 ", ""],
            [
                "https://facebook.com/example",
                "https://www.linkedin.com/company/example",
            ],
            [
                {
                    "freeform": "123 Main Street",
                    "locality": "Austin",
                    "postcode": "78701",
                    "region": "US-TX",
                    "country": "US",
                }
            ],
            "open",
            "hvac_service",
            ["services", "hvac_service"],
        ),
        (
            "ov-002",
            "Austin Cooling Services",
            0.81,
            [],
            [],
            [],
            [],
            [
                {
                    "freeform": None,
                    "locality": "Austin",
                    "postcode": "78702",
                    "region": "US-TX",
                    "country": "US",
                }
            ],
            None,
            "hvac_service",
            [],
        ),
        (
            "ov-003",
            "   ",
            0.90,
            [],
            [],
            [],
            [],
            [],
            "open",
            "hvac_service",
            [],
        ),
    ]

    connection = prepare_search(
        monkeypatch,
        provider,
        rows,
        {
            "boundingbox": ["30.1", "30.5", "-97.9", "-97.5"],
        },
    )

    results = provider.search("HVAC", "Austin, Texas, USA", 999)

    assert len(results) == 2

    first = results[0]

    assert isinstance(first, DiscoveryResult)
    assert first.company_name == "Austin Heating & Air"
    assert first.website == "https://austinheating.example"
    assert first.industry == "hvac_service"
    assert first.address == "123 Main Street"
    assert first.city == "Austin"
    assert first.region == "TX"
    assert first.country == "US"
    assert first.phones == ["+1 512 555 0100"]
    assert first.emails == ["sales@example.com"]
    assert first.linkedin_url == (
        "https://www.linkedin.com/company/example"
    )
    assert first.source_name == "Overture Maps"
    assert first.source_url is None
    assert first.industry_match is True
    assert first.location_match is True
    assert "Confidence: 0.93" in first.description
    assert "Overture ID: ov-001" in first.description
    assert "services > hvac_service" in first.description

    second = results[1]

    assert second.company_name == "Austin Cooling Services"
    assert second.address == "Austin, 78702, TX, US"
    assert second.website is None
    assert second.linkedin_url is None

    assert connection.parameters == [
        -97.9,
        -97.5,
        30.1,
        30.5,
        0.45,
        "hvac_service",
        ["hvac_service"],
        ["hvac_service"],
        999,
    ]

    assert "(confidence IS NULL OR confidence >= ?)" in connection.query
    assert "taxonomy.primary IN (?)" in connection.query
    assert "list_has_any(taxonomy.alternates, ?)" in connection.query
    assert "list_has_any(taxonomy.hierarchy, ?)" in connection.query
    assert "permanently_closed" in connection.query
    assert "ORDER BY" in connection.query
    assert "array_length(websites)" in connection.query
    assert "confidence DESC" in connection.query


def test_search_rejects_missing_bounding_box(monkeypatch):
    provider = OvertureProvider()

    prepare_search(
        monkeypatch,
        provider,
        [],
        {"boundingbox": None},
    )

    with pytest.raises(
        RuntimeError,
        match="no usable bounding box",
    ):
        provider.search("HVAC", "Austin, Texas", 10)


@pytest.mark.parametrize(
    "boundingbox",
    [
        ["30.5", "30.1", "-97.9", "-97.5"],
        ["30.1", "30.5", "-97.5", "-97.9"],
    ],
)
def test_search_rejects_invalid_bounding_box(
    monkeypatch,
    boundingbox,
):
    provider = OvertureProvider()

    prepare_search(
        monkeypatch,
        provider,
        [],
        {"boundingbox": boundingbox},
    )

    with pytest.raises(
        RuntimeError,
        match="Invalid geographic bounding box",
    ):
        provider.search("HVAC", "Austin, Texas", 10)


def test_get_connection_loads_httpfs_and_attaches_once(monkeypatch):
    statements = []
    connections_created = []

    class FakeDuckDBConnection:
        def execute(self, statement):
            statements.append(statement)
            return self

    def fake_connect(**kwargs):
        assert kwargs == {"database": ":memory:"}
        connection = FakeDuckDBConnection()
        connections_created.append(connection)
        return connection

    fake_duckdb = SimpleNamespace(connect=fake_connect)

    monkeypatch.setitem(sys.modules, "duckdb", fake_duckdb)

    provider = OvertureProvider()

    first = provider._get_connection()
    second = provider._get_connection()

    assert first is second
    assert len(connections_created) == 1
    assert "LOAD httpfs" in statements
    assert "SET threads=2" in statements
    assert (
        "ATTACH 'https://stac.overturemaps.org/latest.ddb' "
        "AS overture (READ_ONLY)"
    ) in statements


def test_get_connection_installs_httpfs_when_load_fails(monkeypatch):
    statements = []

    class FakeDuckDBConnection:
        def __init__(self):
            self.load_attempts = 0

        def execute(self, statement):
            statements.append(statement)

            if statement == "LOAD httpfs":
                self.load_attempts += 1

                if self.load_attempts == 1:
                    raise RuntimeError("Extension is not installed")

            return self

    connection = FakeDuckDBConnection()

    fake_duckdb = SimpleNamespace(
        connect=lambda **kwargs: connection,
    )

    monkeypatch.setitem(sys.modules, "duckdb", fake_duckdb)

    provider = OvertureProvider()
    result = provider._get_connection()

    assert result is connection
    assert statements.count("LOAD httpfs") == 2
    assert "INSTALL httpfs" in statements
    assert "SET threads=2" in statements



def test_search_allows_state_sized_bounding_box(monkeypatch):
    provider = OvertureProvider()
    connection = prepare_search(
        monkeypatch,
        provider,
        [],
        {"boundingbox": ["25.0", "36.0", "-107.0", "-93.0"]},
    )
    assert provider.search("HVAC", "Texas, USA", 50) == []
    assert connection.query is not None


def test_search_rejects_excessively_broad_bounding_box(monkeypatch):
    provider = OvertureProvider()

    monkeypatch.setattr(
        provider._osm,
        "_geocode",
        lambda client, location: {
            "boundingbox": ["24.0", "49.0", "-125.0", "-66.0"],
        },
    )

    def unexpected_connection():
        pytest.fail("Broad searches must be rejected before DuckDB is opened.")

    monkeypatch.setattr(
        provider,
        "_get_connection",
        unexpected_connection,
    )

    with pytest.raises(RuntimeError, match="geographic area is too broad"):
        provider.search("Electrical", "United States", 25)

@pytest.mark.parametrize(
    ("industry", "expected"),
    [
        ("HVAC", True),
        ("Local service providers/Businesses", False),
        ("Repairing, Cleaning", False),
    ],
)
def test_supports_industry(industry, expected):
    assert OvertureProvider.supports_industry(industry) is expected


def test_hvac_subtrade_aliases_share_overture_category_key():
    aliases = (
        "HVAC Contractors", "Heating Contractors", "Air Conditioning Contractors",
        "Mechanical Contractors", "Ventilation Contractors",
        "Commercial HVAC", "Residential HVAC",
    )
    assert len({OvertureProvider.industry_search_key(value) for value in aliases}) == 1


def test_industry_search_key_groups_category_aliases():
    assert (
        OvertureProvider.industry_search_key("HVAC")
        == OvertureProvider.industry_search_key("Heating")
        == OvertureProvider.industry_search_key("Air Conditioning")
    )
    assert (
        OvertureProvider.industry_search_key("Roofing")
        == OvertureProvider.industry_search_key("Residential Roofing")
    )


def test_search_supports_large_result_limits_and_caps_at_one_thousand(monkeypatch):
    provider = OvertureProvider()
    connection = prepare_search(
        monkeypatch,
        provider,
        [],
        {
            "boundingbox": ["30.1", "30.5", "-97.9", "-97.5"],
        },
    )

    assert provider.search("HVAC", "Austin, Texas, USA", 1000) == []
    assert connection.parameters[-1] == 1000

    assert provider.search("HVAC", "Austin, Texas, USA", 5000) == []
    assert connection.parameters[-1] == 1000

