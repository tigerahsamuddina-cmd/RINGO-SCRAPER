# RINGO SCRAPER 1.0 — Foundation Build

A standalone local-first lead discovery application for RINGO Agency. It has its own codebase, database, API and frontend. It talks to RINGO CRM only when you press **Send to CRM** or **Sync from CRM**, and only through a small set of add-only `ringo_*` functions in the CRM (see [docs/CRM_SYNC.md](docs/CRM_SYNC.md)). It never changes the CRM's own tables, rules or screens.

> **Current status: v0.1.0 foundation / early MVP.** Campaign management, a live dashboard, provider adapters, background discovery jobs, basic lead scoring, CSV export, and phone/domain deduplication are implemented. Website crawling, email verification, decision-maker discovery, authentication, robust queue workers, and cloud deployment are not implemented yet. Do not treat this as a production SaaS or expose the local API publicly.

## What is included

- **Local dashboard:** Next.js 16 + React 19 interface for campaigns, live run status, prospect table, filters, and CSV export.
- **API:** FastAPI with OpenAPI docs at `http://127.0.0.1:8000/docs`.
- **Independent database:** SQLite at `apps/api/data/ringo_scraper.db` by default.
- **Campaigns:** Create and list industry/location campaigns.
- **Discovery jobs:** Start a provider run, see job states and per-provider result/error logs.
- **Provider adapter architecture:** Geoapify Places, Foursquare Places, and OpenStreetMap / Overpass.
- **Lead data:** Company, website/domain, location, public phone/email, source attribution, score, status, and validation notes.
- **Deduplication:** Normalize website domains and phone numbers; merge results across sources inside a campaign.
- **Scoring:** Explainable score with missing-data notes; it does not invent emails or decision makers.
- **CSV export:** Export a campaign's stored leads.

## Requirements

- Python **3.11 or newer**
- Node.js **20.9 or newer**
- npm
- Windows PowerShell, macOS Terminal, or Linux shell

Next.js 16 requires Node.js 20.9 or newer. See the [official Next.js installation requirements](https://nextjs.org/docs/app/getting-started/installation).

## Windows setup

1. Extract the ZIP to a normal folder, for example `C:\RINGO-SCRAPER-1.0`.
2. Open PowerShell in that folder.
3. Run:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\scripts\setup.ps1
   ```

4. Start the application:

   ```powershell
   .\scripts\start.ps1
   ```

5. Open `http://localhost:3000` in your browser. API documentation is at `http://127.0.0.1:8000/docs`.

The start script opens the API in a separate PowerShell window and runs the web dashboard in the current window. Leave both running while using the app. Press Ctrl+C in the dashboard terminal to stop the frontend; close the API window to stop the backend.

## Ubuntu / Linux setup

From the extracted project directory:

```bash
chmod +x scripts/*.sh
./scripts/setup.sh
./scripts/start.sh
```

Open `http://localhost:3000`.

## API provider configuration

The first setup copies `apps/api/.env.example` to `apps/api/.env`. Edit that local file before the first run: replace the OSM User-Agent contact placeholder with a monitored contact email, then add any optional provider keys. Restart the API after changing it. Never paste API keys into ChatGPT, source code, screenshots, or Git commits.

```dotenv
GEOAPIFY_API_KEY=
FOURSQUARE_API_KEY=
```

- **Geoapify:** The Places API documentation currently lists a free plan of up to 3,000 requests/day. This app calls Geoapify's Geocoding API once and Places API once per campaign run when enabled, so budget for both calls. Verify current plan details before production use. [Geoapify Places API docs](https://apidocs.geoapify.com/docs/places/)
- **Foursquare:** The code uses the current `places-api.foursquare.com/places/search` API and `2025-06-17` API version. Foursquare says the legacy v3 endpoints were scheduled for deprecation on May 15, 2026; its current pricing announcement lists 500 free Pro calls, then usage-based pricing beginning June 1, 2026. Check the live pricing and set a budget before enabling it. [Place Search docs](https://docs.foursquare.com/fsq-developers-places/reference/place-search) · [Upcoming API/pricing changes](https://docs.foursquare.com/developer/reference/upcoming-changes)
- **OpenStreetMap:** Available without an API key. Nominatim's public service has a strict maximum of one request per second per application, requires an identifying User-Agent, discourages bulk geocoding, and requires attribution. This build caches geocoding for the lifetime of the local API process and only geocodes when a user starts a run. Overpass public instances can be overloaded; discovery should remain moderate and user-triggered. [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/) · [Overpass API notes](https://wiki.openstreetmap.org/wiki/Overpass_API)

OpenStreetMap data attribution: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). OSM data is available under the Open Database License (ODbL); review the license obligations for any future redistribution or hosted service.

## Environment and data safety

- All local API traffic is bound to `127.0.0.1`; keep it that way during local development.
- The default SQLite database is stored inside `apps/api/data/`, which is excluded from Git.
- `.env` and `.env.local` files are excluded from Git.
- The Foursquare/Geoapify keys are read by the backend only. They are never sent to the browser.
- This first build has **no user authentication** and is intended for one local operator only. Do not bind it to `0.0.0.0`, expose it through a tunnel, or deploy it publicly.
- Public website crawling, contact extraction, LinkedIn data, enrichment and email verification are not part of this milestone. Future collection must use publicly accessible information, respect provider terms, robots/access controls, applicable privacy laws, and rate limits. No login-wall bypass or anti-bot evasion is planned.
- RINGO CRM is a destination only through the manual CRM sync (docs/CRM_SYNC.md); it is never scraped or used as a data source.

## Free AI lead analysis (optional)

Add a free `GROQ_API_KEY` (https://console.groq.com/keys) and/or `GEMINI_API_KEY` (https://aistudio.google.com/apikey) to `apps/api/.env` or your Railway variables. RINGO will then check industry fit and write a summary, a fit reason and a cold-email opening line for each lead. It also adds an **AI Analyze** button and AI columns to the CSV export. With no keys set, nothing changes. See [docs/AI.md](docs/AI.md).

## Tests

From the project root:

```bash
python -m pytest -q
```

The tests cover campaign API basics, score rules, domain normalization, and duplicate phone formats. They use a throwaway test database. Live provider requests are not part of the automated test suite; real campaign results depend on provider coverage, credentials, network access, and local usage limits.

## Project layout

```text
RINGO-SCRAPER-1.0/
├── apps/
│   ├── api/                 # FastAPI backend
│   │   ├── app/api/          # HTTP routes
│   │   ├── app/core/         # Configuration
│   │   ├── app/db/           # SQLAlchemy engine/session
│   │   ├── app/models/       # Campaign, lead, job entities
│   │   └── app/services/     # Discovery, scoring, providers, normalization
│   └── web/                 # Next.js frontend
├── docs/                    # Architecture and roadmap
└── scripts/                 # Windows and Linux setup/start scripts
```

## Next milestones

See [docs/ROADMAP.md](docs/ROADMAP.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). The next implementation priorities are: durable background queue, schema migrations, enrichment with safe public-site fetching, email validation, decision-maker sourcing via permitted APIs, stronger qualification rules, user authentication, and a dedicated Supabase project after the local product model is validated.
