from app.core.config import settings
from app.services.providers.geoapify import GeoapifyProvider


def test_geoapify_resolves_country_into_administrative_areas(monkeypatch):
    provider = GeoapifyProvider()
    monkeypatch.setattr(settings, "geoapify_api_key", "test-key")

    def fake_get_json(client, endpoint, params):
        if endpoint == provider.geocode_endpoint:
            return {
                "results": [{
                    "name": "United States",
                    "place_id": "country-1",
                    "result_type": "country",
                }]
            }

        return {
            "features": [
                {"properties": {"name": "Texas", "place_id": "state-1"}},
                {"properties": {"name": "California", "place_id": "state-2"}},
            ]
        }

    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    areas = provider._resolve_areas(object(), "United States")

    assert len(areas) == 2
    assert [area[0] for area in areas] == ["Texas", "California"]
    assert [area[1] for area in areas] == ["state-1", "state-2"]


def test_geoapify_paginates_and_filters_results(monkeypatch):
    provider = GeoapifyProvider()
    monkeypatch.setattr(settings, "geoapify_api_key", "test-key")

    calls = []

    def feature(name, place_id, category):
        return {
            "properties": {
                "name": name,
                "place_id": place_id,
                "categories": [category],
                "datasource": {"raw": {}},
            },
            "geometry": {"coordinates": [-95.36, 29.76]},
        }

    def fake_get_json(client, endpoint, params):
        if endpoint == provider.geocode_endpoint:
            return {
                "results": [{
                    "name": "Houston",
                    "place_id": "houston-1",
                    "result_type": "city",
                }]
            }

        calls.append((params["offset"], params["limit"]))

        if params["offset"] == 0:
            return {
                "features": [
                    feature("Acme HVAC", "p1", "service.hvac"),
                    feature("Coffee Shop", "p2", "catering.cafe"),
                    feature("Beta HVAC", "p3", "service.hvac"),
                ]
            }

        return {
            "features": [
                feature("Gamma HVAC", "p4", "service.hvac")
            ]
        }

    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    results = provider.search("HVAC", "Houston, TX, USA", 3)

    assert len(results) == 3
    assert [item.company_name for item in results] == [
        "Acme HVAC",
        "Beta HVAC",
        "Gamma HVAC",
    ]
    assert calls == [(0, 3), (3, 1)]


def test_geoapify_recognizes_it_office_category():
    from app.services.providers.geoapify import INDUSTRY_TERMS

    assert "office.it" in INDUSTRY_TERMS["information technology"]
    assert "office.it" in INDUSTRY_TERMS["it services"]


def test_geoapify_handles_numeric_company_names():
    provider = GeoapifyProvider()

    feature = {
        "properties": {
            "name": 12345,
        }
    }

    result = provider._parse_feature(
        feature,
        "HVAC",
        ("hvac",),
    )

    assert result is None
