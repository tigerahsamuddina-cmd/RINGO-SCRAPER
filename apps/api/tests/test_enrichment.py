import httpx
from urllib.parse import urlsplit

import app.services.enrichment as enrichment
from app.core.config import Settings
from app.services.enrichment import _parse_page, _is_public_url

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.session import Base
from app.models.entities import WebsiteEnrichmentCache



def test_default_website_enrichment_limit_covers_standard_discovery_run():
    settings = Settings(_env_file=None)
    assert settings.website_enrichment_max_leads == 50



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
      <a href="mailto:info@acme-validation.com">Email us</a>
      <a href="tel:+17135550100">Call us</a>
      <a href="/contact-us">Contact</a>
      <p>Contact sales@acme-validation.com for business services.</p>
    </body>
    </html>
    """

    result = _parse_page(
        "https://acme.test",
        html,
    )

    assert "info@acme-validation.com" in result["emails"]
    assert "sales@acme-validation.com" in result["emails"]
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

def test_html_leadership_extracts_unicode_person_names():
    html = """
    <html>
    <body>
        <h2>Jos\u00e9 O'Connor</h2>
        <p>Chief Executive Officer</p>

        <h2>Jean-Luc Picard</h2>
        <p>Founder</p>
    </body>
    </html>
    """

    result = _parse_page("https://acme.test/team", html)

    names = {
        person["name"]
        for person in result["decision_makers"]
    }

    assert "Jos\u00e9 O'Connor" in names
    assert "Jean-Luc Picard" in names


def test_home_services_website_extracts_service_manager_as_decision_maker():
    html = """
    <html><body>
      <h2>Maria Lopez</h2>
      <p>Service Manager</p>
      <h2>Daniel Reed</h2>
      <p>Director of Operations</p>
    </body></html>
    """
    result = _parse_page("https://local-hvac.example/our-team", html)

    found = {
        (person["name"], person["title"])
        for person in result["decision_makers"]
    }
    assert ("Maria Lopez", "Service Manager") in found
    assert ("Daniel Reed", "Director of Operations") in found


def test_enrich_one_uses_common_leadership_paths(monkeypatch):
    requests = []
    request_user_agents = []

    homepage = """
    <html>
    <body>
        <h1>Acme</h1>
        <p>Welcome to our company.</p>
    </body>
    </html>
    """

    leadership = """
    <html>
    <body>
        <h2>Jane Smith</h2>
        <p>CEO</p>
    </body>
    </html>
    """

    def handler(request):
        requests.append(request.url.path)
        request_user_agents.append(request.headers.get('user-agent'))

        if request.url.path == "/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=homepage,
                request=request,
            )

        if request.url.path == "/leadership":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=leadership,
                request=request,
            )

        return httpx.Response(404, request=request)

    real_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(
        enrichment.httpx,
        "Client",
        mock_client,
    )

    # Keep the test independent of external DNS and network access.
    monkeypatch.setattr(
        enrichment,
        "_is_public_url",
        lambda url: True,
    )

    result = enrichment._enrich_one({
        "website": "https://acme.test",
    })

    assert "/leadership" in requests
    assert request_user_agents
    assert all(
        agent == enrichment.settings.website_enrichment_user_agent
        for agent in request_user_agents
    )
    assert "Jane Smith" in {
        person["name"]
        for person in result["decision_makers"]
    }

    metadata_requests = {
        "/robots.txt",
        "/sitemap.xml",
    }
    page_requests = [
        path for path in requests
        if path not in metadata_requests
        and not path.endswith(".xml")
    ]
    assert len(page_requests) <= enrichment.MAX_PAGES_PER_WEBSITE


def test_candidate_contact_urls_keep_discovered_links_first():
    result = enrichment._candidate_contact_urls(
        "https://acme.test",
        [
            "https://acme.test/contact",
            "https://external.test/team",
        ],
    )

    assert result[0] == "https://acme.test/contact"
    assert all(
        enrichment._same_host("https://acme.test", url)
        for url in result
    )

    paths = {
        urlsplit(url).path
        for url in result
    }

    assert "/leadership" in paths
    assert "/our-team" in paths

def _website_cache_test_database():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _enable_website_cache(monkeypatch):
    monkeypatch.setattr(enrichment.settings, "website_enrichment_enabled", True)
    monkeypatch.setattr(enrichment.settings, "website_enrichment_max_leads", 12)
    monkeypatch.setattr(enrichment.settings, "website_enrichment_cache_ttl_days", 30)


def test_website_cache_reuses_results_across_sessions(monkeypatch):
    _enable_website_cache(monkeypatch)
    calls = []

    def fake_enrich(candidate):
        calls.append(candidate["company_name"])
        return {
            "emails": ["owner@acme-validation.com"],
            "phones": ["2815550100"],
            "decision_makers": [{
                "name": "Jane Smith",
                "title": "CEO",
                "confidence": 0.84,
            }],
            "description": "HVAC company services.",
            "employee_count": 8,
            "employee_range": "1–10",
            "firmographic_source": "Company website · Schema.org",
            "firmographic_confidence": 0.95,
        }

    monkeypatch.setattr(enrichment, "_enrich_one", fake_enrich)
    engine, factory = _website_cache_test_database()

    first = {
        "company_name": "Acme LLC",
        "website": "https://www.acme.test",
        "emails": [],
        "phones": [],
        "decision_makers": [],
    }

    with factory() as db:
        report1 = enrichment.enrich_candidates([first], db=db)
        db.commit()

    assert report1["cache_saved"] == 1
    assert report1["network_attempted"] == 1

    second = {
        "company_name": "ACME",
        "website": "https://acme.test/about",
        "emails": [],
        "phones": [],
        "decision_makers": [],
    }

    with factory() as db:
        report2 = enrichment.enrich_candidates([second], db=db)

    assert calls == ["Acme LLC"]
    assert report2["cache_hits"] == 1
    assert report2["network_attempted"] == 0
    assert second["emails"] == ["owner@acme-validation.com"]
    assert second["decision_makers"][0]["name"] == "Jane Smith"
    assert second["employee_count"] == 8
    assert second["employee_range"] == "1–10"
    assert second["firmographic_source"] == "Company website · Schema.org"

    engine.dispose()


def test_website_cache_stores_successful_empty_results(monkeypatch):
    _enable_website_cache(monkeypatch)
    calls = []

    def fake_enrich(candidate):
        calls.append(candidate["company_name"])
        return {
            "emails": [],
            "phones": [],
            "decision_makers": [],
            "description": None,
        }

    monkeypatch.setattr(enrichment, "_enrich_one", fake_enrich)
    engine, factory = _website_cache_test_database()

    for _ in range(2):
        candidate = {
            "company_name": "No Contacts HVAC",
            "website": "https://nocontacts.test",
            "decision_makers": [],
        }

        with factory() as db:
            report = enrichment.enrich_candidates([candidate], db=db)
            db.commit()

    assert len(calls) == 1
    assert report["cache_hits"] == 1
    assert report["network_attempted"] == 0
    assert report["enriched"] == 0

    engine.dispose()


def test_website_cache_refreshes_expired_entries(monkeypatch):
    _enable_website_cache(monkeypatch)
    calls = []

    def fake_enrich(candidate):
        calls.append(candidate["company_name"])
        return {
            "emails": ["new@refresh-validation.com"],
            "phones": [],
            "decision_makers": [],
            "description": "Updated company information.",
        }

    monkeypatch.setattr(enrichment, "_enrich_one", fake_enrich)
    engine, factory = _website_cache_test_database()

    candidate = {
        "company_name": "Refresh HVAC",
        "website": "https://refresh.test",
        "decision_makers": [],
    }

    with factory() as db:
        enrichment.enrich_candidates([candidate], db=db)
        db.commit()

    with factory() as db:
        record = db.scalar(select(WebsiteEnrichmentCache))
        record.expires_at = datetime.now(timezone.utc) - timedelta(days=1)
        db.commit()

    refreshed = {
        "company_name": "Refresh HVAC",
        "website": "https://refresh.test",
        "decision_makers": [],
    }

    with factory() as db:
        report = enrichment.enrich_candidates([refreshed], db=db)
        db.commit()

    assert len(calls) == 2
    assert report["cache_misses"] == 1
    assert report["network_attempted"] == 1
    assert report["cache_saved"] == 1
    assert refreshed["emails"] == ["new@refresh-validation.com"]

    engine.dispose()


def test_website_fetch_failures_are_not_cached(monkeypatch):
    _enable_website_cache(monkeypatch)
    calls = []

    def failed_fetch(candidate):
        calls.append(candidate["company_name"])
        return None

    monkeypatch.setattr(enrichment, "_enrich_one", failed_fetch)
    engine, factory = _website_cache_test_database()

    for _ in range(2):
        candidate = {
            "company_name": "Unavailable Website",
            "website": "https://unavailable.test",
            "decision_makers": [],
        }

        with factory() as db:
            report = enrichment.enrich_candidates([candidate], db=db)
            db.commit()

    with factory() as db:
        records = db.scalars(select(WebsiteEnrichmentCache)).all()

    assert len(calls) == 2
    assert report["errors"] == 1
    assert report["cache_saved"] == 0
    assert records == []

    engine.dispose()


def test_sitemap_discovery_follows_robots_sitemap_index(monkeypatch):
    requests = []

    documents = {
        "/robots.txt": (
            "User-agent: *\n"
            "Allow: /\n"
            "Sitemap: https://acme.test/sitemap-index.xml\n"
        ),
        "/sitemap-index.xml": """
            <sitemapindex>
              <sitemap>
                <loc>https://acme.test/team-sitemap.xml</loc>
              </sitemap>
            </sitemapindex>
        """,
        "/team-sitemap.xml": """
            <urlset>
              <url><loc>https://acme.test/leadership</loc></url>
              <url><loc>https://acme.test/about/team</loc></url>
              <url><loc>https://acme.test/products</loc></url>
              <url><loc>https://external.test/leadership</loc></url>
            </urlset>
        """,
    }

    def handler(request):
        requests.append(request.url.path)

        if request.url.path not in documents:
            return httpx.Response(404, request=request)

        content_type = (
            "text/plain"
            if request.url.path == "/robots.txt"
            else "application/xml"
        )

        return httpx.Response(
            200,
            headers={"content-type": content_type},
            text=documents[request.url.path],
            request=request,
        )

    monkeypatch.setattr(
        enrichment,
        "_is_public_url",
        lambda url: True,
    )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        urls = enrichment._discover_sitemap_urls(
            client,
            "https://acme.test",
        )

    paths = {urlsplit(url).path for url in urls}

    assert "/leadership" in paths
    assert "/about/team" in paths
    assert "/products" not in paths
    assert all("external.test" not in url for url in urls)

    assert "/robots.txt" in requests
    assert "/sitemap-index.xml" in requests
    assert "/team-sitemap.xml" in requests


def test_sitemap_discovery_respects_document_limit(monkeypatch):
    requests = []

    def handler(request):
        path = request.url.path
        requests.append(path)

        if path == "/robots.txt":
            return httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                text="Sitemap: https://acme.test/index.xml",
                request=request,
            )

        if path == "/index.xml":
            body = """
                <sitemapindex>
                  <sitemap><loc>https://acme.test/map1.xml</loc></sitemap>
                  <sitemap><loc>https://acme.test/map2.xml</loc></sitemap>
                  <sitemap><loc>https://acme.test/map3.xml</loc></sitemap>
                </sitemapindex>
            """
            return httpx.Response(
                200,
                headers={"content-type": "application/xml"},
                text=body,
                request=request,
            )

        if path in {"/map1.xml", "/map2.xml", "/map3.xml"}:
            return httpx.Response(
                200,
                headers={"content-type": "application/xml"},
                text="<urlset></urlset>",
                request=request,
            )

        return httpx.Response(404, request=request)

    monkeypatch.setattr(
        enrichment,
        "_is_public_url",
        lambda url: True,
    )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        enrichment._discover_sitemap_urls(
            client,
            "https://acme.test",
        )

    xml_requests = [path for path in requests if path.endswith(".xml")]

    assert len(xml_requests) == enrichment.MAX_SITEMAP_DOCUMENTS
    assert "/map3.xml" not in requests



def test_schema_org_firmographics_extract_employee_count_and_company_details():
    html = """
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "HVACBusiness",
      "name": "Acme Heating",
      "numberOfEmployees": 24,
      "annualRevenue": {
        "@type": "MonetaryAmount",
        "currency": "USD",
        "value": 2500000
      },
      "foundingDate": "2009-04-10",
      "address": {
        "@type": "PostalAddress",
        "streetAddress": "123 Main St",
        "addressLocality": "Houston",
        "addressRegion": "TX",
        "postalCode": "77002",
        "addressCountry": "US"
      }
    }
    </script>
    """

    result = _parse_page("https://acme.test", html)

    assert result["employee_count"] == 24
    assert result["employee_range"] == "11–50"
    assert result["annual_revenue"] == "USD 2500000"
    assert result["founded_year"] == 2009
    assert result["company_type"] == "HVACBusiness"
    assert result["headquarters"] == "123 Main St, Houston, TX, 77002, US"
    assert result["firmographic_source"] == "Company website · Schema.org"
    assert result["firmographic_confidence"] == 0.96


def test_schema_org_employee_range_is_not_fabricated_as_exact_count():
    html = """
    <script type="application/ld+json">
    {
      "@type": "Organization",
      "numberOfEmployees": {
        "@type": "QuantitativeValue",
        "minValue": 11,
        "maxValue": 50
      }
    }
    </script>
    """

    result = _parse_page("https://acme.test", html)

    assert result["employee_count"] is None
    assert result["employee_range"] == "11–50"


def test_company_website_extracts_published_employee_counts_and_revenue_from_text():
    html = """
    <html><body>
      <h1>At a Glance</h1>
      <p>$9.7B Annual Revenue</p>
      <p>15,000+ Employees</p>
      <p>Founded in 1919</p>
    </body></html>
    """
    result = _parse_page("https://company.test/about", html)

    assert result["employee_count"] is None
    assert result["employee_range"] == "15,000+"
    assert result["annual_revenue"] == "$9.7B"
    assert result["founded_year"] == 1919
    assert result["firmographic_source"] == "Company website · Published text"
    assert result["firmographic_confidence"] >= 0.8


def test_company_website_extracts_more_than_employee_claim_without_faking_exact_count():
    html = """
    <html><body>
      <h1>About Our Company</h1>
      <p>With more than 2,500 employees coast to coast.</p>
    </body></html>
    """
    result = _parse_page("https://company.test/about", html)

    assert result["employee_count"] is None
    assert result["employee_range"] == "2,500+"
    assert result["firmographic_source"] == "Company website · Published text"


def test_company_website_ignores_employee_size_ceiling_and_unrelated_numbers():
    html = """
    <html><body>
      <p>We support up to 500 employees at customer organizations.</p>
      <p>Our 10 offices serve 40 cities.</p>
    </body></html>
    """
    result = _parse_page("https://company.test/about", html)

    assert result["employee_count"] is None
    assert result["employee_range"] is None
    assert result["annual_revenue"] is None





def test_unrelated_employee_count_without_company_context_is_ignored():
    html = """
    <html><body>
      <h1>Industrial Construction Services</h1>
      <p>Our clients range from family firms to enterprises with 17 employees.</p>
      <p>Rosendin delivers complex construction projects nationwide.</p>
    </body></html>
    """
    result = _parse_page(
        "https://rosendin.example/",
        html,
        company_name="Rosendin",
    )

    assert result["employee_count"] is None
    assert result["employee_range"] is None
    assert result["firmographic_evidence"] == {}


def test_schema_org_employee_count_requires_matching_company_entity():
    html = """
    <html><body>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@graph": [
          {
            "@type": "Organization",
            "name": "Rosendin Careers Partner",
            "numberOfEmployees": 17
          },
          {
            "@type": "Organization",
            "name": "Example Roofing",
            "numberOfEmployees": 42
          }
        ]
      }
      </script>
    </body></html>
    """
    result = _parse_page(
        "https://rosendin.example/",
        html,
        company_name="Rosendin",
    )

    assert result["employee_count"] is None
    assert result["employee_range"] is None


def test_matching_schema_org_company_entity_keeps_employee_metric():
    html = """
    <script type="application/ld+json">
    {
      "@type": "Organization",
      "name": "Acme Heating, Inc.",
      "numberOfEmployees": 24
    }
    </script>
    """
    result = _parse_page(
        "https://acme.example/",
        html,
        company_name="Acme Heating",
    )

    assert result["employee_count"] == 24
    assert result["employee_range"] == "11–50"
    assert result["firmographic_evidence"]["employee_count"]["entity_name"] == "Acme Heating, Inc."


def test_website_fetch_retries_transient_server_errors(monkeypatch):
    attempts = []

    def handler(request):
        attempts.append(request.url)
        if len(attempts) == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><body>Acme</body></html>",
            request=request,
        )

    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)
    monkeypatch.setattr(enrichment.time, "sleep", lambda delay: None)

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client,
            "https://acme.test",
        )

    assert len(attempts) == 2
    assert result is not None
    assert "Acme" in result[0]


def test_website_fetch_does_not_retry_permanent_http_errors(monkeypatch):
    attempts = []

    def handler(request):
        attempts.append(request.url)
        return httpx.Response(404, request=request)

    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client,
            "https://acme.test",
        )

    assert result is None
    assert len(attempts) == 1


def test_website_fetch_reports_permanent_http_failure_details(monkeypatch):
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)

    def handler(request):
        return httpx.Response(404, request=request)

    diagnostics = {}
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client,
            "https://acme.test",
            diagnostics=diagnostics,
        )

    assert result is None
    assert diagnostics["category"] == "website_not_found"
    assert diagnostics["http_status"] == 404
    assert diagnostics["attempts"] == 1
    assert diagnostics["retries_exhausted"] is False


def test_website_fetch_reports_exhausted_server_retries(monkeypatch):
    attempts = []
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)
    monkeypatch.setattr(enrichment.time, "sleep", lambda delay: None)

    def handler(request):
        attempts.append(request.url)
        return httpx.Response(503, request=request)

    diagnostics = {}
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client,
            "https://acme.test",
            diagnostics=diagnostics,
        )

    assert result is None
    assert len(attempts) == 3
    assert diagnostics["category"] == "http_server_error"
    assert diagnostics["http_status"] == 503
    assert diagnostics["attempts"] == 3
    assert diagnostics["retries_exhausted"] is True


def test_enrichment_report_includes_company_website_failure_details(monkeypatch):
    monkeypatch.setattr(enrichment.settings, "website_enrichment_enabled", True)
    monkeypatch.setattr(enrichment.settings, "website_enrichment_max_leads", 50)

    def failed_homepage(candidate):
        return {
            "_website_failure": {
                "category": "timeout",
                "message": "Website request timed out after retries.",
                "attempts": 3,
                "http_status": None,
                "content_type": None,
                "retries_exhausted": True,
            }
        }

    monkeypatch.setattr(enrichment, "_enrich_one", failed_homepage)
    report = enrichment.enrich_candidates([{
        "company_name": "Acme Roofing",
        "website": "https://acme.test",
    }])

    assert report["errors"] == 1
    assert report["failures"] == [{
        "company_name": "Acme Roofing",
        "website": "https://acme.test/",
        "category": "timeout",
        "message": "Website request timed out after retries.",
        "attempts": 3,
        "http_status": None,
        "content_type": None,
        "retries_exhausted": True,
    }]


def test_enrichment_report_lists_successful_sites_without_firmographics(monkeypatch):
    monkeypatch.setattr(enrichment.settings, "website_enrichment_enabled", True)
    monkeypatch.setattr(enrichment.settings, "website_enrichment_max_leads", 50)

    def successful_but_no_firmographics(candidate):
        return {
            "emails": [],
            "phones": [],
            "decision_makers": [],
            "description": "Local contractor serving the area.",
            "employee_count": None,
            "employee_range": None,
            "annual_revenue": None,
        }

    monkeypatch.setattr(enrichment, "_enrich_one", successful_but_no_firmographics)
    report = enrichment.enrich_candidates([{
        "company_name": "Acme Roofing",
        "website": "https://acme.test",
    }])

    assert report["errors"] == 0
    assert report["failures"] == []
    assert report["website_checks"] == [{
        "company_name": "Acme Roofing",
        "website": "https://acme.test/",
        "employee_data_found": False,
        "revenue_data_found": False,
        "firmographic_data_detected": False,
    }]


def test_website_fetch_classifies_forbidden_without_retry_or_bypass(monkeypatch):
    attempts = []
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)

    def handler(request):
        attempts.append(request.url)
        return httpx.Response(403, request=request)

    diagnostics = {}
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://blocked.test", diagnostics=diagnostics
        )

    assert result is None
    assert len(attempts) == 1
    assert diagnostics["category"] == "access_denied"
    assert diagnostics["http_status"] == 403
    assert "will not retry or attempt to bypass" in diagnostics["message"]


def test_website_fetch_classifies_not_found_without_retry(monkeypatch):
    attempts = []
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)

    def handler(request):
        attempts.append(request.url)
        return httpx.Response(404, request=request)

    diagnostics = {}
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://missing.test", diagnostics=diagnostics
        )

    assert result is None
    assert len(attempts) == 1
    assert diagnostics["category"] == "website_not_found"
    assert diagnostics["http_status"] == 404
    assert "outdated" in diagnostics["message"]


def test_website_fetch_accepts_html_up_to_two_megabytes(monkeypatch):
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)
    html = "<html><body>" + ("A" * 1_100_000) + "</body></html>"

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=html,
            request=request,
        )

    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    ) as client:
        result = enrichment._fetch_html_with_final_url(
            client, "https://large.test"
        )

    assert result is not None
    assert len(result[0]) > 1_000_000
