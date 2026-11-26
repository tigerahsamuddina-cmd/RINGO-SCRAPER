"""Inbox health: is a sending domain set up so cold emails land in the inbox?

Free public lookups only (DNS + RDAP):
- MX: the domain can receive replies
- SPF: says which servers may send for the domain
- DKIM: signs every email (checked on the selectors common providers use)
- DMARC: tells inboxes what to do with unauthenticated mail (required by Gmail/Yahoo for bulk senders)
- Blocklists: Spamhaus DBL and SURBL domain lists
- Domain age: brand-new domains need a longer warm-up
Every problem comes with the exact DNS record to add.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone

import httpx

FREE_PROVIDERS = {
    "gmail.com": "Google", "googlemail.com": "Google", "outlook.com": "Microsoft", "hotmail.com": "Microsoft",
    "live.com": "Microsoft", "msn.com": "Microsoft", "yahoo.com": "Yahoo", "ymail.com": "Yahoo",
    "icloud.com": "Apple", "me.com": "Apple", "aol.com": "AOL", "proton.me": "Proton", "protonmail.com": "Proton",
    "zoho.com": "Zoho", "gmx.com": "GMX", "yandex.com": "Yandex",
}
SPF_INCLUDE = {
    "google": ("include:_spf.google.com", "v=spf1 include:_spf.google.com ~all"),
    "microsoft": ("include:spf.protection.outlook.com", "v=spf1 include:spf.protection.outlook.com -all"),
    "zoho": ("include:zohomail.com", "v=spf1 include:zohomail.com ~all"),
}
DKIM_SELECTORS = {
    "google": ["google"],
    "microsoft": ["selector1", "selector2"],
    "zoho": ["zmail", "zoho"],
}
COMMON_SELECTORS = ["default", "dkim", "mail", "k1", "s1", "s2", "selector1", "selector2", "google", "smtp", "mx"]
DKIM_HOWTO = {
    "google": "Google Admin → Apps → Google Workspace → Gmail → Authenticate email → Generate new record, add the "
              "TXT record it shows at google._domainkey, then click Start authentication.",
    "microsoft": "Microsoft Defender portal → Email & collaboration → Policies → Email authentication settings → DKIM → "
                 "pick the domain → add the two CNAME records it shows (selector1/selector2) → Enable.",
    "zoho": "Zoho Mail Admin → Domains → your domain → Email configuration → DKIM → Add selector, add the TXT record.",
}
WEIGHTS = {"mx": 15, "spf": 25, "dkim": 20, "dmarc": 20, "blocklist": 15, "age": 5}
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
CACHE_SECONDS = 600

_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


class InboxHealthError(ValueError):
    pass


class _NoDomain(Exception):
    pass


class _DnsTrouble(Exception):
    pass


def _lookup(name: str, rtype: str) -> list[str]:
    """[] = record type missing; raises _NoDomain for NXDOMAIN, _DnsTrouble when DNS can't answer."""
    import dns.exception
    import dns.resolver

    try:
        answers = dns.resolver.resolve(name, rtype, lifetime=6)
    except dns.resolver.NXDOMAIN as exc:
        raise _NoDomain(name) from exc
    except dns.resolver.NoAnswer:
        return []
    except (dns.resolver.NoNameservers, dns.exception.Timeout, dns.exception.DNSException) as exc:
        raise _DnsTrouble(str(exc)[:120]) from exc
    out = []
    for record in answers:
        if rtype == "TXT":
            out.append(b"".join(record.strings).decode("utf-8", "replace"))
        elif rtype == "MX":
            out.append(str(record.exchange).rstrip(".").lower())
        else:
            out.append(record.to_text().rstrip("."))
    return out


def _txt(name: str) -> list[str]:
    try:
        return _lookup(name, "TXT")
    except _NoDomain:
        return []


def _registered_on(domain: str) -> datetime | None:
    try:
        response = httpx.get(f"https://rdap.org/domain/{domain}", timeout=8.0, follow_redirects=True,
                             headers={"Accept": "application/rdap+json"})
        if response.status_code != 200:
            return None
        for event in response.json().get("events") or []:
            if event.get("eventAction") == "registration" and event.get("eventDate"):
                return datetime.fromisoformat(str(event["eventDate"]).replace("Z", "+00:00"))
    except (httpx.HTTPError, ValueError, TypeError):
        return None
    return None


def normalize_domain(value: str) -> str:
    value = (value or "").strip().lower()
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    value = re.sub(r"^[a-z]+://", "", value).split("/")[0].split(":")[0].removeprefix("www.").strip(".")
    if not DOMAIN_RE.match(value):
        raise InboxHealthError("Type a domain like yourcompany.com (or an email address).")
    return value


def _provider_from_mx(mx: list[str]) -> str | None:
    joined = " ".join(mx)
    if "google.com" in joined or "googlemail.com" in joined:
        return "google"
    if "outlook.com" in joined or "office365" in joined:
        return "microsoft"
    if "zoho" in joined:
        return "zoho"
    return None


PROVIDER_NAMES = {"google": "Google Workspace", "microsoft": "Microsoft 365", "zoho": "Zoho Mail"}


def _check(id_: str, label: str, status: str, summary: str, *, detail: str = "", fix: dict | None = None) -> dict:
    return {"id": id_, "label": label, "status": status, "summary": summary, "detail": detail, "fix": fix}


def _spf_walk(record: str, depth: int = 0, seen: set | None = None) -> tuple[int, set[str]]:
    """(DNS lookups the record triggers (limit 10), every domain it includes or redirects to, at any depth)."""
    seen = seen if seen is not None else set()
    count = 0
    for term in record.split()[1:]:
        term = term.lstrip("+-~?").lower()
        if term.startswith(("include:", "redirect=")):
            count += 1
            target = term.split(":", 1)[1] if term.startswith("include:") else term.split("=", 1)[1]
            if target in seen:
                continue
            seen.add(target)
            if depth < 4 and len(seen) < 20:
                try:
                    nested = next((t for t in _txt(target) if t.lower().startswith("v=spf1")), "")
                except _DnsTrouble:
                    nested = ""
                if nested:
                    count += _spf_walk(nested, depth + 1, seen)[0]
        elif term in ("a", "mx", "ptr") or term.startswith(("a:", "mx:", "ptr:", "exists:", "a/", "mx/")):
            count += 1
        elif term.startswith(("ip4:", "ip6:")):
            seen.add("#ip")  # servers listed by address
    return count, seen


def _managed_report(domain: str, owner: str, mailboxes: list[str]) -> dict:
    checks = [
        _check("managed", "Sending setup", "pass", f"{owner} handles SPF, DKIM and DMARC for {domain}",
               detail="There's nothing to add in DNS for a free mailbox."),
        _check("limits", "Daily volume", "warn", "Keep each free inbox to about 30-50 cold emails a day",
               detail="Free inboxes get flagged quickly when they send lots of cold email. Warm a new inbox up over "
                      "2-3 weeks, write to people who are likely to reply, and pause if replies say 'spam'."),
        _check("domain_tip", "Your own domain", "info", "Replies look more professional from your own domain",
               detail="When you can, send from addresses on a separate domain (for example tryringo.com) so your "
                      "main domain's reputation stays safe. Run this check on that domain once it's set up."),
    ]
    return {"domain": domain, "managed": True, "provider": owner, "score": None, "grade": "Managed",
            "checks": checks, "mailboxes": mailboxes, "checked_at": datetime.now(timezone.utc).isoformat()}


def check_domain(raw: str, *, mailboxes: list[str] | None = None, refresh: bool = False) -> dict:
    domain = normalize_domain(raw)
    mailboxes = mailboxes or []
    if domain in FREE_PROVIDERS:
        return _managed_report(domain, FREE_PROVIDERS[domain], mailboxes)
    with _cache_lock:
        cached = _cache.get(domain)
        if cached and not refresh and time.time() - cached[0] < CACHE_SECONDS:
            return {**cached[1], "mailboxes": mailboxes or cached[1].get("mailboxes", [])}

    checks: list[dict] = []
    trouble = False

    # ---------------------------------------------------------------- MX
    try:
        mx = _lookup(domain, "MX")
    except _NoDomain:
        raise InboxHealthError(f"{domain} doesn't exist in DNS. Check the spelling.")
    except _DnsTrouble:
        mx, trouble = [], True
    provider = _provider_from_mx(mx)
    provider_name = PROVIDER_NAMES.get(provider or "", "your email provider")
    if mx:
        checks.append(_check("mx", "Receives replies (MX)", "pass",
                             f"Mail goes to {PROVIDER_NAMES.get(provider or '', mx[0])}",
                             detail="Mail servers: " + ", ".join(mx[:4])))
    else:
        checks.append(_check("mx", "Receives replies (MX)", "fail", "No mail server: replies to this domain bounce",
                             detail="Add the MX records your email provider gives you (Google Workspace, Microsoft 365, "
                                    "Zoho...).",
                             fix={"type": "MX", "host": "@", "value": "Use the MX records from your email provider",
                                  "copy": False}))

    # ---------------------------------------------------------------- SPF
    try:
        txt = _lookup(domain, "TXT")
    except (_NoDomain, _DnsTrouble):
        txt, trouble = [], True
    spf = [t for t in txt if t.lower().startswith("v=spf1")]
    suggestion = SPF_INCLUDE.get(provider or "", ("", "v=spf1 include:<your provider's SPF domain> ~all"))
    if not spf:
        checks.append(_check("spf", "SPF", "fail", "Missing: inboxes can't tell who's allowed to send for you",
                             detail="Without SPF, Gmail and Outlook treat your cold emails as suspicious.",
                             fix={"type": "TXT", "host": "@", "value": suggestion[1], "copy": bool(provider)}))
    elif len(spf) > 1:
        checks.append(_check("spf", "SPF", "fail", f"{len(spf)} SPF records: only one is allowed, so both fail",
                             detail="Merge them into a single record. Current: " + " | ".join(spf),
                             fix={"type": "TXT", "host": "@", "value": suggestion[1] if provider else
                                  "Merge all include: parts into one v=spf1 … ~all record", "copy": bool(provider)}))
    else:
        record = spf[0]
        lowered = record.lower()
        lookups, reaches = _spf_walk(record)
        provider_domain = suggestion[0].split(":", 1)[1] if suggestion[0] else ""
        if re.search(r"(^|\s)\+?all\b", lowered) and not re.search(r"[~\-?]all\b", lowered):
            checks.append(_check("spf", "SPF", "fail", "Ends in +all: anyone can send as you",
                                 detail=record, fix={"type": "TXT", "host": "@", "value": suggestion[1],
                                                     "copy": bool(provider)}))
        elif lookups > 10:
            checks.append(_check("spf", "SPF", "fail", f"Too many lookups ({lookups} of max 10): SPF breaks",
                                 detail=record + " · Remove services you no longer send from."))
        elif provider and provider_domain not in reaches:
            if "redirect=" in lowered:
                fix = {"type": "TXT", "host": "@", "copy": False,
                       "value": f"Add {suggestion[0]} to the SPF record your redirect points to"}
            else:
                fixed = re.sub(r"\s([~\-?]all)\b", f" {suggestion[0]} \\1", record) \
                    if re.search(r"[~\-?]all", record) else record + f" {suggestion[0]} ~all"
                fix = {"type": "TXT", "host": "@", "value": fixed, "copy": True,
                       "note": "Replace your current SPF record with this one."}
            if "#ip" in reaches:
                checks.append(_check("spf", "SPF", "warn", f"Doesn't include {provider_name} by name",
                                     detail=record + " · It lists servers by IP address, which may cover your provider. "
                                            "To be safe, add " + suggestion[0] + ".", fix=fix))
            else:
                checks.append(_check("spf", "SPF", "fail", f"Doesn't include {provider_name}, so your emails fail SPF",
                                     detail=record, fix=fix))
        elif "?all" in lowered:
            checks.append(_check("spf", "SPF", "warn", "Set up, but ends in ?all (neutral)",
                                 detail=record + " · Use ~all so inboxes trust it.",
                                 fix={"type": "TXT", "host": "@", "value": record.replace("?all", "~all"),
                                      "copy": True}))
        else:
            checks.append(_check("spf", "SPF", "pass", f"Set up correctly ({lookups} of 10 lookups)", detail=record))

    # ---------------------------------------------------------------- DKIM
    selectors = list(dict.fromkeys(DKIM_SELECTORS.get(provider or "", []) + COMMON_SELECTORS))
    dkim_found = None
    for selector in selectors:
        try:
            records = _txt(f"{selector}._domainkey.{domain}")
        except _DnsTrouble:
            continue
        if any(re.search(r"(?:^|;)\s*p=[A-Za-z0-9+/]", r) for r in records):
            dkim_found = selector
            break
    if dkim_found:
        checks.append(_check("dkim", "DKIM signature", "pass", f"Found (selector \"{dkim_found}\")",
                             detail="Your emails are signed, so inboxes can trust they weren't changed."))
    else:
        how = DKIM_HOWTO.get(provider or "", "Turn on DKIM in your email provider's admin panel; it gives you a TXT "
                                             "or CNAME record to add.")
        checks.append(_check("dkim", "DKIM signature", "warn" if provider is None else "fail",
                             "Not found" + ("" if provider else " on the usual selectors"),
                             detail=how + ("" if provider else " (If your provider uses a custom selector, it may "
                                                                "already be on: send yourself an email and check "
                                                                "'dkim=pass' in the original headers.)"),
                             fix={"type": "TXT", "host": f"{DKIM_SELECTORS.get(provider or '', ['<selector>'])[0]}"
                                                         "._domainkey",
                                  "value": "Generated by your email provider", "copy": False}))

    # ---------------------------------------------------------------- DMARC
    try:
        dmarc = [t for t in _lookup(f"_dmarc.{domain}", "TXT") if t.lower().startswith("v=dmarc1")]
    except _NoDomain:
        dmarc = []
    except _DnsTrouble:
        dmarc, trouble = [], True
    dmarc_value = f"v=DMARC1; p=none; rua=mailto:dmarc@{domain}"
    if not dmarc:
        checks.append(_check("dmarc", "DMARC", "fail", "Missing: Gmail and Yahoo now require it for bulk senders",
                             detail="Start with p=none (monitor only: nothing gets blocked). You'll get daily "
                                    "reports at the rua address.",
                             fix={"type": "TXT", "host": "_dmarc", "value": dmarc_value, "copy": True}))
    elif len(dmarc) > 1:
        checks.append(_check("dmarc", "DMARC", "fail", "More than one DMARC record: inboxes ignore both",
                             detail=" | ".join(dmarc),
                             fix={"type": "TXT", "host": "_dmarc", "value": dmarc[0], "copy": True,
                                  "note": "Keep just one record."}))
    else:
        record = dmarc[0]
        policy = (re.search(r"\bp\s*=\s*(\w+)", record, re.I) or [None, "none"])[1].lower()
        has_rua = "rua=" in record.lower().replace(" ", "")
        note = {"none": "monitoring only (fine to start)", "quarantine": "failing mail goes to spam",
                "reject": "failing mail is blocked"}.get(policy, policy)
        checks.append(_check("dmarc", "DMARC", "pass" if has_rua or policy != "none" else "warn",
                             f"Set up: p={policy}, {note}" + ("" if has_rua else " · no report address"),
                             detail=record,
                             fix=None if has_rua else {"type": "TXT", "host": "_dmarc", "copy": True,
                                                       "value": record.rstrip("; ") + f"; rua=mailto:dmarc@{domain}"}))

    # ---------------------------------------------------------------- blocklists
    listed, unclear = [], []
    for name, zone in (("Spamhaus DBL", "dbl.spamhaus.org"), ("SURBL", "multi.surbl.org")):
        try:
            answers = _lookup(f"{domain}.{zone}", "A")
        except _NoDomain:
            continue  # not listed
        except _DnsTrouble:
            unclear.append(name)
            continue
        if not answers:
            continue
        if any(a.startswith("127.255.255.") for a in answers) or (zone.startswith("multi") and "127.0.0.1" in answers):
            unclear.append(name)  # the lookup was refused (public resolver), not a listing
        else:
            listed.append(name)
    if listed:
        checks.append(_check("blocklist", "Blocklists", "fail", "Listed on " + ", ".join(listed),
                             detail="Stop sending from this domain and request delisting on the list's website "
                                    "(spamhaus.org / surbl.org) once the cause is fixed."))
    elif len(unclear) == 2:
        checks.append(_check("blocklist", "Blocklists", "info", "Couldn't be checked right now", detail=", ".join(unclear)))
    else:
        checks.append(_check("blocklist", "Blocklists", "pass", "Not on Spamhaus DBL or SURBL"))

    # ---------------------------------------------------------------- age
    registered = _registered_on(domain)
    if registered:
        days = (datetime.now(timezone.utc) - registered).days
        when = registered.strftime("%d %b %Y")
        if days < 30:
            checks.append(_check("age", "Domain age", "fail", f"Only {days} days old (registered {when})",
                                 detail="Brand-new domains get filtered hard. Warm up for at least 4 weeks: start "
                                        "with 5-10 emails a day and grow slowly."))
        elif days < 90:
            checks.append(_check("age", "Domain age", "warn", f"{days} days old (registered {when})",
                                 detail="Still young: keep volume low (20-30 a day per inbox) and grow slowly."))
        else:
            years = days / 365
            checks.append(_check("age", "Domain age", "pass",
                                 (f"{years:.1f} years old" if years >= 1 else f"{days} days old") + f" (since {when})"))
    else:
        checks.append(_check("age", "Domain age", "info", "Registration date not available"))

    scored = [c for c in checks if c["id"] in WEIGHTS and c["status"] != "info"]
    total = sum(WEIGHTS[c["id"]] for c in scored) or 1
    points = sum(WEIGHTS[c["id"]] * {"pass": 1.0, "warn": 0.5}.get(c["status"], 0.0) for c in scored)
    score = round(100 * points / total)
    grade = "Great" if score >= 90 else "Good" if score >= 70 else "Needs work" if score >= 45 else "At risk"
    report = {
        "domain": domain, "managed": False, "provider": PROVIDER_NAMES.get(provider or "") if provider else None,
        "score": score, "grade": grade, "checks": checks, "mailboxes": mailboxes,
        "fixes": sum(1 for c in checks if c["status"] in ("fail", "warn") and c.get("fix")),
        "dns_trouble": trouble, "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    with _cache_lock:
        _cache[domain] = (time.time(), report)
    return report


def sending_domains(mailbox_emails: list[str]) -> dict[str, list[str]]:
    domains: dict[str, list[str]] = {}
    for email in mailbox_emails:
        if "@" in (email or ""):
            domains.setdefault(email.rsplit("@", 1)[1].lower(), []).append(email)
    return domains
