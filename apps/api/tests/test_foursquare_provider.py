import httpx

import app.services.providers.foursquare as foursquare_module
from app.core.config import settings
from app.services.providers.foursquare import FoursquareProvider


class FakeFoursquareClient:
    responses = []
    def __init__(self, **kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc_value, traceback):
        return False
    def get(self, url, params):
        payload = self.responses.pop(0)
        return httpx.Response(200, json=payload, request=httpx.Request("GET", url))


def test_foursquare_expands_hvac_queries_and_deduplicates(monkeypatch):
    FakeFoursquareClient.responses = [
        {"results": [{
            "fsq_place_id": "fsq-1",
            "name": "Austin Climate Company",
            "categories": [{"name": "HVAC Contractor"}],
            "location": {"locality": "Austin", "region": "TX"},
        }]},
        {"results": [
            {
                "fsq_place_id": "fsq-1",
                "name": "Austin Climate Company",
                "categories": [{"name": "HVAC Contractor"}],
                "location": {"locality": "Austin", "region": "TX"},
            },
            {
                "fsq_place_id": "fsq-2",
                "name": "Central Heating and Cooling",
                "categories": [{"name": "Heating Contractor"}],
                "location": {"locality": "Austin", "region": "TX"},
            },
        ]},
    ]
    calls = []
    class TrackingClient(FakeFoursquareClient):
        def get(self, url, params):
            calls.append(dict(params))
            return super().get(url, params)

    monkeypatch.setattr(foursquare_module.httpx, "Client", TrackingClient)
    monkeypatch.setattr(settings, "foursquare_api_key", "test-key")
    results = FoursquareProvider().search("HVAC", "Austin, TX, USA", 2)
    assert [item.company_name for item in results] == [
        "Austin Climate Company", "Central Heating and Cooling",
    ]
    assert len(calls) == 2
    assert calls[0]["query"] == "hvac"
    assert calls[1]["query"] == "heating and air conditioning"



def test_foursquare_campaign_aliases_share_query_groups():
    aliases = (
        "HVAC Contractors", "Heating Contractors", "Air Conditioning Contractors",
        "Mechanical Contractors", "Ventilation Contractors",
        "Commercial HVAC", "Residential HVAC",
    )
    assert len({FoursquareProvider.industry_search_key(item) for item in aliases}) == 1
    assert FoursquareProvider.industry_search_key("Home Services") == (
        FoursquareProvider.industry_search_key("Home Repair")
    )
    assert FoursquareProvider.industry_search_key("Construction") == (
        FoursquareProvider.industry_search_key("General Contractors")
    )


def test_foursquare_401_is_reported_without_retry(monkeypatch):
    from app.services.providers.foursquare import FoursquareAuthenticationError
    import pytest

    calls = []

    class UnauthorizedClient:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_value, traceback):
            return False
        def get(self, url, params):
            calls.append(dict(params))
            return httpx.Response(401, request=httpx.Request("GET", url))

    monkeypatch.setattr(foursquare_module.httpx, "Client", UnauthorizedClient)
    monkeypatch.setattr(settings, "foursquare_api_key", "bad-service-key")

    with pytest.raises(FoursquareAuthenticationError, match="HTTP 401"):
        FoursquareProvider().search("HVAC Contractors", "Houston, TX, USA", 50)

    assert len(calls) == 1


def test_foursquare_retries_remote_protocol_errors(monkeypatch):
    request = httpx.Request("GET", "https://places-api.foursquare.com/places/search")
    calls = []

    class FlakyClient:
        def get(self, url, params):
            calls.append(dict(params))
            if len(calls) < 3:
                raise httpx.RemoteProtocolError("peer closed connection", request=request)
            return httpx.Response(
                200,
                json={"results": []},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(foursquare_module.time, "sleep", lambda seconds: None)
    assert FoursquareProvider()._request(FlakyClient(), {"query": "hvac"}) == {"results": []}
    assert len(calls) == 3
