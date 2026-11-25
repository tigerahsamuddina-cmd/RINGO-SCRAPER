# RINGO SCRAPER — Architecture

## Isolation boundary

RINGO SCRAPER is a separate application. It does not share RINGO CRM's repository, database credentials, authentication or deployment. The only link is the manual CRM sync: the scraper calls four add-only `ringo_*` functions in the CRM's Supabase project with the public anon key plus a shared secret (docs/CRM_SYNC.md). The local build uses its own SQLite database and its own environment variables. A new GitHub repository and Supabase project are planned, but are not created or connected by this build.

## Components

### Web (`apps/web`)

- Next.js App Router + React.
- Calls the local FastAPI API using `NEXT_PUBLIC_API_URL`.
- Presents campaign creation, campaign selection, job activity, lead table, status filtering, search, and CSV export.
- Contains no provider API secrets.

### API (`apps/api`)

- FastAPI exposes REST routes and OpenAPI docs.
- SQLAlchemy separates persistence from API handlers.
- Pydantic models validate request/response contracts.
- Provider adapters implement a shared discovery contract.
- Discovery orchestration isolates provider failures, merges results, deduplicates within campaigns, and persists the run summary.
- The initial job runner uses FastAPI `BackgroundTasks`; this is a local MVP mechanism, not a durable queue.

### Data model

- `Campaign`: target name, industry, location and description.
- `Lead`: company identity, website/domain, location, public contact data, source attribution, score, status and review notes.
- `DiscoveryJob`: run state, requested limit, provider logs and discovered/inserted/updated counts.

The default database is SQLite. `DATABASE_URL` can later point to PostgreSQL, but Postgres should not be turned on until the schema migrations and query compatibility are formalized.

## Discovery flow

1. A user creates a campaign with an industry and locality.
2. A user starts a run with a bounded result limit.
3. The API inserts a queued job and schedules its local background function.
4. Provider adapters are attempted in this order: Geoapify (only if configured), Foursquare (only if configured), then OpenStreetMap / Overpass.
5. Each provider's exception is logged without stopping other providers.
6. Results are normalized and merged on normalized website domain, or normalized company name plus locality when no domain exists.
7. Phone variants are deduplicated before storage; source names and source URLs are accumulated.
8. The scoring service calculates an explainable score and review status.
9. The job stores provider logs and totals. The dashboard polls the API for status updates.

## Reliability decisions

- Network calls use explicit timeouts.
- Overpass retries transient throttling/server errors with bounded exponential backoff.
- Nominatim requests use a descriptive User-Agent, an in-process minimum interval, and an in-process location cache.
- Provider failures do not erase already collected results.
- Jobs interrupted by a local API restart are marked failed and can be rerun.
- Unique constraints prevent same-campaign duplicates for the selected dedupe key.

## Known limitations

- In-process job execution is not crash-resilient and cannot coordinate multiple API processes. Replace it with a durable queue before cloud or multi-user use.
- No authentication or roles exist yet. The app is local-only and bound to loopback.
- There is no Alembic migration workflow yet; the API currently creates initial tables at startup.
- Geoapify category coverage for trade businesses varies. The adapter filters service records using available category/name evidence; a non-match is not proof that the business does not operate in that trade.
- Provider data can be missing, stale, or inaccurate. The lead score is a prioritization aid, not independent verification.
- Website/email enrichment and decision-maker discovery are not implemented in this milestone.
