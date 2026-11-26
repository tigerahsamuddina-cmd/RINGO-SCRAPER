"""Free decision-maker finder.

1. Public web search (Tavily, free) for LinkedIn profile *search results* that
   mention the company. RINGO never logs in to LinkedIn and never opens a
   profile page: it only reads the public title/snippet a search engine shows,
   e.g. "Dana Lee - Owner - CoolBreeze HVAC | LinkedIn".
2. For every person without an email (found here or earlier on the company
   website) it builds the likely work-email patterns (dana@, dana.lee@ ...).
3. Each guess is checked with the free built-in checks and, when a Reoon key is
   set, a deep mailbox check. Reoon credits are budgeted per run.

Nothing here costs money and nothing touches a LinkedIn account.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from sqlalchemy.orm import Session

from app.models import Lead
from app.services.decision_makers import (
    decision_maker_priority,
    merge_decision_makers,
    normalize_linkedin_profile,
    normalize_person_name,
)
from app.services.email_verify import deep_available, verify_email
from app.services.web_search import WebSearchError, search_web

SOURCE = "Public web search (LinkedIn result)"
COMPANY_SUFFIXES = {
    "llc", "inc", "incorporated", "co", "company", "corp", "corporation", "ltd", "limited", "plc", "pllc", "lp",
    "llp", "group", "the", "and", "of", "services", "service", "pvt", "gmbh", "sa", "srl", "bv", "pty",
}
NAME_STOP = {
    "linkedin", "profile", "jobs", "company", "page", "careers", "team", "official", "hiring", "inc", "llc",
    "services", "group", "the", "about", "contact", "posts", "view",
}
DECISION_WORDS = re.compile(
    r"\b(owner|co-?owner|founder|co-?founder|ceo|chief|president|principal|partner|managing|director|"
    r"general manager|gm|vp|vice president|head of|operations manager|office manager|manager|cto|coo|cfo|cmo)\b",
    re.I,
)
PATTERNS = ("first", "first.last", "firstlast", "flast", "f.last", "first_last", "last", "firstl")
MAX_PEOPLE_PER_COMPANY = 4


def _ascii(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "")
    return value.encode("ascii", "ignore").decode("ascii")


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _ascii(value).lower())


def company_keys(company: str | None, domain: str | None) -> list[str]:
    """Ways a company can be written: 'coolbreezehvac', 'coolbreeze' (from domain)."""
    keys: list[str] = []
    tokens = [t for t in re.findall(r"[a-z0-9]+", _ascii(company or "").lower()) if t not in COMPANY_SUFFIXES]
    if tokens:
        joined = "".join(tokens)
        if len(joined) >= 4:
            keys.append(joined)
    root = (domain or "").lower().removeprefix("www.").split(".")[0]
    if len(root) >= 4 and root not in keys:
        keys.append(root)
    return keys


def _mentions_company(text: str, keys: list[str]) -> bool:
    squashed = _squash(text)
    return any(key in squashed for key in keys)


def _looks_like_name(value: str) -> bool:
    words = value.split()
    if not 2 <= len(words) <= 4:
        return False
    for word in words:
        bare = word.strip(".,'’-")
        if not bare or bare.lower() in NAME_STOP or any(ch.isdigit() for ch in bare):
            return False
        if not (bare[0].isupper() or bare.lower() in {"de", "van", "von", "da", "del", "la", "le", "bin", "al"}):
            return False
    return True


def _clean_name(value: str) -> str:
    value = re.sub(r"\(.*?\)", " ", value)  # "Dana Lee (She/Her)"
    value = re.split(r",\s*(?:[A-Z]{2,6}\b)", value)[0]  # "Dana Lee, MBA"
    value = re.sub(r"\b(?:Dr|Mr|Mrs|Ms|Eng)\.?\s+", "", value)
    return re.sub(r"\s+", " ", value).strip(" -–—|·")


def _profile_url(value: str) -> str | None:
    # Country mirrors (za.linkedin.com, pl.linkedin.com ...) are the same public profile.
    value = re.sub(r"^(https?://)[a-z]{2,3}\.linkedin\.com/", r"\1www.linkedin.com/", value.strip(), flags=re.I)
    return normalize_linkedin_profile(value)


def _usable_job(value: str) -> bool:
    return bool(re.search(r"[A-Za-z]{2}", value or "")) and value.strip("- ").lower() not in {"n/a", "none", "--"}


def parse_linkedin_result(row: dict, keys: list[str], company: str = "") -> dict | None:
    """Turn one search result into a person, only if it clearly belongs to this company."""
    url = _profile_url(str(row.get("url") or ""))
    if not url or "/in/" not in url:
        return None
    title = re.sub(r"\s*[|·]\s*LinkedIn.*$", "", str(row.get("title") or ""), flags=re.I).strip()
    snippet = str(row.get("snippet") or "")
    if not title or not _mentions_company(title + " " + snippet, keys):
        return None
    parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", title) if p.strip()]
    if not parts:
        return None
    name = _clean_name(parts[0])
    if not _looks_like_name(name):
        return None
    company_words = {t for t in re.findall(r"[a-z0-9]+", _ascii(company).lower()) if t not in COMPANY_SUFFIXES}
    name_words = {w.lower() for w in re.findall(r"[A-Za-z]+", _ascii(name))}
    if len(name_words & company_words) >= 2 or _mentions_company(name, keys):
        return None  # "Baker Brothers Dallas": a company account, not a person
    job = ""
    role = re.search(r"Current role:\s*([^\n·|]{2,80}?)\s*(?:Seniority:|Location:|Experience:|$|\n|·)", snippet)
    for part in parts[1:]:
        if not _usable_job(part):
            continue
        at = re.split(r"\s+(?:at|@)\s+", part, maxsplit=1, flags=re.I)
        if len(at) == 2 and _mentions_company(at[1], keys):
            job = at[0]
            break
        if not _mentions_company(part, keys) and len(part) <= 80:
            job = part  # "Dana Reyes - Owner - CoolBreeze HVAC": the middle part is the job title
            break
    if not job and role and _usable_job(role.group(1)):
        job = role.group(1)
    if not job:
        match = re.search(r"([A-Z][\w&/,\- ]{1,50}?)\s+(?:at|@)\s+([^.·|\n]{2,80})", snippet)
        if match and _mentions_company(match.group(2), keys):
            job = match.group(1)
    job = re.sub(r"\s+", " ", job).strip(" ,-")[:120]
    return {"name": name, "title": job or None, "linkedin_url": url}


def search_people(lead: Lead, *, max_results: int = 10) -> tuple[list[dict], str | None]:
    """Find this company's decision-makers in public search results. Returns (people, error)."""
    keys = company_keys(lead.company_name, lead.domain)
    if not keys:
        return [], "Company name is too short to search reliably."
    place = lead.city or lead.region or ""
    query = (f'"{lead.company_name}" {place} owner OR founder OR CEO OR president OR director OR manager').strip()
    try:
        found = search_web(query, max_results=max_results, include_domains=["linkedin.com"])
    except WebSearchError as exc:
        return [], str(exc)[:200]
    rows = found.get("results") or []
    people: list[dict] = []
    for row in rows:
        person = parse_linkedin_result(row, keys, lead.company_name or "")
        if person and not any(normalize_person_name(p["name"]) == normalize_person_name(person["name"]) for p in people):
            people.append(person)
    # A title missing from the profile result is often in another result: "Bubba Thurman, president of ...".
    text = " \n ".join(f"{r.get('title') or ''} {r.get('snippet') or ''}" for r in rows)
    for person in people:
        if person.get("title"):
            continue
        match = re.search(re.escape(person["name"]) + r"\W{1,4}(?:the\s+)?((?:co-?)?(?:owner|founder|ceo|president|"
                          r"general manager|vice president[\w ]{0,30}?|managing director|director[\w ]{0,25}?))"
                          r"\s+(?:of|at)\b", text, re.I)
        if match:
            person["title"] = match.group(1).strip().title().replace("Ceo", "CEO")
    # Decision-makers first; people with no recognisable role are kept only if nothing better exists.
    people.sort(key=lambda p: -decision_maker_priority(p))
    senior = [p for p in people if decision_maker_priority(p) > 0]
    return (senior or people[:1])[:MAX_PEOPLE_PER_COMPANY], None


# ============================================================== email guessing

def _name_parts(name: str) -> tuple[str, str] | None:
    words = [re.sub(r"[^a-z]", "", _ascii(w).lower()) for w in _clean_name(name).split()]
    words = [w for w in words if w]
    if len(words) < 2:
        return None
    return words[0], words[-1]


def build_email(pattern: str, first: str, last: str, domain: str) -> str:
    local = {
        "first": first, "first.last": f"{first}.{last}", "firstlast": f"{first}{last}", "flast": f"{first[0]}{last}",
        "f.last": f"{first[0]}.{last}", "first_last": f"{first}_{last}", "last": last, "firstl": f"{first}{last[0]}",
    }[pattern]
    return f"{local}@{domain}"


def detect_pattern(people: list[dict], domain: str) -> str | None:
    """Learn the company's pattern from a real person's address we already have (e.g. dana.lee@ -> first.last)."""
    for person in people:
        email = str(person.get("email") or "").lower()
        parts = _name_parts(str(person.get("name") or ""))
        if not parts or not email.endswith("@" + domain):
            continue
        for pattern in PATTERNS:
            if build_email(pattern, *parts, domain) == email:
                return pattern
    return None


def guesses_for(name: str, domain: str, known_pattern: str | None) -> list[str]:
    parts = _name_parts(name)
    if not parts:
        return []
    order = [known_pattern] + [p for p in PATTERNS if p != known_pattern] if known_pattern else list(PATTERNS)
    out: list[str] = []
    for pattern in order:
        email = build_email(pattern, *parts, domain)
        if email not in out:
            out.append(email)
    return out


def find_email(db: Session, name: str, domain: str, known_pattern: str | None, budget: dict) -> dict:
    """Try the likely addresses. With Reoon: stop at the first real mailbox. Without: keep the best guess."""
    guesses = guesses_for(name, domain, known_pattern)
    if not guesses:
        return {"email": None, "status": "no_guess", "note": "Need a first and last name to guess an email."}
    deep = deep_available()
    if not deep or budget["reoon_left"] <= 0:
        check = verify_email(db, guesses[0])
        if check["result"] == "invalid":
            return {"email": None, "status": "invalid", "note": check["note"]}
        why = "learned from a colleague's address" if known_pattern else "most common pattern"
        return {"email": guesses[0], "status": "guess", "pattern": known_pattern or PATTERNS[0],
                "note": f"Best guess ({why}); not mailbox-checked" + ("" if deep else ". Add a Reoon key to confirm.")}
    tries = guesses[:2] if known_pattern else guesses[:3]
    for email in tries:
        if budget["reoon_left"] <= 0:
            break
        check = verify_email(db, email, deep=True)
        if check.get("provider") == "reoon":
            budget["reoon_left"] -= 1
            budget["reoon_used"] += 1
        note = check.get("note") or ""
        if check["result"] == "valid":
            return {"email": email, "status": "valid", "note": note}
        if "catch-all" in note.lower():
            # The domain accepts every address, so no checker can tell which one is real.
            return {"email": guesses[0], "status": "risky", "note": "Catch-all domain: best guess, can't be confirmed"}
        if check["result"] == "unknown":
            return {"email": email, "status": "guess", "note": note or "Mail server didn't answer"}
    return {"email": None, "status": "not_found", "note": f"None of the {len(tries)} likely addresses exist"}


# ============================================================== one company

def find_people_for_lead(db: Session, lead: Lead, *, budget: dict, search: bool = True) -> dict:
    report: dict[str, Any] = {"lead_id": lead.id, "company": lead.company_name, "new_people": 0,
                              "emails_found": 0, "emails_guessed": 0, "people": [], "error": None}
    domain = (lead.domain or "").lower().removeprefix("www.")
    if not domain:
        report["error"] = "No website/domain: add one first."
        return report
    existing = [dict(p) for p in (lead.decision_makers or []) if isinstance(p, dict)]
    found: list[dict] = []
    if search:
        found, error = search_people(lead)
        if error:
            report["error"] = error
    for person in found:
        person.update({"source_name": SOURCE, "confidence": 0.6, "email_provenance": None})
    people = merge_decision_makers(existing, found, limit=len(existing) + len(found) + 1)
    before = {normalize_person_name(p.get("name")) for p in existing}
    report["new_people"] = sum(1 for p in people if normalize_person_name(p.get("name")) not in before)

    pattern = detect_pattern(people, domain)
    for person in people:
        if person.get("email") or (decision_maker_priority(person) <= 0 and person.get("source_name") != SOURCE):
            continue
        result = find_email(db, str(person.get("name") or ""), domain, pattern, budget)
        entry = {"name": person.get("name"), "title": person.get("title"), "email": result.get("email"),
                 "status": result["status"], "note": result.get("note"), "linkedin_url": person.get("linkedin_url")}
        report["people"].append(entry)
        if not result.get("email"):
            continue
        person["email"] = result["email"]
        person["email_provenance"] = "pattern_guess"
        person["email_verification_status"] = {"valid": "valid", "risky": "risky"}.get(result["status"], "unverified")
        person["email_note"] = result.get("note")
        if result["status"] == "valid":
            report["emails_found"] += 1
            # A confirmed address is the best evidence of the company's pattern: use it for the next people.
            pattern = next((p for p in PATTERNS if build_email(p, *_name_parts(person["name"]), domain)
                            == result["email"]), None) or pattern
        else:
            report["emails_guessed"] += 1
    if people != existing:
        lead.decision_makers = people
    return report


def find_people(db: Session, leads: list[Lead], *, reoon_budget: int = 10, search: bool = True) -> dict:
    budget = {"reoon_left": max(0, reoon_budget), "reoon_used": 0}
    reports = [find_people_for_lead(db, lead, budget=budget, search=search) for lead in leads]
    db.commit()
    return {
        "companies": len(leads),
        "new_people": sum(r["new_people"] for r in reports),
        "emails_found": sum(r["emails_found"] for r in reports),
        "emails_guessed": sum(r["emails_guessed"] for r in reports),
        "reoon_used": budget["reoon_used"],
        "deep_checks": deep_available(),
        "results": reports,
    }
