"""Buying-signal engine: hunt the public web for companies showing a "why now".

Everything here uses free sources only:
- live web/news search (``web_search``: Tavily keyless/free key, Google News, GDELT)
- public job-board APIs (Greenhouse, Lever, Ashby)
- DNS (MX / SPF / DMARC) and the company's own homepage (tech stack)
- SEC EDGAR full-text search (Form D fundraising filings)
- the free AI chain (Groq / Gemini) to plan searches and read the results
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import quote_plus, urlparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Campaign, ClientProfile, Lead, Signal
from app.services.ai import AIUnavailableError, complete_json
from app.services.normalization import make_dedupe_key, normalize_company, normalize_domain
from app.services.web_search import (
    USER_AGENT, WebSearchError, fetch_text, parallel_searches, search_web, web_search_status,
)

SEC_USER_AGENT = "RINGO SCRAPER admin ahsam@ringooutbound.com"

SIGNAL_TYPES: dict[str, dict[str, Any]] = {
    "hiring": {"label": "Hiring", "hunt": True,
               "hint": "Open jobs, especially roles your offer replaces or supports (e.g. SDRs for RINGO)."},
    "funding": {"label": "Funding", "hunt": True, "hint": "Recently raised money: seed, Series A/B, SEC Form D."},
    "expansion": {"label": "Expansion", "hunt": True, "hint": "New office, new location, new market or big growth."},
    "leadership": {"label": "New leader", "hunt": True,
                   "hint": "New VP Sales, CRO, CMO, CEO or Head of Growth: new leaders buy new things."},
    "launch": {"label": "Launch / partnership", "hunt": True, "hint": "New product, rebrand or partnership announced."},
    "contract": {"label": "Contract won", "hunt": True, "hint": "Won a big customer or government contract."},
    "intent": {"label": "Buyer intent", "hunt": True,
               "hint": "People publicly asking for what you sell (forums, Reddit, communities)."},
    "email_setup": {"label": "Email setup gap", "hunt": False, "hint": "Missing SPF/DMARC (company check)."},
    "tech_stack": {"label": "Tech stack", "hunt": False, "hint": "Tools on their website (company check)."},
    "news": {"label": "In the news", "hunt": False, "hint": "Recent news mentions (company check)."},
}
HUNT_TYPES = [key for key, meta in SIGNAL_TYPES.items() if meta["hunt"]]
STATUSES = {"new", "saved", "dismissed", "added"}

JOB_BOARD_DOMAINS = [
    "boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com",
    "apply.workable.com", "wellfound.com", "jobs.smartrecruiters.com", "careers.recruitee.com",
]
INTENT_DOMAINS = ["reddit.com", "quora.com", "news.ycombinator.com", "indiehackers.com", "community.hubspot.com"]
SKIP_RESULT_DOMAINS = {"linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com",
                       "youtube.com", "tiktok.com", "pinterest.com"}
SALES_ROLE_RE = re.compile(
    r"\b(sdr|bdr|sales development|business development|account executive|sales representative|"
    r"inside sales|sales manager|head of sales|vp,? sales|vice president,? sales|revenue|growth|"
    r"demand gen|lead gen|outbound|marketing)\b",
    re.I,
)
NEWS_TYPE_RULES = [
    ("funding", re.compile(r"\b(raises?|raised|funding|series [a-e]|seed round|investment|investors?|backed)\b", re.I)),
    ("leadership", re.compile(r"\b(appoints?|appointed|named (ceo|cro|cmo|president|chief|vp|head)|promotes?|promoted|joins as|new (ceo|cro|cmo|vp|chief|head))\b", re.I)),
    ("expansion", re.compile(r"\b(expands?|expansion|opens?|doubles|footprint|new (office|location|headquarters|facility|market)|enters)\b", re.I)),
    ("launch", re.compile(r"\b(launch(es|ed)?|unveils?|introduces?|partners? with|partnership|rebrand)\b", re.I)),
    ("contract", re.compile(r"\b(awarded|wins?|won|contract|selected by|signs? (deal|agreement))\b", re.I)),
    ("hiring", re.compile(r"\b(hiring|to hire|jobs|recruit)\b", re.I)),
]
TECH_FINGERPRINTS = {
    "HubSpot": ["js.hs-scripts.com", "hs-analytics", "hubspot"],
    "Salesforce / Pardot": ["pardot", "salesforce.com", "force.com"],
    "Marketo": ["munchkin", "marketo"],
    "Intercom": ["widget.intercom.io", "intercomcdn"],
    "Drift": ["js.driftt.com", "drift.com"],
    "Zendesk": ["zdassets.com", "zendesk"],
    "Calendly": ["calendly.com"],
    "Google Analytics": ["googletagmanager.com", "google-analytics.com", "gtag("],
    "Meta Pixel": ["connect.facebook.net", "fbq("],
    "LinkedIn Insight": ["snap.licdn.com"],
    "Shopify": ["cdn.shopify.com", "myshopify"],
    "WordPress": ["wp-content", "wp-includes"],
    "Wix": ["wixstatic.com", "wix.com"],
    "Squarespace": ["squarespace.com", "static1.squarespace"],
    "Webflow": ["webflow.com", "website-files.com"],
    "Stripe": ["js.stripe.com"],
    "Apollo": ["assets.apollo.io"],
    "Clearbit": ["clearbit"],
}
EMAIL_PROVIDERS = [
    ("Google Workspace", ("google.com", "googlemail.com")),
    ("Microsoft 365", ("outlook.com", "protection.outlook.com")),
    ("Zoho", ("zoho.com", "zoho.eu")),
    ("Proton", ("protonmail.ch",)),
    ("GoDaddy", ("secureserver.net",)),
]

RINGO_DEFAULT = {
    "name": "RINGO",
    "website": "https://ringooutbound.com",
    "offer": (
        "Independent B2B outbound agency: dedicated SDRs/BDRs and closers, targeted lead sourcing and skip tracing, "
        "multi-channel cold outreach (email, LinkedIn, calling), appointment setting, deliverability infrastructure "
        "(domains, SPF/DKIM/DMARC, warmup) and n8n/Zapier/CRM automation."
    ),
    "icp": (
        "B2B companies that need more qualified pipeline: SaaS, IT/MSPs, agencies, consultancies and professional "
        "services, roughly 10-500 employees, especially ones hiring SDRs/BDRs or salespeople, recently funded, "
        "with a new sales leader, launching products or expanding into new markets."
    ),
    "signal_types": ["hiring", "funding", "leadership", "expansion", "launch", "intent"],
    "keywords": ["B2B SaaS", "IT services", "MSP", "agency", "consulting"],
    "locations": ["United States"],
}


class SignalError(ValueError):
    pass


# ---------------------------------------------------------------- serialisers
def client_dict(client: ClientProfile, counts: dict[int, dict] | None = None) -> dict:
    stats = (counts or {}).get(client.id, {})
    return {
        "id": client.id,
        "name": client.name,
        "website": client.website,
        "offer": client.offer,
        "icp": client.icp,
        "signal_types": list(client.signal_types or []),
        "keywords": list(client.keywords or []),
        "locations": list(client.locations or []),
        "notes": client.notes,
        "is_self": bool(client.is_self),
        "signals_total": int(stats.get("total", 0)),
        "signals_new": int(stats.get("new", 0)),
        "created_at": client.created_at.isoformat() if client.created_at else None,
    }


def signal_dict(signal: Signal, client_names: dict[int, str] | None = None) -> dict:
    return {
        "id": signal.id,
        "client_id": signal.client_id,
        "client": (client_names or {}).get(signal.client_id or 0),
        "campaign_id": signal.campaign_id,
        "lead_id": signal.lead_id,
        "company": signal.company,
        "domain": signal.domain,
        "location": signal.location,
        "signal_type": signal.signal_type,
        "type_label": SIGNAL_TYPES.get(signal.signal_type, {}).get("label", signal.signal_type.title()),
        "title": signal.title,
        "summary": signal.summary,
        "why_relevant": signal.why_relevant,
        "url": signal.url,
        "source": signal.source,
        "published": signal.published,
        "strength": signal.strength,
        "status": signal.status,
        "found_by": signal.found_by,
        "created_at": signal.created_at.isoformat() if signal.created_at else None,
    }


def signal_counts(db: Session) -> dict[int, dict]:
    rows = db.execute(
        select(Signal.client_id, Signal.status, func.count()).group_by(Signal.client_id, Signal.status)
    ).all()
    out: dict[int, dict] = {}
    for client_id, status, count in rows:
        if client_id is None:
            continue
        bucket = out.setdefault(client_id, {"total": 0, "new": 0})
        bucket["total"] += count
        if status == "new":
            bucket["new"] += count
    return out


# ---------------------------------------------------------------- clients
def ensure_self_profile(db: Session) -> ClientProfile:
    client = db.scalar(select(ClientProfile).where(ClientProfile.is_self.is_(True)).limit(1))
    if client:
        return client
    client = ClientProfile(**RINGO_DEFAULT, is_self=True)
    db.add(client)
    db.commit()
    db.refresh(client)
    return client


def list_clients(db: Session) -> list[ClientProfile]:
    ensure_self_profile(db)
    return list(db.scalars(select(ClientProfile).order_by(ClientProfile.is_self.desc(), ClientProfile.name)))


def _clean_list(value: Any, limit: int = 12, chars: int = 80) -> list[str]:
    if isinstance(value, str):
        value = [part for part in re.split(r"[,\n;]", value)]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = re.sub(r"\s+", " ", str(item or "")).strip()[:chars]
        if text and text.lower() not in {x.lower() for x in out}:
            out.append(text)
    return out[:limit]


def clean_signal_types(value: Any, default: list[str] | None = None) -> list[str]:
    types = [t.strip().lower().replace(" ", "_") for t in _clean_list(value, 12, 40)]
    aliases = {"jobs": "hiring", "job": "hiring", "fundraise": "funding", "funded": "funding", "news": "news",
               "leader": "leadership", "new_leader": "leadership", "partnership": "launch", "product": "launch",
               "contracts": "contract", "dns": "email_setup", "email": "email_setup", "tech": "tech_stack",
               "technology": "tech_stack", "website": "tech_stack", "all": "all"}
    resolved: list[str] = []
    for item in types:
        item = aliases.get(item, item)
        if item == "all":
            return list(SIGNAL_TYPES)
        if item in SIGNAL_TYPES and item not in resolved:
            resolved.append(item)
    return resolved or list(default or [])


def apply_client_fields(client: ClientProfile, data: dict) -> ClientProfile:
    if "name" in data and data["name"] is not None:
        name = re.sub(r"\s+", " ", str(data["name"])).strip()[:160]
        if not name:
            raise SignalError("Client name is required")
        client.name = name
    for field in ("website", "offer", "icp", "notes"):
        if field in data and data[field] is not None:
            value = str(data[field]).strip()
            limit = 500 if field == "website" else 3000
            setattr(client, field, value[:limit] or None)
    if "signal_types" in data and data["signal_types"] is not None:
        client.signal_types = clean_signal_types(data["signal_types"])
    if "keywords" in data and data["keywords"] is not None:
        client.keywords = _clean_list(data["keywords"])
    if "locations" in data and data["locations"] is not None:
        client.locations = _clean_list(data["locations"], 10, 120)
    return client


def create_client(db: Session, data: dict) -> ClientProfile:
    client = ClientProfile(name="", signal_types=list(RINGO_DEFAULT["signal_types"]), keywords=[], locations=[])
    apply_client_fields(client, {**data, "name": data.get("name") or ""})
    if db.scalar(select(ClientProfile.id).where(func.lower(ClientProfile.name) == client.name.lower()).limit(1)):
        raise SignalError(f"A client called “{client.name}” already exists")
    db.add(client)
    db.commit()
    db.refresh(client)
    return client


def resolve_client(db: Session, value: Any) -> ClientProfile:
    """Accept an id, a name, or words like "ringo" / "my company" / "us"."""

    if value in (None, "", 0):
        return ensure_self_profile(db)
    if isinstance(value, int) or str(value).strip().isdigit():
        client = db.get(ClientProfile, int(value))
        if client:
            return client
        raise SignalError(f"Client {value} not found")
    text = str(value).strip()
    lowered = text.lower()
    if lowered in {"ringo", "self", "me", "us", "my company", "our company", "my agency", "ringo outbound", "mine"}:
        return ensure_self_profile(db)
    client = db.scalar(select(ClientProfile).where(func.lower(ClientProfile.name) == lowered).limit(1))
    if not client:
        client = db.scalar(select(ClientProfile).where(ClientProfile.name.ilike(f"%{text}%")).limit(1))
    if not client:
        raise SignalError(f"No client called “{text}”. Create a client profile first")
    return client


def draft_client_from_website(website: str) -> dict:
    """Read a client's homepage and let the free AI fill in a profile."""

    website = str(website or "").strip()
    if not website:
        raise SignalError("Website is required")
    try:
        text, _raw = fetch_text(website, 5000)
    except (httpx.HTTPError, WebSearchError) as exc:
        raise SignalError(f"Could not open {website}: {str(exc)[:120]}") from exc
    system = (
        "You set up a B2B sales agency's client profile from the client's website. Reply ONLY with JSON: "
        '{"name": str, "offer": "what the client sells, 1-2 sentences", '
        '"icp": "who buys it: industries, company size, roles, situations (1-3 sentences)", '
        '"signal_types": [subset of ' + ", ".join(HUNT_TYPES + ["email_setup", "tech_stack"]) + "], "
        '"keywords": ["3-8 short search terms describing target companies"], '
        '"locations": ["markets they serve, e.g. United States"]}. '
        "Pick the signal types that most often mean a company needs this client's offer right now."
    )
    data, _model = complete_json(system, f"WEBSITE {website}\n\n{text}", max_tokens=900)
    if not isinstance(data, dict):
        raise SignalError("AI returned an unexpected answer")
    return {
        "name": str(data.get("name") or urlparse(website if "//" in website else "//" + website).netloc)[:160],
        "website": website,
        "offer": str(data.get("offer") or "")[:3000],
        "icp": str(data.get("icp") or "")[:3000],
        "signal_types": clean_signal_types(data.get("signal_types"), ["funding", "hiring", "expansion"]),
        "keywords": _clean_list(data.get("keywords")),
        "locations": _clean_list(data.get("locations"), 10, 120),
    }


# ---------------------------------------------------------------- hunting
def _segment(client: ClientProfile, focus: str | None) -> str:
    if focus:
        return focus.strip()[:160]
    if client.keywords:
        return " OR ".join(f'"{k}"' if " " in k else k for k in client.keywords[:3])
    return (client.icp or client.name)[:120]


def template_queries(client: ClientProfile, types: list[str], location: str | None, focus: str | None) -> list[dict]:
    seg = _segment(client, focus)
    loc = f" {location}" if location else ""
    roles = '"sales development representative" OR SDR OR BDR' if client.is_self else "hiring"
    offer_short = (client.offer or client.name).split(".")[0][:80]
    plans = {
        "hiring": {"query": f"{roles} {seg}{loc}", "news": False, "domains": JOB_BOARD_DOMAINS},
        "funding": {"query": f"{seg} raises funding seed OR \"Series A\" OR \"Series B\"{loc}", "news": True},
        "expansion": {"query": f"{seg} expands new office OR new location{loc}", "news": True},
        "leadership": {"query": f"{seg} appoints \"VP of Sales\" OR \"Chief Revenue Officer\" OR \"Head of Growth\"{loc}", "news": True},
        "launch": {"query": f"{seg} launches new product OR partnership{loc}", "news": True},
        "contract": {"query": f"{seg} awarded contract{loc}", "news": True},
        "intent": {"query": f"looking for recommendations {offer_short}", "news": False, "domains": INTENT_DOMAINS},
    }
    return [{"type": t, **plans[t]} for t in types if t in plans]


def plan_queries(client: ClientProfile, types: list[str], location: str | None, focus: str | None, days: int) -> list[dict]:
    """Let the AI write sharp search queries; fall back to templates."""

    system = (
        "You write web search queries that surface COMPANIES showing buying signals. Reply ONLY with JSON: "
        '{"queries": [{"type": "<signal type>", "query": "<search engine query, max 12 words>", "news": true|false}]}. '
        "Write 1 query per signal type (2 for the most important). Name concrete triggers (e.g. \"hiring SDR\", "
        "\"raises Series A\", \"appoints VP of Sales\") plus the target segment and location. For type hiring the "
        "queries search job boards, so write role titles + segment (no 'site:'). For type intent write what a buyer "
        "would post when asking for recommendations. Do not include the seller's own name."
    )
    user = json.dumps({
        "seller": client.name,
        "seller_offer": client.offer,
        "target_customers": client.icp,
        "segment_keywords": client.keywords,
        "focus": focus,
        "location": location or ", ".join(client.locations or []),
        "signal_types": {t: SIGNAL_TYPES[t]["hint"] for t in types},
        "lookback_days": days,
    }, ensure_ascii=False)
    try:
        data, _model = complete_json(system, user, max_tokens=700)
    except AIUnavailableError:
        return template_queries(client, types, location, focus)
    plans: list[dict] = []
    for item in (data or {}).get("queries", []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "").lower()
        query = re.sub(r"\bsite:\S+", "", str(item.get("query") or "")).strip()
        if kind not in types or not query:
            continue
        plan = {"type": kind, "query": query[:200], "news": bool(item.get("news")) and kind not in ("hiring", "intent")}
        if kind == "hiring":
            plan["domains"] = JOB_BOARD_DOMAINS
        elif kind == "intent":
            plan["domains"] = INTENT_DOMAINS
        plans.append(plan)
    cap = 10 if web_search_status()["has_key"] else 7
    return plans[:cap] or template_queries(client, types, location, focus)[:cap]


def _run_searches(plans: list[dict], days: int, per_query: int) -> tuple[list[dict], list[str], list[str]]:
    def run(plan: dict) -> tuple[dict, dict | None, str | None]:
        try:
            result = search_web(
                plan["query"], news=plan.get("news", False), days=days if plan["type"] != "intent" else max(days, 30),
                max_results=per_query, include_domains=plan.get("domains"),
            )
            return plan, result, None
        except (WebSearchError, httpx.HTTPError, ValueError) as exc:
            return plan, None, f"{plan['type']}: {str(exc)[:140]}"

    rows: list[dict] = []
    errors: list[str] = []
    providers: list[str] = []
    seen: set[str] = set()
    with ThreadPoolExecutor(max_workers=parallel_searches()) as pool:
        for plan, result, error in pool.map(run, plans):
            if error:
                errors.append(error)
                continue
            if result and result.get("provider") and result["provider"] not in providers:
                providers.append(result["provider"])
            for row in (result or {}).get("results", []):
                host = urlparse(row["url"]).netloc.lower().removeprefix("www.")
                if row["url"] in seen or any(host == d or host.endswith("." + d) for d in SKIP_RESULT_DOMAINS):
                    continue
                seen.add(row["url"])
                rows.append({**row, "type_hint": plan["type"]})
    return rows, errors, providers


EXTRACT_SYSTEM = """You are a B2B signal analyst for {seller}. {seller} sells: {offer}
Their ideal customers: {icp}
From the numbered web results, extract concrete buying signals: a specific, named company (not a list article,
not a job aggregator, not {seller} or its competitors) showing a trigger that makes it a good prospect for {seller} now.
Reply ONLY with JSON: {{"signals": [{{"result": <number>, "company": "<company name>", "domain": "<company domain or null>",
"location": "<city/country or null>", "signal_type": "<one of: {types}>", "title": "<short headline, max 12 words>",
"summary": "<1 sentence: what happened>", "why_relevant": "<1 sentence: why this is a good moment for {seller} to reach out>",
"published": "<YYYY-MM-DD or null>", "strength": <0-100: fresh, specific and well matched = high>}}]}}
Rules: only use facts in the results; one entry per company and signal; skip anything that doesn't match the ideal customer;
for job posts the company is the employer; for forum posts use the poster's company if named, otherwise "Forum post: <topic>".
Return at most {limit} signals, strongest first. Return {{"signals": []}} if nothing qualifies."""


_EMPTY_WORDS = {"", "null", "none", "n/a", "na", "unknown", "not specified", "-"}


def _clean_text(value: Any, limit: int) -> str | None:
    """Model output sometimes says "null" or "unknown" as text; treat that as empty."""
    if value is None:
        return None
    text = str(value).strip()
    return None if text.lower() in _EMPTY_WORDS else text[:limit]


def extract_signals(client: ClientProfile, rows: list[dict], types: list[str], limit: int) -> list[dict]:
    if not rows:
        return []
    lines = []
    for index, row in enumerate(rows[:32], start=1):
        lines.append(
            f"[{index}] ({row.get('type_hint')}) {row['title']} | {row.get('source')} | {row.get('published') or 'no date'}\n"
            f"    {row['url']}\n    {row.get('snippet', '')[:240]}"
        )
    system = EXTRACT_SYSTEM.format(
        seller=client.name, offer=(client.offer or "")[:500], icp=(client.icp or "")[:500],
        types=", ".join(types), limit=limit,
    )
    data, _model = complete_json(system, "\n".join(lines), max_tokens=2600)
    items = (data or {}).get("signals", []) if isinstance(data, dict) else []
    own = normalize_domain(client.website) or ""
    out: list[dict] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            row = rows[int(item.get("result")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        company = re.sub(r"\s+", " ", str(item.get("company") or "")).strip()[:240]
        kind = str(item.get("signal_type") or row.get("type_hint") or "").lower()
        if not company or kind not in SIGNAL_TYPES:
            continue
        domain = normalize_domain(str(item.get("domain") or "")) if item.get("domain") else None
        if domain and own and domain == own:
            continue
        try:
            strength = max(0, min(100, int(item.get("strength") or 50)))
        except (TypeError, ValueError):
            strength = 50
        published = str(item.get("published") or row.get("published") or "")[:10] or None
        out.append({
            "company": company,
            "domain": domain,
            "location": _clean_text(item.get("location"), 180),
            "signal_type": kind,
            "title": str(item.get("title") or row["title"])[:400],
            "summary": str(item.get("summary") or row.get("snippet") or "")[:1000] or None,
            "why_relevant": str(item.get("why_relevant") or "")[:1000] or None,
            "url": row["url"][:1000],
            "source": row.get("source"),
            "published": published if published and re.match(r"^\d{4}-\d{2}-\d{2}$", published) else None,
            "strength": strength,
        })
    return out[:limit]


def _dedupe_key(item: dict) -> str:
    company = normalize_company(item.get("company") or "") or (item.get("company") or "").lower()
    target = item.get("domain") or item.get("url") or ""
    return f"{item.get('signal_type')}|{company}|{target}"[:400]


def save_signals(db: Session, client_id: int | None, items: list[dict], found_by: str,
                 lead: Lead | None = None) -> list[Signal]:
    saved: list[Signal] = []
    for item in items:
        key = _dedupe_key(item)
        existing = db.scalar(select(Signal).where(Signal.client_id == client_id, Signal.dedupe_key == key))
        if existing:
            continue
        signal = Signal(
            client_id=client_id,
            campaign_id=lead.campaign_id if lead else None,
            lead_id=lead.id if lead else None,
            dedupe_key=key,
            company=item["company"][:240],
            domain=item.get("domain"),
            location=item.get("location"),
            signal_type=item["signal_type"],
            title=item["title"][:400],
            summary=item.get("summary"),
            why_relevant=item.get("why_relevant"),
            url=item.get("url"),
            source=item.get("source"),
            published=item.get("published"),
            strength=int(item.get("strength") or 50),
            status="new",
            found_by=found_by,
        )
        db.add(signal)
        db.flush()
        saved.append(signal)
    db.commit()
    return saved


def hunt_signals(
    db: Session,
    client: ClientProfile,
    *,
    signal_types: list[str] | None = None,
    location: str | None = None,
    focus: str | None = None,
    days: int = 30,
    limit: int = 15,
) -> dict:
    """Search the live web for companies showing signals that matter to ``client``."""

    types = [t for t in clean_signal_types(signal_types, client.signal_types or RINGO_DEFAULT["signal_types"])
             if t in HUNT_TYPES]
    if not types:
        types = [t for t in (client.signal_types or []) if t in HUNT_TYPES] or ["funding", "hiring", "expansion"]
    days = max(1, min(int(days or 30), 365))
    limit = max(1, min(int(limit or 15), 30))
    location = (location or "").strip()[:120] or None
    focus = (focus or "").strip()[:200] or None

    plans = plan_queries(client, types, location or ", ".join(client.locations or []) or None, focus, days)
    rows, errors, providers = _run_searches(plans, days, per_query=6)
    if not rows and errors:
        raise SignalError("Web search failed: " + "; ".join(errors[:3]))
    items = extract_signals(client, rows, types, limit)
    saved = save_signals(db, client.id, items, found_by="hunt")
    saved_ids = {s.id for s in saved}
    known: list[Signal] = []
    for item in items:  # signals we had already found stay useful for the answer
        existing = db.scalar(select(Signal).where(Signal.client_id == client.id, Signal.dedupe_key == _dedupe_key(item)))
        if existing and existing.id not in saved_ids and existing.status != "dismissed":
            known.append(existing)
    names = {client.id: client.name}
    return {
        "client_id": client.id,
        "client": client.name,
        "signal_types": types,
        "queries": [p["query"] for p in plans],
        "providers": providers,
        "results_read": len(rows),
        "found": len(items),
        "new": len(saved),
        "duplicates": len(items) - len(saved),
        "errors": errors,
        "signals": [signal_dict(s, names) for s in saved]
        + [{**signal_dict(s, names), "already_known": True} for s in known],
    }


# ---------------------------------------------------------------- company check
def _dns_facts(domain: str) -> dict:
    try:
        import dns.resolver  # type: ignore
    except ImportError:  # pragma: no cover
        return {}
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 5.0
    facts: dict[str, Any] = {"email_provider": None, "spf": None, "dmarc": None, "dmarc_policy": None, "mx": []}

    def txt(name: str) -> list[str]:
        try:
            return [b"".join(r.strings).decode("utf-8", "ignore") for r in resolver.resolve(name, "TXT")]
        except Exception:  # noqa: BLE001 - any DNS failure means "not found"
            return []

    try:
        mx = sorted(resolver.resolve(domain, "MX"), key=lambda r: r.preference)
        facts["mx"] = [str(r.exchange).rstrip(".").lower() for r in mx][:3]
    except Exception:  # noqa: BLE001
        facts["mx"] = []
    for label, hosts in EMAIL_PROVIDERS:
        if any(m.endswith(h) for m in facts["mx"] for h in hosts):
            facts["email_provider"] = label
            break
    if facts["mx"] and not facts["email_provider"]:
        facts["email_provider"] = "Other / self-hosted"
    facts["spf"] = any(t.lower().startswith("v=spf1") for t in txt(domain))
    dmarc = next((t for t in txt(f"_dmarc.{domain}") if t.lower().startswith("v=dmarc1")), None)
    facts["dmarc"] = bool(dmarc)
    if dmarc:
        match = re.search(r"\bp=(\w+)", dmarc, re.I)
        facts["dmarc_policy"] = match.group(1).lower() if match else None
    return facts


def _greenhouse_owner_ok(slug: str, company: str | None) -> bool:
    if not company:
        return True
    try:
        response = httpx.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}", headers={"User-Agent": USER_AGENT}, timeout=6.0)
        name = str(response.json().get("name") or "") if response.status_code == 200 else ""
    except (httpx.HTTPError, ValueError):
        return True
    wanted, got = normalize_company(company), normalize_company(name)
    return not got or got.startswith(wanted) or wanted.startswith(got)


def _job_board(slugs: list[str], company: str | None = None) -> dict | None:
    for slug in slugs:
        if not slug:
            continue
        boards = [
            ("Greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
             lambda d: [(j.get("title"), j.get("absolute_url")) for j in d.get("jobs", [])],
             f"https://job-boards.greenhouse.io/{slug}"),
            ("Lever", f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=200",
             lambda d: [(j.get("text"), j.get("hostedUrl")) for j in (d if isinstance(d, list) else [])],
             f"https://jobs.lever.co/{slug}"),
            ("Ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
             lambda d: [(j.get("title"), j.get("jobUrl")) for j in d.get("jobs", [])],
             f"https://jobs.ashbyhq.com/{slug}"),
        ]
        for name, url, parse, page in boards:
            try:
                response = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=8.0)
            except httpx.HTTPError:
                continue
            if response.status_code != 200:
                continue
            try:
                jobs = [(str(t or ""), u) for t, u in parse(response.json()) if t]
            except (ValueError, AttributeError, TypeError):
                continue
            if jobs and (name != "Greenhouse" or _greenhouse_owner_ok(slug, company)):
                return {"board": name, "url": page, "jobs": jobs}
    return None


def _sec_form_d(company: str, days: int = 365) -> dict | None:
    wanted = normalize_company(company)
    if not wanted or len(wanted) < 3:
        return None
    end = date.today()
    start = end - timedelta(days=days)
    url = (
        f"https://efts.sec.gov/LATEST/search-index?q={quote_plus(chr(34) + company + chr(34))}&forms=D"
        f"&dateRange=custom&startdt={start.isoformat()}&enddt={end.isoformat()}"
    )
    try:
        response = httpx.get(url, headers={"User-Agent": SEC_USER_AGENT}, timeout=10.0)
        hits = response.json().get("hits", {}).get("hits", []) if response.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        return None
    for hit in hits:
        source = hit.get("_source") or {}
        for display in source.get("display_names") or []:
            name = re.sub(r"\s*\(CIK \d+\)\s*$", "", str(display)).strip()
            if normalize_company(name) == wanted:
                cik = (source.get("ciks") or [""])[0].lstrip("0")
                return {
                    "name": name,
                    "file_date": source.get("file_date"),
                    "location": (source.get("biz_locations") or [None])[0],
                    "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=D",
                }
    return None


def _clearbit_domain(company: str) -> str | None:
    """Free, keyless company-name -> domain lookup (Clearbit autocomplete)."""

    try:
        response = httpx.get("https://autocomplete.clearbit.com/v1/companies/suggest",
                             params={"query": company[:80]}, headers={"User-Agent": USER_AGENT}, timeout=6.0)
        rows = response.json() if response.status_code == 200 else []
    except (httpx.HTTPError, ValueError):
        return None
    wanted = normalize_company(company)
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and normalize_company(str(row.get("name") or "")) == wanted and row.get("domain"):
            return normalize_domain(str(row["domain"]))
    return None


def _find_domain(company: str) -> str | None:
    found = _clearbit_domain(company)
    if found:
        return found
    try:
        result = search_web(f"{company} official website", max_results=5)
    except (WebSearchError, httpx.HTTPError):
        return None
    skip = SKIP_RESULT_DOMAINS | {"wikipedia.org", "crunchbase.com", "yelp.com", "bloomberg.com", "glassdoor.com",
                                  "indeed.com", "zoominfo.com", "bbb.org", "google.com"}
    first_word = (normalize_company(company).split() or [""])[0]
    for row in result.get("results", []):
        host = normalize_domain(row["url"]) or ""
        if host and not any(host == s or host.endswith("." + s) for s in skip):
            if not first_word or first_word[:4] in host.replace("-", ""):
                return host
    return None


def check_company(company: str | None = None, website: str | None = None, *, include_news: bool = True) -> dict:
    """Collect signals for one company from free public sources."""

    company = re.sub(r"\s+", " ", str(company or "")).strip()[:200]
    domain = normalize_domain(website) if website else None
    if not company and not domain:
        raise SignalError("Give a company name or website")
    if not domain and company:
        domain = _find_domain(company)
    if not company and domain:
        company = domain.split(".")[0].replace("-", " ").title()

    facts: dict[str, Any] = {"domain": domain}
    found: list[dict] = []
    raw_html = ""

    def add(kind: str, title: str, summary: str | None, url: str | None, strength: int,
            published: str | None = None, source: str | None = None) -> None:
        found.append({"company": company, "domain": domain, "location": None, "signal_type": kind,
                      "title": title[:400], "summary": summary, "why_relevant": None, "url": url,
                      "source": source, "published": published, "strength": strength})

    tasks: dict[str, Callable[[], Any]] = {}
    if domain:
        tasks["dns"] = lambda: _dns_facts(domain)
        tasks["home"] = lambda: fetch_text(f"https://{domain}", 3000)
        slugs = list(dict.fromkeys([domain.split(".")[0], normalize_company(company),
                                    re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")]))
        tasks["jobs"] = lambda: _job_board(slugs[:3], company)
    tasks["sec"] = lambda: _sec_form_d(company)
    if include_news:
        tasks["news"] = lambda: search_web(
            f'"{company}" (raises OR funding OR appoints OR hires OR expands OR opens OR launches OR partners OR acquires OR contract)',
            news=True, days=90, max_results=8)

    results: dict[str, Any] = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, future in futures.items():
            try:
                results[name] = future.result(timeout=40)
            except Exception as exc:  # noqa: BLE001 - one failing source must not stop the others
                results[name] = None
                facts.setdefault("errors", []).append(f"{name}: {str(exc)[:100]}")

    dns_facts = results.get("dns") or {}
    if dns_facts:
        facts.update({k: dns_facts.get(k) for k in ("email_provider", "spf", "dmarc", "dmarc_policy")})
        if dns_facts.get("mx"):
            if not dns_facts.get("spf"):
                add("email_setup", "No SPF record on their domain",
                    f"{domain} sends email via {dns_facts.get('email_provider')} but has no SPF record, so their emails "
                    "are more likely to land in spam.", None, 75, source="DNS")
            if not dns_facts.get("dmarc"):
                add("email_setup", "No DMARC record on their domain",
                    f"{domain} has no DMARC policy: spoofing risk and weaker deliverability.", None, 70, source="DNS")
            elif dns_facts.get("dmarc_policy") == "none":
                add("email_setup", "DMARC set to p=none (monitoring only)",
                    f"{domain} publishes DMARC but doesn't enforce it.", None, 50, source="DNS")

    home = results.get("home")
    if home:
        raw_html = home[1].lower()
        tech = [name for name, needles in TECH_FINGERPRINTS.items() if any(n in raw_html for n in needles)]
        facts["tech"] = tech
        if tech:
            add("tech_stack", "Uses " + ", ".join(tech[:6]),
                f"Detected on {domain}: {', '.join(tech)}.", f"https://{domain}", 35, source="Website")
        facts["careers_page"] = bool(re.search(r"href=[\"'][^\"']*(careers|jobs|join-us|work-with-us)", raw_html))

    board = results.get("jobs")
    if board:
        jobs = board["jobs"]
        sales = [t for t, _u in jobs if SALES_ROLE_RE.search(t)]
        facts["open_jobs"] = len(jobs)
        facts["sales_jobs"] = sales[:10]
        if sales:
            add("hiring", f"Hiring {len(sales)} sales/growth role(s): " + ", ".join(sales[:3]),
                f"{len(jobs)} open job(s) on {board['board']}, including {', '.join(sales[:5])}.", board["url"], 85,
                source=board["board"])
        else:
            add("hiring", f"{len(jobs)} open job(s) on {board['board']}",
                "Examples: " + ", ".join(t for t, _u in jobs[:4]), board["url"], 60 if len(jobs) >= 10 else 45,
                source=board["board"])
    elif facts.get("careers_page"):
        facts["open_jobs"] = None

    sec = results.get("sec")
    if sec:
        add("funding", "Filed SEC Form D (fundraise)",
            f"{sec['name']} filed a Form D on {sec['file_date']}{' (' + sec['location'] + ')' if sec.get('location') else ''}.",
            sec["url"], 80, published=sec.get("file_date"), source="SEC EDGAR")

    news = results.get("news") or {}
    core = (normalize_company(company).split() or [""])[0]
    noise = re.compile(r"\b(review|reviews|pricing|cost|vs\.?|alternatives?|how to|what is|guide|login|tutorial)\b", re.I)
    root = (domain or "").split(".")[0]
    kept = 0
    for row in news.get("results", [])[:8]:
        title = row["title"]
        if core and core not in normalize_company(title):
            continue
        if company != company.lower() and not re.search(r"(?<![\w-])" + re.escape(company.split(",")[0].strip()) + r"(?![\w-])", title):
            continue  # "Ramp" the company, not "on-ramp"
        if len(title.split()) < 4 or noise.search(title) or kept >= 4:
            continue
        kind = next((name for name, rule in NEWS_TYPE_RULES if rule.search(title)), "news")
        if kind == "news" and not (root and root in (row.get("snippet", "") + row["url"]).lower()):
            continue  # unclassified mention of an ambiguous name: skip
        kept += 1
        add(kind, row["title"], row.get("snippet") or None, row["url"], 60 if kind != "news" else 40,
            published=row.get("published"), source=row.get("source"))

    found.sort(key=lambda s: s["strength"], reverse=True)
    return {"company": company, "domain": domain, "facts": facts, "signals": found}


# ---------------------------------------------------------------- leads & campaigns
def add_signals_to_campaign(db: Session, signal_ids: list[int], campaign: Campaign) -> dict:
    added = linked = 0
    lead_ids: list[int] = []
    for signal_id in signal_ids[:100]:
        signal = db.get(Signal, int(signal_id))
        if not signal:
            continue
        website = f"https://{signal.domain}" if signal.domain else None
        key = make_dedupe_key(signal.company, website, None)
        lead = db.scalar(select(Lead).where(Lead.campaign_id == campaign.id, Lead.dedupe_key == key))
        note = f"Signal ({SIGNAL_TYPES.get(signal.signal_type, {}).get('label', signal.signal_type)}): {signal.title}"
        if lead:
            linked += 1
            notes = list(lead.validation_notes or [])
            if note not in notes:
                lead.validation_notes = notes + [note]
        else:
            lead = Lead(
                campaign_id=campaign.id,
                dedupe_key=key,
                company_name=signal.company,
                website=website,
                domain=signal.domain,
                industry=campaign.industry,
                city=(signal.location or "").split(",")[0].strip()[:120] or None,
                description=signal.summary,
                source_names=["RINGO Signals"],
                source_urls=[signal.url] if signal.url else [],
                score=max(30, min(100, signal.strength)),
                status="needs_review",
                validation_notes=[note],
                ai_fit_reason=signal.why_relevant,
                phones=[],
                emails=[],
                decision_makers=[],
            )
            db.add(lead)
            db.flush()
            added += 1
        signal.status = "added"
        signal.lead_id = lead.id
        signal.campaign_id = campaign.id
        lead_ids.append(lead.id)
    db.commit()
    return {"added": added, "linked": linked, "lead_ids": lead_ids, "campaign_id": campaign.id}


def scan_campaign_leads(session_factory: Callable[[], Session], campaign_id: int, limit: int = 15,
                        client_id: int | None = None, include_news: bool = False) -> dict:
    """Check the top leads of a campaign for signals (run in the background)."""

    totals = {"checked": 0, "signals": 0, "errors": 0}
    with session_factory() as db:
        leads = list(db.scalars(
            select(Lead).where(Lead.campaign_id == campaign_id, Lead.domain.is_not(None))
            .order_by(Lead.score.desc(), Lead.id).limit(max(1, min(int(limit or 15), 40)))
        ))
        if client_id is None:
            client_id = ensure_self_profile(db).id
        for lead in leads:
            try:
                result = check_company(lead.company_name, lead.website or lead.domain, include_news=include_news)
            except (SignalError, httpx.HTTPError, WebSearchError):
                totals["errors"] += 1
                continue
            items = [s for s in result["signals"] if s["signal_type"] != "tech_stack" or s["strength"] >= 50]
            for item in items:
                item["company"] = lead.company_name
                item["location"] = lead.city
            saved = save_signals(db, client_id, items, found_by="lead_scan", lead=lead)
            totals["checked"] += 1
            totals["signals"] += len(saved)
    return totals


def list_signals(db: Session, *, client_id: int | None = None, status: str | None = None,
                 signal_type: str | None = None, campaign_id: int | None = None, limit: int = 100) -> list[Signal]:
    stmt = select(Signal)
    if client_id:
        stmt = stmt.where(Signal.client_id == client_id)
    if status and status != "all":
        stmt = stmt.where(Signal.status == status)
    elif not status:
        stmt = stmt.where(Signal.status != "dismissed")
    if signal_type:
        stmt = stmt.where(Signal.signal_type == signal_type)
    if campaign_id:
        stmt = stmt.where(Signal.campaign_id == campaign_id)
    stmt = stmt.order_by(Signal.created_at.desc(), Signal.strength.desc()).limit(max(1, min(int(limit or 100), 300)))
    return list(db.scalars(stmt))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
