from types import SimpleNamespace

from app.services import official_domain_discovery as discovery


def _lead(**overrides):
    values = {
        "company_name": "Acme Roofing LLC",
        "city": "Austin",
        "region": "TX",
        "country": "US",
        "website": "https://old-example.test",
        "domain": "old-example.test",
        "website_status": "verification_pending",
        "website_status_reason": None,
        "website_checked_at": None,
        "website_evidence": {},
        "source_names": [],
        "source_urls": [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_candidate_match_requires_company_and_same_city():
    lead = _lead()

    assert discovery._candidate_matches_lead(lead, {
        "company_name": "Acme Roofing, LLC",
        "city": "Austin",
        "region": "Texas",
    })
    assert not discovery._candidate_matches_lead(lead, {
        "company_name": "Acme Roofing, LLC",
        "city": "Dallas",
        "region": "TX",
    })
    assert not discovery._candidate_matches_lead(lead, {
        "company_name": "Acme Electric",
        "city": "Austin",
        "region": "TX",
    })


def test_verified_public_listing_domain_replaces_old_site(monkeypatch):
    lead = _lead()
    candidate = {
        "company_name": "Acme Roofing LLC",
        "website": "https://acmeroofing.example",
        "city": "Austin",
        "region": "TX",
        "source_name": "Overture Maps",
        "source_url": "https://overture.example/poi/123",
        "confidence": 0.98,
    }
    monkeypatch.setattr(
        discovery.OvertureProvider,
        "lookup_company_domains",
        lambda self, names, location, limit=200: [candidate],
    )
    monkeypatch.setattr(
        discovery.OpenStreetMapProvider,
        "lookup_company_domains",
        lambda self, names, location, limit=100: [],
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_normalize_website",
        lambda value: value,
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_is_public_url",
        lambda value: True,
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_fetch_html_with_final_url",
        lambda *args, **kwargs: ("<title>Acme Roofing LLC</title>", candidate["website"] + "/"),
    )

    report = discovery.discover_official_domains(
        [lead],
        verify_identity=lambda lead, html, url: {
            "status": "verified",
            "confidence": 88,
            "signals": {"company_name": True, "domain_name": True},
            "checked_url": url,
        },
    )

    assert report["counts"]["discovered"] == 1
    assert lead.website == "https://acmeroofing.example/"
    assert lead.domain == "acmeroofing.example"
    assert lead.website_status == "has_website"
    assert lead.website_evidence["official_domain_discovery"]["status"] == "verified"
    assert lead.website_evidence["official_domain_discovery"]["previous_listed_url"] == "https://old-example.test"
    assert "Overture Maps" in lead.source_names


def test_unverified_candidate_is_not_written_as_official_domain(monkeypatch):
    lead = _lead()
    candidate = {
        "company_name": "Acme Roofing LLC",
        "website": "https://possible-acme.example",
        "city": "Austin",
        "region": "TX",
        "source_name": "OpenStreetMap / Overpass",
        "source_url": "https://www.openstreetmap.org/way/456",
    }
    monkeypatch.setattr(
        discovery.OvertureProvider,
        "lookup_company_domains",
        lambda self, names, location, limit=200: [],
    )
    monkeypatch.setattr(
        discovery.OpenStreetMapProvider,
        "lookup_company_domains",
        lambda self, names, location, limit=100: [candidate],
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_normalize_website",
        lambda value: value,
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_is_public_url",
        lambda value: True,
    )
    monkeypatch.setattr(
        discovery.website_enrichment,
        "_fetch_html_with_final_url",
        lambda *args, **kwargs: ("<title>Generic Homepage</title>", candidate["website"]),
    )

    report = discovery.discover_official_domains(
        [lead],
        verify_identity=lambda lead, html, url: {
            "status": "unverified",
            "confidence": 20,
            "signals": {"company_name": False, "domain_name": False},
            "checked_url": url,
        },
    )

    assert report["counts"]["candidate_needs_review"] == 1
    assert lead.website == "https://old-example.test"
    assert lead.website_evidence["official_domain_discovery"]["status"] == "candidate_needs_review"
    assert lead.website_evidence.get("official_domain_verification") is None


def test_no_city_skips_wide_area_domain_search():
    lead = _lead(city=None, region=None, country="US")

    report = discovery.discover_official_domains(
        [lead],
        verify_identity=lambda *args: {"status": "unverified"},
        fallback_location="United States",
    )

    assert report["counts"]["skipped_no_location"] == 1
    assert lead.website_evidence["official_domain_discovery"]["status"] == "skipped_no_location"
