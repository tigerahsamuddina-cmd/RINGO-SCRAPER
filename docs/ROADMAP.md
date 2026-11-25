# RINGO SCRAPER — Roadmap

## v0.1.0 — Local foundation (current)

- [x] Independent FastAPI + Next.js project
- [x] Independent local SQLite database
- [x] Campaign create/list
- [x] Dashboard stats and campaign list
- [x] Provider adapter contract
- [x] Geoapify Places adapter (optional key)
- [x] Foursquare current Places adapter (optional key)
- [x] OpenStreetMap / Overpass adapter
- [x] Provider fallback and per-provider logs
- [x] Campaign-level deduplication
- [x] Phone normalization and deduplication
- [x] Initial explainable lead score
- [x] CSV export
- [x] Automated unit/API tests

## v0.2.0 — Discovery quality and operations

- [ ] Search-area controls (radius, neighbourhood, city boundary)
- [ ] Multi-page provider pagination with per-provider budgets
- [ ] Persistent geocode cache and provider usage ledger
- [ ] Provider health dashboard and request/call budget alerts
- [ ] Better category mapping and industry relevance checks
- [ ] Manual CSV import with column mapping
- [ ] XLSX export
- [ ] Retry only failed providers/sites and resume interrupted jobs
- [ ] Alembic schema migrations

## v0.3.0 — Public website enrichment

- [ ] Safe website fetcher with DNS/private-network protections and redirect validation
- [ ] robots.txt awareness and per-domain crawl pacing
- [ ] Homepage/contact/about page discovery with strict page caps
- [ ] Public business email extraction and source URL evidence
- [ ] Phone normalization with country-aware parsing
- [ ] Email syntax / MX validation, clearly distinguished from mailbox verification
- [ ] Enrichment provenance and last-checked timestamps

## v0.4.0 — Decision-maker intelligence

- [ ] Company-to-person relationship model
- [ ] Decision-maker role taxonomy (owner, founder, CEO, president, operations, sales)
- [ ] Public professional profile URL enrichment through permitted data sources
- [ ] Confidence and evidence for every person/role association
- [ ] Manual review queue for ambiguous matches
- [ ] No automated login-wall access or anti-bot bypass

## v0.5.0 — Qualification and reporting

- [ ] Configurable ICP scoring profiles per campaign
- [ ] Explainable score breakdowns and rejection reasons
- [ ] Lead quality sampling and false-positive review
- [ ] DNC / suppression list support
- [ ] Export templates and campaign reports
- [ ] Audit history and change tracking

## v1.0.0 — Secure multi-user deployment

- [ ] New dedicated private GitHub repository
- [ ] New dedicated database for the scraper itself (the CRM project is only reached via the manual `ringo_*` sync functions)
- [x] Manual two-way sync with RINGO CRM (Send to CRM / Sync from CRM)
- [ ] Authentication and role-based access control
- [ ] Postgres schema + tested migrations + row-level security
- [ ] Durable job queue and worker service
- [ ] Rate limiting, request budgets, provider circuit breakers
- [ ] Sentry monitoring and structured logs
- [ ] Backups, retention and deletion controls
- [ ] Deployment configuration and security review
- [ ] End-to-end tests and live provider integration tests
