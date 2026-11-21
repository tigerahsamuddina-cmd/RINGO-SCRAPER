import httpx
import pytest

from app.services.providers.geoapify import GeoapifyProvider


ENDPOINT = "https://api.geoapify.com/v1/geocode/search"


def test_geoapify_http_error_reports_status_without_api_key():
    request = httpx.Request(
        "GET",
        f"{ENDPOINT}?apiKey=private-test-key",
    )
    response = httpx.Response(403, request=request)

    class Client:
        def get(self, *args, **kwargs):
            response.raise_for_status()

    with pytest.raises(RuntimeError) as error:
        GeoapifyProvider()._get_json(
            Client(), ENDPOINT, {"apiKey": "private-test-key"}
        )

    assert "HTTP 403" in str(error.value)
    assert "/v1/geocode/search" in str(error.value)
    assert "private-test-key" not in str(error.value)


def test_geoapify_connection_error_is_identified():
    request = httpx.Request(
        "GET",
        f"{ENDPOINT}?apiKey=private-test-key",
    )

    class Client:
        def get(self, *args, **kwargs):
            raise httpx.ConnectError("Connection failed", request=request)

    with pytest.raises(RuntimeError) as error:
        GeoapifyProvider()._get_json(
            Client(), ENDPOINT, {"apiKey": "private-test-key"}
        )

    assert "ConnectError" in str(error.value)
    assert "private-test-key" not in str(error.value)


def test_geoapify_timeout_is_identified():
    request = httpx.Request(
        "GET",
        f"{ENDPOINT}?apiKey=private-test-key",
    )

    class Client:
        def get(self, *args, **kwargs):
            raise httpx.ReadTimeout("Request timed out", request=request)

    with pytest.raises(RuntimeError) as error:
        GeoapifyProvider()._get_json(
            Client(), ENDPOINT, {"apiKey": "private-test-key"}
        )

    assert "ReadTimeout" in str(error.value)
    assert "timed out" in str(error.value)
