import httpx

from app.services import enrichment


def test_jsonld_extracts_cto_and_public_linkedin_profile():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "Organization",
      "employee": [
        {
          "@type": "Person",
          "name": "Ava Chen",
          "jobTitle": "Chief Technology Officer",
          "sameAs": "https://www.linkedin.com/in/ava-chen/"
        },
        {
          "@type": "Person",
          "name": "Mark Lee",
          "jobTitle": "IT Manager"
        }
      ]
    }
    </script>
    </head></html>
    """

    result = enrichment._parse_page(
        "https://example.test/leadership", html
    )

    people = result["decision_makers"]
    assert len(people) == 2

    ava = next(person for person in people if person["name"] == "Ava Chen")

    assert ava["title"] == "Chief Technology Officer"
    assert ava["linkedin_url"] == "https://www.linkedin.com/in/ava-chen"
    assert ava["confidence"] == 0.98
    assert ava["source_url"] == "https://example.test/leadership"


def test_html_team_cards_extract_names_and_titles():
    html = """
    <html><body>
      <section>
        <h3>Olivia Park</h3>
        <p>Founder &amp; CEO</p>
        <h3>Daniel Kim</h3>
        <p>Director of IT</p>
      </section>
    </body></html>
    """

    result = enrichment._parse_page("https://example.test/team", html)
    people = result["decision_makers"]

    assert len(people) == 2
    assert people[0]["name"] == "Olivia Park"
    assert people[0]["confidence"] == 0.84
    assert people[1]["name"] == "Daniel Kim"
    assert people[1]["title"] == "Director of IT"


def test_parse_page_prioritizes_internal_leadership_pages():
    html = """
    <html><body>
      <a href="/contact">Contact</a>
      <a href="/about-us">About</a>
      <a href="/team">Team</a>
      <a href="/leadership">Leadership</a>
      <a href="https://external.example/team">External team</a>
      <a href="https://www.linkedin.com/in/example/">LinkedIn</a>
    </body></html>
    """

    result = enrichment._parse_page("https://example.test/", html)

    assert result["contact_urls"][0] == "https://example.test/leadership"
    assert "https://example.test/team" in result["contact_urls"]
    assert "https://external.example/team" not in result["contact_urls"]
    assert not any("linkedin.com" in url for url in result["contact_urls"])


def test_enrichment_visits_multiple_pages_with_five_page_limit(monkeypatch):
    pages = {
        "/": """
            <a href="/leadership">Leadership</a>
            <a href="/team">Team</a>
            <a href="/management">Management</a>
            <a href="/about">About</a>
            <a href="/contact">Contact</a>
        """,
        "/leadership": "<h3>Ava Chen</h3><p>CEO</p>",
        "/team": "<h3>Mark Lee</h3><p>CTO</p>",
        "/management": "<h3>Sara Khan</h3><p>IT Director</p>",
        "/about": "<h3>David Kim</h3><p>IT Manager</p>",
        "/contact": "<h3>Extra Person</h3><p>Founder</p>",
    }

    requested = []

    def handler(request):
        path = request.url.path
        requested.append(path)

        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=pages.get(path, "<html></html>").encode("utf-8"),
            request=request,
        )

    real_client = httpx.Client
    transport = httpx.MockTransport(handler)

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr(enrichment.httpx, "Client", mock_client)
    monkeypatch.setattr(enrichment, "_is_public_url", lambda url: True)

    result = enrichment._enrich_one({
        "company_name": "Example IT",
        "website": "https://example.test/",
    })

    assert result is not None
    # Sitemap metadata requests are separate from company-page crawling.
    company_page_requests = [
        page for page in requested
        if page != "/robots.txt" and not page.lower().endswith(".xml")
    ]

    assert len(company_page_requests) == 5
    assert len(result["decision_makers"]) == 4

    names = {person["name"] for person in result["decision_makers"]}

    assert names == {"Ava Chen", "Mark Lee", "Sara Khan", "David Kim"}
    assert all(person["source_url"] for person in result["decision_makers"])

def test_html_extraction_rejects_marketing_and_third_party_mentions():
    from app.services.enrichment import (
        WebsiteParser,
        _extract_decision_makers_from_blocks,
    )

    html = (
        "<html><body>"
        "<section><h2>John Smith</h2>"
        "<p>Chief Executive Officer</p></section>"
        "<section><h2>Future-Proof IT Solutions</h2>"
        "<p>Choose the Technology Partner You Can Trust</p>"
        "<p>Partner</p></section>"
        "<section><h2>Cabling Services</h2>"
        "<p>Choose the Technology Partner You Can Trust</p></section>"
        "<section><h2>Connect With Us</h2>"
        "<p>Partner</p></section>"
        "<section><p>Ben Gabler CEO, Rocket.net</p>"
        "<h2>For Partners</h2></section>"
        "</body></html>"
    )

    parser = WebsiteParser()
    parser.feed(html)

    people = _extract_decision_makers_from_blocks(
        parser.semantic_blocks,
        "https://example.com/",
    )

    assert [person["name"] for person in people] == ["John Smith"]


def test_html_extraction_accepts_multiple_executive_titles():
    from app.services.enrichment import (
        WebsiteParser,
        _extract_decision_makers_from_blocks,
    )

    parser = WebsiteParser()
    parser.feed(
        "<html><body><section><h2>Jane Doe</h2>"
        "<p>Founder &amp; CEO</p></section></body></html>"
    )

    people = _extract_decision_makers_from_blocks(
        parser.semantic_blocks,
        "https://example.com/team/",
    )

    assert len(people) == 1
    assert people[0]["name"] == "Jane Doe"
    assert people[0]["title"] == "Founder / CEO"

def test_html_extraction_parses_paragraph_leadership_cards():
    from app.services.enrichment import (
        WebsiteParser,
        _extract_decision_makers_from_blocks,
    )

    html = (
        "<html><body>"
        "<h2>Meet Our Leadership</h2>"
        "<p><strong>Stephen Sweeney</strong></p><p>President</p>"
        "<p><strong>Michelle Rullman</strong></p><p>Finance Director</p>"
        "<p><strong>Pete Rullman</strong></p>"
        "<p>Chief Technology Officer</p>"
        "<p><strong>Holly Mack</strong></p><p>CMO</p>"
        "<p><strong>Kimberly Ramos</strong></p><p>vCIO</p>"
        "<p><strong>Jacob Sanchez</strong></p><p>General Manager</p>"
        "<p>Ben Gabler CEO, Rocket.net</p>"
        "<p>Choose the Technology Partner You Can Trust</p>"
        "</body></html>"
    )

    parser = WebsiteParser()
    parser.feed(html)

    people = _extract_decision_makers_from_blocks(
        parser.semantic_blocks,
        "https://example.com/about/",
    )

    found = {
        person["name"]: person["title"]
        for person in people
    }

    assert found == {
        "Stephen Sweeney": "President",
        "Michelle Rullman": "Finance Director",
        "Pete Rullman": "Chief Technology Officer",
        "Holly Mack": "CMO",
        "Kimberly Ramos": "vCIO",
        "Jacob Sanchez": "General Manager",
    }


def test_parse_page_discovers_company_information_pages():
    from app.services.enrichment import _parse_page

    result = _parse_page(
        "https://example.com/",
        '<html><body><a href="/company/">Company</a></body></html>',
    )

    assert "https://example.com/company/" in result["contact_urls"]
