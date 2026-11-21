from urllib.parse import urlsplit

import httpx

from app.services import enrichment


def test_fetch_follows_public_redirect(monkeypatch):
    monkeypatch.setattr(
        enrichment, "_is_public_url", lambda url: True
    )

    requested = []

    def handler(request):
        requested.append(str(request.url))

        if request.url.host == "www.example.com":
            return httpx.Response(
                301,
                headers={"location": "https://example.com/"},
                request=request,
            )

        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=b"<html>Company website</html>",
            request=request,
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://www.example.com/"
        )

    assert result is not None
    assert result[0] == "<html>Company website</html>"
    assert result[1] == "https://example.com/"
    assert len(requested) == 2


def test_fetch_blocks_redirect_to_private_ip(monkeypatch):
    monkeypatch.setattr(
        enrichment,
        "_is_public_url",
        lambda url: urlsplit(url).hostname != "127.0.0.1",
    )

    requested = []

    def handler(request):
        requested.append(str(request.url))

        return httpx.Response(
            302,
            headers={"location": "http://127.0.0.1/admin"},
            request=request,
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://example.com/"
        )

    assert result is None
    assert len(requested) == 1


def test_fetch_rejects_https_to_http_downgrade(monkeypatch):
    monkeypatch.setattr(
        enrichment, "_is_public_url", lambda url: True
    )

    requested = []

    def handler(request):
        requested.append(str(request.url))

        return httpx.Response(
            301,
            headers={"location": "http://example.com/"},
            request=request,
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://example.com/"
        )

    assert result is None
    assert len(requested) == 1


def test_fetch_rejects_redirect_loop(monkeypatch):
    monkeypatch.setattr(
        enrichment, "_is_public_url", lambda url: True
    )

    requested = []

    def handler(request):
        requested.append(str(request.url))

        return httpx.Response(
            302,
            headers={"location": "https://example.com/"},
            request=request,
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://example.com/"
        )

    assert result is None
    assert len(requested) == 1
