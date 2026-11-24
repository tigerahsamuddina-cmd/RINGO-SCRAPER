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


def test_geoapify_paginates_with_useful_pages_and_filters_results(monkeypatch):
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
                    feature(f"Coffee Shop {index}", f"cafe-{index}", "catering.cafe")
                    for index in range(20)
                ]
            }

        return {
            "features": [
                feature("Acme Electric", "p21", "service.electrician"),
                feature("Beta Electric", "p22", "service.electrician"),
                feature("Gamma Electric", "p23", "service.electrician"),
            ]
        }

    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    results = provider.search("Electrical", "Houston, TX, USA", 3)

    assert [item.company_name for item in results] == [
        "Acme Electric",
        "Beta Electric",
        "Gamma Electric",
    ]
    # A small requested limit must still fetch a useful page, never one
    # unrelated place per HTTP request.
    assert calls == [(0, 20), (20, 20)]


def test_geoapify_caps_pagination_when_no_matching_places_exist(monkeypatch):
    provider = GeoapifyProvider()
    calls = []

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
        return {
            "features": [
                {
                    "properties": {
                        "name": f"Unrelated place {index}",
                        "place_id": f"unrelated-{params['offset']}-{index}",
                        "categories": ["catering.cafe"],
                        "datasource": {"raw": {}},
                    }
                }
                for index in range(params["limit"])
            ]
        }

    monkeypatch.setattr(settings, "geoapify_api_key", "test-key")
    monkeypatch.setattr(provider, "_get_json", fake_get_json)

    assert provider.search("Electrical", "Houston, TX, USA", 1) == []
    assert calls == [(0, 20), (20, 20), (40, 20), (60, 20)]


def test_geoapify_only_claims_supported_industries():
    assert GeoapifyProvider.supports_industry("Electrical")
    assert GeoapifyProvider.supports_industry("Electrical Contractor")
    assert GeoapifyProvider.supports_industry("Electrical Contractors")
    assert GeoapifyProvider.supports_industry("service.electrician")
    assert GeoapifyProvider.industry_search_key("Electrical Contractors") == "service.electrician"
    assert GeoapifyProvider.industry_search_key("service.electrician") == "service.electrician"
    assert GeoapifyProvider.supports_industry("IT Services")
    assert not GeoapifyProvider.supports_industry("HVAC")
    assert not GeoapifyProvider.supports_industry("Roofing")
    assert not GeoapifyProvider.supports_industry("Plumbing")
    assert GeoapifyProvider.industry_search_key("Electrical") == (
        GeoapifyProvider.industry_search_key("Electrician")
    )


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
