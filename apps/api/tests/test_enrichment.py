from app.services.enrichment import _parse_page, _is_public_url


def test_company_website_extracts_public_contacts_and_executives():
    html = """
    <html>
    <head>
      <meta name="description" content="Managed IT services in Houston">
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Organization",
        "founder": {
          "@type": "Person",
          "name": "Jane Smith",
          "jobTitle": "CEO"
        }
      }
      </script>
    </head>
    <body>
      <a href="mailto:info@acme.test">Email us</a>
      <a href="tel:+17135550100">Call us</a>
      <a href="/contact-us">Contact</a>
      <p>Contact sales@acme.test for business services.</p>
    </body>
    </html>
    """

    result = _parse_page(
        "https://acme.test",
        html,
    )

    assert "info@acme.test" in result["emails"]
    assert "sales@acme.test" in result["emails"]
    assert "+17135550100" in result["phones"]
    assert result["description"] == "Managed IT services in Houston"
    assert result["decision_makers"][0]["name"] == "Jane Smith"
    assert result["decision_makers"][0]["title"] == "CEO"
    assert result["contact_url"] == "https://acme.test/contact-us"


def test_company_website_does_not_collect_unrelated_people():
    html = """
    <script type="application/ld+json">
    {
      "@type": "Person",
      "name": "John Smith",
      "jobTitle": "Photographer"
    }
    </script>
    """

    result = _parse_page("https://acme.test", html)

    assert result["decision_makers"] == []


def test_website_enrichment_rejects_local_and_non_http_urls():
    assert not _is_public_url("http://127.0.0.1")
    assert not _is_public_url("http://localhost")
    assert not _is_public_url("file:///etc/passwd")
    assert not _is_public_url("javascript:alert(1)")
    assert not _is_public_url("http://192.168.1.1")
