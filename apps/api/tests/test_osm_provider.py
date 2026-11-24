from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

import app.services.providers.osm as osm
from app.services.providers.osm import OpenStreetMapProvider


class SequenceClient:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def request(self, method, url, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)

        if isinstance(outcome, Exception):
            raise outcome

        return outcome


def make_response(status_code, headers=None, method="GET", url="https://example.test/"):
    request = httpx.Request(method, url)

    return httpx.Response(
        status_code,
        headers=headers or {},
        request=request,
    )


def test_request_retries_transient_status_and_respects_retry_after(monkeypatch):
    sleeps = []

    monkeypatch.setattr(osm.time, "sleep", sleeps.append)

    client = SequenceClient([
        make_response(503, {"Retry-After": "4"}),
        make_response(200),
    ])

    response = OpenStreetMapProvider()._request(
        client,
        "GET",
        "https://example.test/",
    )

    assert response.status_code == 200
    assert client.calls == 2
    assert sleeps == [4.0]


def test_request_retries_timeout_with_bounded_backoff(monkeypatch):
    sleeps = []

    monkeypatch.setattr(osm.time, "sleep", sleeps.append)

    request = httpx.Request("GET", "https://example.test/")

    client = SequenceClient([
        httpx.ReadTimeout("read timed out", request=request),
        make_response(200),
    ])

    response = OpenStreetMapProvider()._request(
        client,
        "GET",
        "https://example.test/",
    )

    assert response.status_code == 200
    assert client.calls == 2
    assert sleeps == [2.0]


def test_request_does_not_retry_permanent_http_status(monkeypatch):
    sleeps = []

    monkeypatch.setattr(osm.time, "sleep", sleeps.append)

    client = SequenceClient([
        make_response(400),
        make_response(200),
    ])

    with pytest.raises(httpx.HTTPStatusError):
        OpenStreetMapProvider()._request(
            client,
            "GET",
            "https://example.test/",
        )

    assert client.calls == 1
    assert sleeps == []


def test_retry_delay_supports_http_date():
    future = datetime.now(timezone.utc) + timedelta(seconds=5)

    response = make_response(
        503,
        {"Retry-After": format_datetime(future, usegmt=True)},
    )

    delay = OpenStreetMapProvider._retry_delay(0, response)

    assert 0 < delay <= 10


def test_overpass_requests_are_spaced_across_searches(monkeypatch):
    clock = {"now": 10.0}
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(osm.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(osm.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        osm.settings,
        "provider_min_interval_seconds",
        1.1,
    )

    OpenStreetMapProvider._last_overpass_request = 9.0
    provider = OpenStreetMapProvider()

    provider._wait_for_overpass_slot()
    provider._wait_for_overpass_slot()

    assert sleeps == [1.0, 2.0]
    assert OpenStreetMapProvider._last_overpass_request == 13.0
    OpenStreetMapProvider._last_overpass_request = 0.0


def test_search_uses_separate_overpass_request_timeout(monkeypatch):
    captured = {}

    provider = OpenStreetMapProvider()
    monkeypatch.setattr(provider, "_wait_for_overpass_slot", lambda: None)

    monkeypatch.setattr(
        osm.settings,
        "overpass_request_timeout_seconds",
        42.0,
    )

    monkeypatch.setattr(
        provider,
        "_geocode",
        lambda client, location: {
            "lat": "30.2672",
            "lon": "-97.7431",
            "name": "Austin",
            "addresstype": "city",
            "class": "place",
            "type": "city",
            "address": {
                "state": "Texas",
                "country": "USA",
            },
        },
    )

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["timeout"] = kwargs.get("timeout")
            captured["data"] = kwargs.get("data")

            return httpx.Response(
                200,
                json={"elements": []},
                request=httpx.Request(method, url),
            )

    monkeypatch.setattr(osm.httpx, "Client", FakeClient)

    results = provider.search(
        "HVAC",
        "Austin, Texas, USA",
        5,
    )

    assert results == []
    assert captured["method"] == "POST"
    assert captured["url"] == osm.settings.overpass_url
    assert captured["timeout"].read == 42.0
    assert "[timeout:25]" in captured["data"]["data"]



def test_request_stops_immediately_on_overpass_rate_limit(monkeypatch):
    client = SequenceClient([
        make_response(429, {"Retry-After": "30"}),
        make_response(200),
    ])

    with pytest.raises(
        osm.OpenStreetMapTransientError,
        match="rate limit reached",
    ):
        OpenStreetMapProvider()._request(
            client,
            "POST",
            "https://example.test/interpreter",
        )

    assert client.calls == 1



def test_trade_aliases_share_precise_osm_search_tags():
    provider = OpenStreetMapProvider()
    assert provider.supports_industry("Commercial HVAC Contractor")
    assert provider.supports_industry("Residential HVAC")
    assert provider.supports_industry("Commercial Roofing Contractor")
    assert provider.supports_industry("Metal Roofing")
    assert (
        provider.industry_search_key("HVAC")
        == provider.industry_search_key("Commercial HVAC Contractor")
        == provider.industry_search_key("Heating and Air Conditioning")
    )
    assert (
        provider.industry_search_key("Roofing")
        == provider.industry_search_key("Commercial Roofing Contractor")
        == provider.industry_search_key("Metal Roofing")
    )
    hvac_query = provider._query(30.2672, -97.7431, "Commercial HVAC Contractor", 50)
    roofing_query = provider._query(30.2672, -97.7431, "Commercial Roofing Contractor", 50)
    assert '["craft"="hvac"]' in hvac_query
    assert '["craft"="roofer"]' in roofing_query



def test_campaign_trade_aliases_are_supported_and_broad_aliases_are_not():
    provider = OpenStreetMapProvider()

    for label in (
        "HVAC Contractors", "Heating Contractors",
        "Air Conditioning Contractors", "Mechanical Contractors",
        "Ventilation Contractors", "Commercial HVAC", "Residential HVAC",
        "Roofing Contractors", "General Plumbing Contractors",
    ):
        assert provider.supports_industry(label), label

    assert not provider.supports_industry("Home Services")
    assert not provider.supports_industry("Construction")
    assert not provider.supports_industry("Unknown Industry")


def test_osm_skips_unsupported_industries_before_geocoding(monkeypatch):
    provider = OpenStreetMapProvider()

    def unexpected(*args, **kwargs):
        pytest.fail("Unsupported categories must not trigger public requests.")

    monkeypatch.setattr(provider, "_geocode", unexpected)
    assert provider.search("Home Services", "Houston, Texas, USA", 50) == []
    assert provider.search("Construction", "Houston, Texas, USA", 50) == []
