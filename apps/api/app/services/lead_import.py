"""Import leads from CSV / Excel files, pasted spreadsheet rows or a Google Sheets link.

Flow: ``parse_source`` turns the input into headers + rows and guesses which column is
which (``suggest_mapping``). The user can fix the mapping in the UI, then
``commit_import`` groups rows by company, creates or merges leads in a campaign and
stores every person (name, title, email, phone, LinkedIn) as a decision maker so
outreach can target people by title.
"""
from __future__ import annotations

import base64
import csv
import io
import re
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Campaign, Lead
from app.services.normalization import make_dedupe_key, normalize_company, normalize_domain
from app.services.scoring import score_lead

MAX_ROWS = 5000
MAX_BYTES = 6 * 1024 * 1024

FIELDS: dict[str, str] = {
    "company_name": "Company name",
    "website": "Website / domain",
    "full_name": "Contact full name",
    "first_name": "First name",
    "last_name": "Last name",
    "title": "Job title",
    "email": "Email",
    "email_status": "Email status",
    "phone": "Phone",
    "linkedin_url": "Person LinkedIn",
    "company_linkedin": "Company LinkedIn",
    "industry": "Industry",
    "city": "City",
    "region": "State / region",
    "country": "Country",
    "address": "Address",
    "employees": "Employees",
    "revenue": "Revenue",
    "notes": "Notes",
}

# Normalised header -> field. Order matters: the first column that matches a field wins.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "company_name": ("company", "companyname", "organization", "organisation", "organizationname", "accountname",
                     "account", "businessname", "business", "employer", "companynameforemails", "firm"),
    "website": ("website", "companywebsite", "domain", "companydomain", "url", "websiteurl", "web", "site",
                "homepage", "companyurl"),
    "full_name": ("name", "fullname", "contactname", "contact", "person", "personname", "prospectname", "leadname"),
    "first_name": ("firstname", "first", "givenname", "fname"),
    "last_name": ("lastname", "last", "surname", "familyname", "lname"),
    "title": ("title", "jobtitle", "position", "role", "designation", "jobrole", "contacttitle", "persontitle",
              "headline"),
    "email": ("email", "emailaddress", "workemail", "businessemail", "contactemail", "personalemail", "mail",
              "emails", "primaryemail", "email1"),
    "email_status": ("emailstatus", "emailverification", "verificationstatus", "emailconfidence", "emailvalidation"),
    "phone": ("phone", "phonenumber", "mobile", "mobilephone", "directphone", "workdirectphone", "firstphone",
              "corporatephone", "companyphone", "telephone", "tel", "cell", "phone1"),
    "linkedin_url": ("linkedin", "linkedinurl", "personlinkedinurl", "linkedinprofile", "profileurl",
                     "contactlinkedinurl", "linkedinprofileurl"),
    "company_linkedin": ("companylinkedinurl", "companylinkedin", "organizationlinkedinurl"),
    "industry": ("industry", "sector", "vertical", "category", "companyindustry"),
    "city": ("city", "companycity", "town", "locality", "personcity"),
    "region": ("state", "region", "province", "companystate", "county", "stateregion"),
    "country": ("country", "companycountry", "personcountry"),
    "address": ("address", "companyaddress", "streetaddress", "street", "fulladdress"),
    "employees": ("employees", "employeecount", "numberofemployees", "companysize", "headcount", "size",
                  "noofemployees", "employeesrange", "staff"),
    "revenue": ("revenue", "annualrevenue", "companyrevenue"),
    "notes": ("notes", "note", "comments", "comment", "description", "keywords"),
}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Mailbox providers and ISPs: an address @ one of these says nothing about the company's own domain, so it must never
# become the company's website or dedupe key (otherwise unrelated businesses that share comcast.net would merge).
FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com", "yahoo.co.uk", "yahoo.ca",
    "hotmail.com", "hotmail.co.uk", "outlook.com", "live.com", "msn.com", "passport.com", "aol.com", "aim.com",
    "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.us", "gmx.net",
    "yandex.com", "mail.com", "zoho.com", "zohomail.com", "fastmail.com", "hushmail.com", "tutanota.com",
    "inbox.com", "usa.com", "email.com", "comcast.net", "xfinity.com", "sbcglobal.net", "att.net", "ameritech.net",
    "pacbell.net", "flash.net", "swbell.net", "prodigy.net", "snet.net", "wans.net", "nvbell.net", "bellsouth.net",
    "verizon.net", "frontier.com", "frontiernet.net", "citlink.net", "windstream.net", "cox.net", "charter.net",
    "spectrum.net", "twc.com", "roadrunner.com", "rr.com", "earthlink.net", "mindspring.com", "juno.com",
    "netzero.net", "netzero.com", "optonline.net", "optimum.net", "embarqmail.com", "centurylink.net",
    "centurytel.net", "q.com", "qwest.net", "qwestoffice.net", "tds.net", "cableone.net", "sparklight.net",
    "mchsi.com", "mediacombb.net", "rcn.com", "suddenlink.net", "wowway.com", "wavecable.com", "knology.net",
    "hughes.net", "hughesnet.com", "starband.net", "excite.com", "lycos.com", "bigpond.com", "shaw.ca",
    "rogers.com", "sympatico.ca", "telus.net", "btinternet.com", "naver.com", "qq.com", "163.com",
})
FREE_MAIL_SUFFIXES = (".rr.com", ".att.net", ".verizon.net", ".comcast.net", ".charter.net", ".cox.net")
FREE_MAIL_BRANDS = ("gmail", "googlemail", "yahoo", "ymail", "hotmail", "outlook", "live", "msn", "aol", "icloud",
                    "gmx", "yandex", "zoho", "proton", "mail")
# a domain used by this many differently named companies in one import is shared (mailbox provider, franchise
# head office, website builder) and is not used to merge rows into one company
SHARED_DOMAIN_COMPANIES = 2


def is_free_mail(domain: str | None) -> bool:
    value = (domain or "").strip().lower()
    if not value:
        return False
    if value in FREE_MAIL or value.endswith(FREE_MAIL_SUFFIXES):
        return True
    brand = value.split(".", 1)[0]
    return brand in FREE_MAIL_BRANDS and value.count(".") <= 2  # outlook.es, yahoo.com.mx, hotmail.fr…


class ImportError_(ValueError):
    """Raised for user-fixable import problems."""


def _norm_header(value: str) -> str:
    value = re.sub(r"\(.*?\)", "", str(value or "").lower())
    return re.sub(r"[^a-z0-9]+", "", value)


def suggest_mapping(headers: list[str]) -> dict[str, str]:
    """Guess field -> header. Exact synonym matches first, then 'contains' matches."""
    normalised = [(_norm_header(h), h) for h in headers]
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field, words in SYNONYMS.items():
        for norm, original in normalised:
            if original not in used and norm in words:
                mapping[field] = original
                used.add(original)
                break
    # Looser pass: header contains a keyword (e.g. "Contact Email (work)").
    loose = {"email": "email", "linkedin_url": "linkedin", "phone": "phone", "website": "website",
             "title": "title", "company_name": "company"}
    for field, word in loose.items():
        if field in mapping:
            continue
        for norm, original in normalised:
            if original in used or word not in norm:
                continue
            if field == "linkedin_url" and "company" in norm:
                continue
            if field == "company_name" and ("linkedin" in norm or "phone" in norm or "url" in norm):
                continue
            if field == "email" and "status" in norm:
                continue
            mapping[field] = original
            used.add(original)
            break
    # A lone "Name" column next to company/email columns is a person, not a company.
    if "company_name" not in mapping and "full_name" in mapping and "first_name" not in mapping:
        if not any(f in mapping for f in ("email", "title")):
            mapping["company_name"] = mapping.pop("full_name")
    return mapping


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            if encoding == "utf-16" and "\x00" in text:
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _rows_from_text(text: str) -> list[list[str]]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        raise ImportError_("The file or pasted text is empty.")
    sample = text[:5000]
    if "\t" in sample.split("\n", 1)[0]:
        delimiter = "\t"
    else:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _rows_from_xlsx(raw: bytes) -> list[list[str]]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise ImportError_("Excel support is not installed on the server.") from exc
    try:
        workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:
        raise ImportError_("Could not read this Excel file. Save it as .xlsx or CSV and try again.") from exc
    sheet = workbook.worksheets[0]
    rows: list[list[str]] = []
    for row in sheet.iter_rows(values_only=True):
        cells = ["" if value is None else str(value).strip() for value in row]
        if any(cells):
            rows.append(cells)
        if len(rows) > MAX_ROWS + 1:
            break
    workbook.close()
    return rows


def google_sheet_csv_url(link: str) -> str:
    match = re.search(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,})", link or "")
    if not match:
        raise ImportError_("That doesn't look like a Google Sheets link.")
    gid = re.search(r"[#&?]gid=(\d+)", link)
    url = f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=csv"
    return url + (f"&gid={gid.group(1)}" if gid else "")


def _fetch_google_sheet(link: str) -> str:
    url = google_sheet_csv_url(link)
    try:
        response = httpx.get(url, follow_redirects=True, timeout=25.0)
    except httpx.HTTPError as exc:
        raise ImportError_("Could not reach Google Sheets. Try again in a minute.") from exc
    content_type = response.headers.get("content-type", "")
    if response.status_code != 200 or "text/html" in content_type:
        raise ImportError_(
            "Google didn't share that sheet. In Google Sheets click Share → General access → "
            "'Anyone with the link' (Viewer), then try again."
        )
    if len(response.content) > MAX_BYTES:
        raise ImportError_("That sheet is too large (max about 6 MB / 5,000 rows).")
    return _decode(response.content)


def parse_source(*, kind: str, text: str | None = None, content_base64: str | None = None,
                 filename: str | None = None, url: str | None = None) -> dict:
    """Return {headers, rows, mapping, total_rows, truncated, source_label}."""
    kind = (kind or "").lower()
    label = filename or ("Pasted rows" if kind == "paste" else "Google Sheet" if kind == "gsheet" else "Import")
    if kind == "gsheet":
        rows = _rows_from_text(_fetch_google_sheet(url or ""))
    elif kind == "paste":
        rows = _rows_from_text(text or "")
    elif kind == "file":
        if not content_base64:
            raise ImportError_("No file was uploaded.")
        try:
            raw = base64.b64decode(content_base64.split(",", 1)[-1], validate=False)
        except Exception as exc:
            raise ImportError_("The uploaded file could not be read.") from exc
        if len(raw) > MAX_BYTES:
            raise ImportError_("That file is too large (max about 6 MB / 5,000 rows).")
        name = (filename or "").lower()
        if name.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
            rows = _rows_from_xlsx(raw)
        elif name.endswith(".xls"):
            raise ImportError_("Old .xls files aren't supported. In Excel use Save As → .xlsx or CSV.")
        else:
            rows = _rows_from_text(_decode(raw))
    else:
        raise ImportError_("Choose a file, paste rows or give a Google Sheets link.")

    rows = [[str(cell or "").strip() for cell in row] for row in rows if any(str(c or "").strip() for c in row)]
    if len(rows) < 2:
        raise ImportError_("Need a header row plus at least one lead row.")
    headers = [h or f"Column {i + 1}" for i, h in enumerate(rows[0])]
    # Make duplicate header names unique so the mapping stays unambiguous.
    seen: dict[str, int] = {}
    for i, header in enumerate(headers):
        if header in seen:
            seen[header] += 1
            headers[i] = f"{header} ({seen[header]})"
        else:
            seen[header] = 1
    body = rows[1:]
    width = len(headers)
    body = [(row + [""] * width)[:width] for row in body]
    truncated = len(body) > MAX_ROWS
    return {
        "headers": headers,
        "rows": body[:MAX_ROWS],
        "mapping": suggest_mapping(headers),
        "total_rows": len(body),
        "truncated": truncated,
        "source_label": label,
        "fields": FIELDS,
    }


# ---------------------------------------------------------------------------- commit

def _cell(row: list[str], index: dict[str, int], field: str) -> str:
    position = index.get(field)
    if position is None or position >= len(row):
        return ""
    return str(row[position] or "").strip()


def _emails_in(value: str) -> list[str]:
    return [e.lower().strip(".") for e in EMAIL_RE.findall(value or "")]


def _employees(value: str) -> tuple[int | None, str | None]:
    if not value:
        return None, None
    numbers = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", value)]
    if len(numbers) >= 2:
        return None, f"{numbers[0]}-{numbers[1]}"
    if numbers:
        return numbers[0], None
    return None, value[:80]


def _company_from_domain(domain: str) -> str:
    root = domain.split(".")[0]
    return re.sub(r"[-_]+", " ", root).title()


def _status_from_text(value: str) -> str | None:
    value = (value or "").lower()
    if not value:
        return None
    if any(w in value for w in ("invalid", "bounce", "undeliver", "bad")):
        return "invalid"
    if any(w in value for w in ("catch", "accept_all", "accept all", "risky", "unknown", "guess", "unverified")):
        return "risky"
    if any(w in value for w in ("verified", "valid", "deliverable", "safe", "ok")):
        return "valid"
    return None


def _person_key(person: dict) -> str:
    if person.get("email"):
        return "e:" + person["email"].lower()
    if person.get("linkedin_url"):
        return "l:" + person["linkedin_url"].lower().rstrip("/")
    return "n:" + re.sub(r"[^a-z]", "", (person.get("name") or "").lower())


def _rows_to_companies(rows: list[list[str]], index: dict[str, int], label: str) -> tuple[dict[str, dict], int]:
    companies: dict[str, dict] = {}
    skipped = 0
    names_by_domain: dict[str, set[str]] = {}
    for row in rows:
        company_name = normalize_company(_cell(row, index, "company_name"))
        if not company_name:
            continue
        found = _emails_in(_cell(row, index, "email"))
        site = _cell(row, index, "website")
        for value in (found[0].split("@", 1)[1] if found else None,
                      normalize_domain(site) if site and "." in site else None):
            if value:
                names_by_domain.setdefault(value, set()).add(company_name)
    shared = {d for d, names in names_by_domain.items() if len(names) >= SHARED_DOMAIN_COMPANIES}
    for row in rows:
        emails = _emails_in(_cell(row, index, "email"))
        email = emails[0] if emails else ""
        website = _cell(row, index, "website")
        domain = normalize_domain(website) if website and "." in website else None
        if domain and is_free_mail(domain):
            domain, website = None, ""
        if domain and domain in shared:
            domain = None  # keep the website, but don't merge differently named companies on it
        if not domain and not website and email:
            email_domain = email.split("@", 1)[1]
            if not is_free_mail(email_domain) and email_domain not in shared:
                domain = email_domain
        company = _cell(row, index, "company_name")
        if not company and domain:
            company = _company_from_domain(domain)
        if not company:
            skipped += 1
            continue
        city = _cell(row, index, "city") or None
        region = _cell(row, index, "region") or None
        # same name in a same-named town in another state (Greenfield MA / Greenfield OH) is a different business
        key = make_dedupe_key(company, domain or None, f"{city}, {region}" if city and region else city)
        entry = companies.setdefault(key, {
            "company_name": company[:240],
            "website": (f"https://{domain}" if domain and not website.startswith("http") else website) or None,
            "domain": domain,
            "industry": None, "city": city, "region": None, "country": None, "address": None,
            "phones": [], "emails": [], "decision_makers": [], "employee_count": None, "employee_range": None,
            "annual_revenue": None, "linkedin_url": None, "notes": [], "label": label,
        })
        for field, target in (("industry", "industry"), ("region", "region"), ("country", "country"),
                              ("address", "address"), ("revenue", "annual_revenue"),
                              ("company_linkedin", "linkedin_url")):
            value = _cell(row, index, field)
            if value and not entry.get(target):
                entry[target] = value[:500]
        count, size = _employees(_cell(row, index, "employees"))
        entry["employee_count"] = entry["employee_count"] or count
        entry["employee_range"] = entry["employee_range"] or size
        note = _cell(row, index, "notes")
        if note and note not in entry["notes"]:
            entry["notes"].append(note[:400])

        phone = _cell(row, index, "phone")
        name = _cell(row, index, "full_name") or " ".join(
            part for part in (_cell(row, index, "first_name"), _cell(row, index, "last_name")) if part
        )
        title = _cell(row, index, "title")
        linkedin = _cell(row, index, "linkedin_url")
        is_person = bool(name or title or linkedin)
        if is_person:
            person = {
                "name": name[:200] or None, "title": title[:200] or None,
                "linkedin_url": linkedin or None, "email": email or None,
                "phone": phone or None, "source_name": f"Import: {label}"[:120], "confidence": 0.9,
                "email_verification_status": _status_from_text(_cell(row, index, "email_status")),
                "email_provenance": "imported" if email else None,
                "location": ", ".join(p for p in (city, _cell(row, index, "region")) if p) or None,
            }
            keys = {_person_key(p) for p in entry["decision_makers"]}
            if _person_key(person) not in keys:
                entry["decision_makers"].append(person)
        else:
            if email and email not in entry["emails"]:
                entry["emails"].append(email)
        if phone and phone not in entry["phones"]:
            entry["phones"].append(phone)
    return companies, skipped


class _ExistingIndex:
    """Look up a campaign's existing leads in memory: built once per import instead of a full scan per row."""

    def __init__(self, db: Session, campaign_id: int):
        self.db = db
        self.by_key: dict[str, int] = {}
        self.by_domain: dict[str, int] = {}
        self.by_name: dict[str, list[tuple[int, str, str]]] = {}
        rows = db.execute(
            select(Lead.id, Lead.dedupe_key, Lead.domain, Lead.company_name, Lead.city, Lead.region)
            .where(Lead.campaign_id == campaign_id).order_by(Lead.id)
        ).all()
        for lead_id, key, domain, name, city, region in rows:
            self._add(lead_id, key, domain, name, city, region)

    def _add(self, lead_id: int, key: str | None, domain: str | None, name: str | None, city: str | None,
             region: str | None = None) -> None:
        if key:
            self.by_key.setdefault(key, lead_id)
        if domain and not is_free_mail(domain):  # older imports may have stored an ISP domain; never match on it
            self.by_domain.setdefault(domain, lead_id)
        wanted = normalize_company(name or "")
        if wanted:
            self.by_name.setdefault(wanted, []).append((lead_id, (city or "").lower(), (region or "").lower()))

    def add(self, lead: Lead) -> None:
        self._add(lead.id, lead.dedupe_key, lead.domain, lead.company_name, lead.city, lead.region)

    def find(self, key: str, entry: dict) -> Lead | None:
        lead_id = self.by_key.get(key)
        if lead_id is None and entry.get("domain"):
            lead_id = self.by_domain.get(entry["domain"])
        if lead_id is None:
            wanted = normalize_company(entry["company_name"])
            city = (entry.get("city") or "").lower()
            region = (entry.get("region") or "").lower()
            for candidate_id, candidate_city, candidate_region in self.by_name.get(wanted, []) if wanted else []:
                if region and candidate_region and region != candidate_region:
                    continue
                if not city or not candidate_city or candidate_city == city:
                    lead_id = candidate_id
                    break
        return self.db.get(Lead, lead_id) if lead_id is not None else None


def _find_existing(db: Session, campaign_id: int, key: str, entry: dict) -> Lead | None:
    return _ExistingIndex(db, campaign_id).find(key, entry)


def commit_import(db: Session, *, campaign_id: int | None, new_campaign: dict | None, headers: list[str],
                  rows: list[list[str]], mapping: dict[str, str], source_label: str = "Import") -> dict:
    if not rows:
        raise ImportError_("There are no rows to import.")
    if len(rows) > MAX_ROWS:
        raise ImportError_(f"Import at most {MAX_ROWS:,} rows at a time.")
    index = {field: headers.index(header) for field, header in (mapping or {}).items()
             if field in FIELDS and header in headers}
    if not any(f in index for f in ("company_name", "website", "email")):
        raise ImportError_("Map at least one of: Company name, Website or Email.")

    if campaign_id:
        campaign = db.get(Campaign, campaign_id)
        if not campaign:
            raise ImportError_("That campaign no longer exists.")
    else:
        details = new_campaign or {}
        name = str(details.get("name") or "").strip()
        if not name:
            raise ImportError_("Pick a campaign or give the new campaign a name.")
        campaign = Campaign(
            name=name[:160],
            industry=str(details.get("industry") or "Imported leads")[:100],
            location=str(details.get("location") or "Various")[:180],
            description=f"Created from import: {source_label}"[:500],
            targeting={},
        )
        db.add(campaign)
        db.flush()

    companies, skipped = _rows_to_companies(rows, index, source_label)
    created = merged = people_added = 0
    lead_ids: list[int] = []
    source_name = f"Import: {source_label}"[:120]
    existing_index = _ExistingIndex(db, campaign.id)
    for key, entry in companies.items():
        existing = existing_index.find(key, entry)
        notes = entry.pop("notes")
        if existing:
            merged += 1
            people = list(existing.decision_makers or [])
            known = {_person_key(p) for p in people if isinstance(p, dict)}
            for person in entry["decision_makers"]:
                if _person_key(person) not in known:
                    people.append(person)
                    known.add(_person_key(person))
                    people_added += 1
            existing.decision_makers = people
            existing.emails = list(dict.fromkeys([*(existing.emails or []), *entry["emails"]]))
            existing.phones = list(dict.fromkeys([*(existing.phones or []), *entry["phones"]]))
            for field in ("website", "industry", "city", "region", "country", "address", "employee_count",
                          "employee_range", "annual_revenue", "linkedin_url"):
                if not getattr(existing, field) and entry.get(field):
                    setattr(existing, field, entry[field])
            if not existing.domain and entry.get("domain"):
                existing.domain = entry["domain"]
            if source_name not in (existing.source_names or []):
                existing.source_names = [*(existing.source_names or []), source_name]
            if notes and not existing.outreach_note:
                existing.outreach_note = " | ".join(notes)[:2000]
            lead_ids.append(existing.id)
            continue
        candidate = {**entry, "location_match": False, "industry_match": bool(entry.get("industry"))}
        score, status, validation = score_lead(candidate, campaign.industry, campaign.location)
        people_added += len(entry["decision_makers"])
        lead = Lead(
            campaign_id=campaign.id, dedupe_key=key, company_name=entry["company_name"],
            website=entry["website"], domain=entry.get("domain"), industry=(entry.get("industry") or None),
            address=entry.get("address"), city=entry.get("city"), region=entry.get("region"),
            country=entry.get("country"), phones=entry["phones"], emails=entry["emails"],
            linkedin_url=entry.get("linkedin_url"), decision_makers=entry["decision_makers"],
            employee_count=entry.get("employee_count"), employee_range=entry.get("employee_range"),
            annual_revenue=entry.get("annual_revenue"), public_data={}, industry_match=bool(entry.get("industry")),
            location_match=False, source_names=[source_name], source_urls=[], score=score, status=status,
            validation_notes=validation, outreach_note=(" | ".join(notes)[:2000] if notes else None),
        )
        db.add(lead)
        db.flush()
        existing_index.add(lead)
        created += 1
        lead_ids.append(lead.id)
    db.commit()
    return {
        "campaign_id": campaign.id,
        "campaign_name": campaign.name,
        "rows": len(rows),
        "companies": len(companies),
        "created": created,
        "merged": merged,
        "people_added": people_added,
        "skipped_rows": skipped,
        "lead_ids": lead_ids[:2000],
    }


def mapping_summary(mapping: dict[str, Any]) -> str:
    return ", ".join(f"{FIELDS.get(k, k)} ← {v}" for k, v in mapping.items())
