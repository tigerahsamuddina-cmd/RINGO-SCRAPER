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
