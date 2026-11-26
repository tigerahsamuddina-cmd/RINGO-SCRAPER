"""Free decision-maker finder, inbox health check and site-speed facts for emails (no network)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models import Campaign, Lead, Mailbox
from app.services import email_verify, inbox_health, outreach as outreach_svc, people_finder, web_search

client = TestClient(app)


# ============================================================ decision-maker finder

LINKEDIN_ROWS = [
    {"title": "Dana Reyes - Owner - CoolBreeze HVAC | LinkedIn", "url": "https://www.linkedin.com/in/dana-reyes-hvac",
     "snippet": "Dallas, Texas · Owner at CoolBreeze HVAC · 500+ connections"},
    {"title": "Marcus Hill – CoolBreeze Heating & Air | LinkedIn", "url": "https://linkedin.com/in/marcushill/",
     "snippet": "General Manager at CoolBreeze HVAC. Experience: CoolBreeze HVAC · Education: UT Dallas"},
    {"title": "Jen Park (She/Her) - Service Technician - CoolBreeze HVAC | LinkedIn",
     "url": "https://www.linkedin.com/in/jenpark", "snippet": "Technician at CoolBreeze HVAC"},
    {"title": "Tom Baker - Owner - Arctic Air Pros | LinkedIn", "url": "https://www.linkedin.com/in/tombaker",
     "snippet": "Owner at Arctic Air Pros, Dallas"},  # another company: must be ignored
    {"title": "CoolBreeze HVAC | LinkedIn", "url": "https://www.linkedin.com/company/coolbreeze",
     "snippet": "CoolBreeze HVAC company page"},  # company page, not a person
]


@pytest.fixture
def fake_search():
    calls: list[dict] = []

    def backend(query, news, days, max_results, domains):
        calls.append({"query": query, "domains": domains})
        return {"query": query, "provider": "Tavily", "results": LINKEDIN_ROWS, "errors": []}

    web_search._cache.clear()
    web_search.set_backend(backend)
    yield calls
    web_search.set_backend(None)
    web_search._cache.clear()


@pytest.fixture
def fake_reoon(monkeypatch):
    """Pretend Reoon is configured; only addresses in `real` exist."""
    state = {"real": set(), "catch_all": set(), "calls": []}
    monkeypatch.setattr(settings, "reoon_api_key", "test-reoon")
    email_verify._mx_cache.clear()
    monkeypatch.setattr(email_verify, "_has_mx", lambda domain: True)

    def reoon(email):
        state["calls"].append(email)
        if email.split("@")[1] in state["catch_all"]:
            return "risky", "Catch-all domain: accepts any address (Reoon)"
        return ("valid", "Mailbox exists (Reoon)") if email in state["real"] else ("invalid", "Mailbox doesn't exist (Reoon)")

    monkeypatch.setattr(email_verify, "_reoon", reoon)
    return state


def _lead(people=None, domain="coolbreeze.com", name="CoolBreeze HVAC") -> tuple[int, int]:
    with SessionLocal() as db:
        campaign = Campaign(name="Dallas HVAC", industry="HVAC", location="Dallas", targeting={})
        db.add(campaign)
        db.flush()
        lead = Lead(campaign_id=campaign.id, dedupe_key=domain, company_name=name, domain=domain,
                    website=f"https://{domain}", city="Dallas", region="TX", decision_makers=people or [])
        db.add(lead)
        db.commit()
        return campaign.id, lead.id


def test_linkedin_search_results_become_people_only_for_this_company():
    keys = people_finder.company_keys("CoolBreeze HVAC", "coolbreeze.com")
    parsed = [people_finder.parse_linkedin_result(row, keys) for row in LINKEDIN_ROWS]
    assert parsed[0] == {"name": "Dana Reyes", "title": "Owner", "linkedin_url": "https://www.linkedin.com/in/dana-reyes-hvac"}
    assert parsed[1]["name"] == "Marcus Hill" and parsed[1]["title"] == "General Manager"
    assert parsed[2]["name"] == "Jen Park" and parsed[2]["title"] == "Service Technician"
    assert parsed[3] is None and parsed[4] is None


REAL_ROWS = [  # trimmed from a real public search (Nov 2026)
    {"title": "$105M in revenue. Meet Bubba Thurman — president of Baker Brothers Plumbing, Air & Electric",
     "url": "https://www.linkedin.com/posts/bob-houchin-6141a17_105m-in-revenue",
     "snippet": "Meet Bubba Thurman — president of Baker Brothers Plumbing, Air & Electric in Dallas–Fort Worth"},
    {"title": "Jason Murry - -- - Baker Brothers Plumbing, Air & Electric", "url": "https://linkedin.com/in/jason-murry-a83ab423",
     "snippet": "# Jason Murry Headline: -- Current role: Vice President Of Internal Operations Seniority: President/Vice President"},
    {"title": "Reginald Newton - Marketing Director at Baker Brothers Plumbing, Air, & Electric - Dallas National Golf Club",
     "url": "https://za.linkedin.com/in/reginald-newton-02934520", "snippet": "Regional Program Director at The First Tee"},
    {"title": "Bubba Thurman", "url": "https://pl.linkedin.com/in/Bubba-thurman-350708215",
     "snippet": "# Bubba Thurman Baker Brothers Plumbing, Air & Electric Rockwall, Texas"},
    {"title": "Baker Brothers Dallas", "url": "https://www.linkedin.com/in/baker-brothers-dallas-060591368",
     "snippet": "Baker Brothers Dallas at Baker Brothers Dallas · Award winning Dallas plumbing"},
    {"title": "Tamara Sanders - CC/CS Manager at Baker Brothers Plumbing & Air", "url": "https://sa.linkedin.com/in/tamara-sanders-195649b8",
     "snippet": "Current role: CC CS Manager"},
    {"title": "Taylor Becker - Selling Technician at Baker Brothers Plumbing, Air and Electric",
     "url": "https://pe.linkedin.com/in/taylor-becker-b34a69214", "snippet": "Skills: billing"},
]


def test_real_search_results_are_read_well():
    def backend(query, news, days, max_results, domains):
        return {"query": query, "provider": "Tavily", "results": REAL_ROWS, "errors": []}

    web_search._cache.clear()
    web_search.set_backend(backend)
    try:
        from types import SimpleNamespace
        lead = SimpleNamespace(company_name="Baker Brothers Plumbing", domain="bakerbrothersplumbing.com",
                               city="Dallas", region="TX")
        people, error = people_finder.search_people(lead)
    finally:
        web_search.set_backend(None)
        web_search._cache.clear()
    found = {p["name"]: p for p in people}
    assert error is None
    assert found["Bubba Thurman"]["title"] == "President"  # title taken from the other result
    assert found["Jason Murry"]["title"] == "Vice President Of Internal Operations"
    assert found["Reginald Newton"]["title"] == "Marketing Director"
    assert found["Reginald Newton"]["linkedin_url"] == "https://www.linkedin.com/in/reginald-newton-02934520"
    assert "Baker Brothers Dallas" not in found and "Taylor Becker" not in found
    assert len(people) == 4  # max per company; Tamara (manager) is 5th by seniority


def test_email_patterns():
    assert people_finder.guesses_for("Dana Reyes", "x.com", None)[:4] == [
        "dana@x.com", "dana.reyes@x.com", "danareyes@x.com", "dreyes@x.com"]
    assert people_finder.guesses_for("José María Núñez", "x.com", "f.last")[0] == "j.nunez@x.com"
    people = [{"name": "Sam Lee", "email": "slee@x.com"}]
    assert people_finder.detect_pattern(people, "x.com") == "flast"


def test_find_people_free_with_reoon(fake_search, fake_reoon):
    fake_reoon["real"] = {"dana.reyes@coolbreeze.com", "marcus.hill@coolbreeze.com"}
    # A person already found on the website, with no email yet.
    campaign_id, lead_id = _lead([{"name": "Ana Cruz", "title": "Office Manager", "source_name": "Website"}])
    result = client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": [lead_id]}).json()

    assert fake_search[0]["domains"] == ["linkedin.com"] and "CoolBreeze HVAC" in fake_search[0]["query"]
    assert result["new_people"] == 2  # Dana + Marcus; the technician and the other company are left out
    assert result["emails_found"] == 2 and result["reoon_used"] <= 10
    with SessionLocal() as db:
        people = {p["name"]: p for p in db.get(Lead, lead_id).decision_makers}
    assert set(people) == {"Dana Reyes", "Marcus Hill", "Ana Cruz"}
    assert people["Dana Reyes"]["email"] == "dana.reyes@coolbreeze.com"
    assert people["Dana Reyes"]["email_verification_status"] == "valid"
    assert people["Dana Reyes"]["linkedin_url"] == "https://www.linkedin.com/in/dana-reyes-hvac"
    # Once dana.reyes@ is confirmed, RINGO tries first.last first for everyone else: Marcus costs 1 check.
    assert people["Marcus Hill"]["email"] == "marcus.hill@coolbreeze.com"
    assert fake_reoon["calls"][:3] == ["dana@coolbreeze.com", "dana.reyes@coolbreeze.com", "marcus.hill@coolbreeze.com"]
    assert len(fake_reoon["calls"]) == 5  # + 2 tries for Ana
    assert people["Ana Cruz"].get("email") is None  # no address existed, nothing invented
    ana = next(r for r in result["results"][0]["people"] if r["name"] == "Ana Cruz")
    assert ana["status"] == "not_found"


def test_catch_all_domain_gives_a_labelled_guess(fake_search, fake_reoon):
    fake_reoon["catch_all"] = {"coolbreeze.com"}
    campaign_id, lead_id = _lead()
    result = client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": [lead_id]}).json()
    assert result["emails_guessed"] == 2 and result["emails_found"] == 0
    with SessionLocal() as db:
        dana = next(p for p in db.get(Lead, lead_id).decision_makers if p["name"] == "Dana Reyes")
    assert dana["email"] == "dana@coolbreeze.com" and dana["email_verification_status"] == "risky"
    assert len(fake_reoon["calls"]) == 2  # stops at the first catch-all answer per person


def test_without_reoon_it_saves_best_guesses_and_says_so(fake_search, monkeypatch):
    monkeypatch.setattr(settings, "reoon_api_key", "")
    monkeypatch.setattr(email_verify, "_has_mx", lambda domain: True)
    campaign_id, lead_id = _lead()
    result = client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": [lead_id]}).json()
    assert result["deep_checks"] is False and result["emails_guessed"] == 2
    dana = next(r for r in result["results"][0]["people"] if r["name"] == "Dana Reyes")
    assert dana["status"] == "guess" and "Reoon" in dana["note"]
    with SessionLocal() as db:
        saved = next(p for p in db.get(Lead, lead_id).decision_makers if p["name"] == "Dana Reyes")
    assert saved["email_verification_status"] == "unverified" and saved["email_provenance"] == "pattern_guess"


def test_reoon_budget_is_respected(fake_search, fake_reoon):
    campaign_id, lead_id = _lead()
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        report = people_finder.find_people(db, [lead], reoon_budget=2)
    assert report["reoon_used"] == 2 and len(fake_reoon["calls"]) == 2


def test_free_people_input_limits():
    campaign_id, lead_id = _lead(domain="")
    assert client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": []}).status_code == 422
    assert client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": list(range(1, 12))}).status_code == 422
    result = client.post(f"/api/campaigns/{campaign_id}/free-people", json={"lead_ids": [lead_id]}).json()
    assert "domain" in result["results"][0]["error"]


# ============================================================ inbox health

class FakeDNS:
    def __init__(self, records: dict[tuple[str, str], list[str]], missing: set[str] = frozenset()):
        self.records, self.missing = records, missing

    def __call__(self, name, rtype):
        if name in self.missing:
            raise inbox_health._NoDomain(name)
        if (name, rtype) in self.records:
            return self.records[(name, rtype)]
        if name.endswith((".dbl.spamhaus.org", ".multi.surbl.org")):
            raise inbox_health._NoDomain(name)
        return []


@pytest.fixture
def dns(monkeypatch):
    inbox_health._cache.clear()
    monkeypatch.setattr(inbox_health, "_registered_on", lambda domain: None)

    def install(records, missing=frozenset()):
        monkeypatch.setattr(inbox_health, "_lookup", FakeDNS(records, set(missing)))

    return install


def _by_id(report):
    return {c["id"]: c for c in report["checks"]}


def test_inbox_health_great_domain(dns):
    dns({
        ("good.com", "MX"): ["aspmx.l.google.com", "alt1.aspmx.l.google.com"],
        ("good.com", "TXT"): ["v=spf1 include:_spf.google.com ~all", "google-site-verification=x"],
        ("_spf.google.com", "TXT"): ["v=spf1 include:_netblocks.google.com ~all"],
        ("google._domainkey.good.com", "TXT"): ["v=DKIM1; k=rsa; p=MIIBIjANBgkq"],
        ("_dmarc.good.com", "TXT"): ["v=DMARC1; p=none; rua=mailto:d@good.com"],
    })
    report = inbox_health.check_domain("Sales@Good.com")
    checks = _by_id(report)
    assert report["domain"] == "good.com" and report["provider"] == "Google Workspace"
    assert report["score"] == 100 and report["grade"] == "Great" and report["fixes"] == 0
    assert checks["spf"]["status"] == "pass" and "2 of 10" in checks["spf"]["summary"]
    assert checks["dkim"]["status"] == "pass" and checks["dmarc"]["status"] == "pass"


def test_inbox_health_tells_you_exactly_what_to_add(dns):
    dns({
        ("ringo.test", "MX"): ["aspmx.l.google.com"],
        ("ringo.test", "TXT"): ["v=spf1 include:mailgun.org ~all"],
    })
    report = inbox_health.check_domain("ringo.test")
    checks = _by_id(report)
    assert checks["spf"]["status"] == "fail"
    assert checks["spf"]["fix"]["value"] == "v=spf1 include:mailgun.org include:_spf.google.com ~all"
    assert checks["dmarc"]["status"] == "fail"
    assert checks["dmarc"]["fix"] == {"type": "TXT", "host": "_dmarc", "copy": True,
                                      "value": "v=DMARC1; p=none; rua=mailto:dmarc@ringo.test"}
    assert checks["dkim"]["status"] == "fail" and "Google Admin" in checks["dkim"]["detail"]
    assert report["grade"] in ("Needs work", "At risk") and report["fixes"] >= 3


def test_inbox_health_problem_cases(dns):
    dns({
        ("two.com", "MX"): ["mx.example.net"],
        ("two.com", "TXT"): ["v=spf1 a ~all", "v=spf1 mx -all"],
        ("_dmarc.two.com", "TXT"): ["v=DMARC1; p=none"],
        ("two.com.dbl.spamhaus.org", "A"): ["127.0.1.2"],
    })
    checks = _by_id(inbox_health.check_domain("two.com"))
    assert checks["spf"]["status"] == "fail" and "2 SPF records" in checks["spf"]["summary"]
    assert checks["dmarc"]["status"] == "warn" and "rua=mailto:dmarc@two.com" in checks["dmarc"]["fix"]["value"]
    assert checks["blocklist"]["status"] == "fail" and "Spamhaus" in checks["blocklist"]["summary"]
    assert checks["dkim"]["status"] == "warn"  # unknown provider: might use a custom selector


def test_inbox_health_free_mailbox_and_bad_input(dns):
    dns({}, missing={"nope-not-real.com"})
    gmail = inbox_health.check_domain("officialringoo@gmail.com")
    assert gmail["managed"] is True and gmail["grade"] == "Managed" and gmail["provider"] == "Google"
    with pytest.raises(inbox_health.InboxHealthError):
        inbox_health.check_domain("not a domain")
    with pytest.raises(inbox_health.InboxHealthError, match="doesn't exist"):
        inbox_health.check_domain("nope-not-real.com")


def test_inbox_health_endpoints(dns):
    dns({("ringo.test", "MX"): ["aspmx.l.google.com"]})
    with SessionLocal() as db:
        db.add_all([Mailbox(provider="gmail", email="officialringoo@gmail.com"),
                    Mailbox(provider="gmail", email="ali@ringo.test"), Mailbox(provider="gmail", email="sara@ringo.test")])
        db.commit()
    overview = client.get("/api/outreach/inbox-health").json()["domains"]
    assert [d["domain"] for d in overview] == ["gmail.com", "ringo.test"]
    assert overview[1]["mailboxes"] == ["ali@ringo.test", "sara@ringo.test"]
    one = client.get("/api/outreach/inbox-health/check", params={"domain": "https://www.ringo.test/about"}).json()
    assert one["domain"] == "ringo.test"
    assert client.get("/api/outreach/inbox-health/check", params={"domain": "bad"}).status_code == 422


# ============================================================ site speed in emails

def test_site_speed_fact_goes_into_the_email_context():
    _, lead_id = _lead()
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        lead.website_status = "needs_improvement"
        lead.website_status_reason = "Google PageSpeed Insights mobile audit found measurable issues: Performance 31/100."
        lead.website_evidence = {"external_verification": {"providers": {"pagespeed": {
            "status": "success", "scores": {"performance": 31, "accessibility": 88, "seo": 52},
            "metrics": {"largest-contentful-paint": "9.2\u00a0s"}}}}}
        db.commit()
        context = outreach_svc._lead_context(db, lead)
    assert context["website_problem"].startswith("on mobile their homepage takes 9.2 s to fully load")
    assert "performance score 31/100" in context["website_problem"] and "seo 52/100" in context["website_problem"]
