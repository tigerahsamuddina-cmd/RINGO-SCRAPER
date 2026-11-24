# Provider notes and operating limits

The exact free allowances and terms can change. Re-check each provider's current plan before increasing volume or deploying to multiple users.

| Provider | Current implementation | Key | Notes |
|---|---|---|---|
| Geoapify | Geocode target locality, then Places API search within a bounded radius | Optional | Official docs currently list up to 3,000 requests/day on the free plan. A search run may use two API calls (geocode + places). |
| Foursquare Places | Current `/places/search` endpoint, version `2025-06-17` | Optional | Current API requires Bearer service key and version header. Current pricing announcement lists 500 free Pro calls; subsequent use is usage-priced. Legacy v3 endpoints were deprecated in May 2026. |
| OpenStreetMap / Nominatim / Overpass | Geocode locality and search tagged objects around the point | No key | Nominatim policy: max one request/second across the application, identifying User-Agent, caching, attribution, and no heavy/bulk geocoding. Overpass public endpoints are shared infrastructure and can be overloaded. |
| Hunter.io | Person-specific Email Finder and domain search | `HUNTER_API_KEY` | Available as an individually selected provider for a decision-maker. |
| Prospeo | Person enrichment using full name, company website and optional LinkedIn | `PROSPEO_API_KEY` | Individually selectable; RINGO does not request mobile data. Check provider billing for current credit use. |
| Findymail | Name-and-domain email finder | `FINDYMAIL_API_KEY` | Individually selectable. Check provider billing for current credit use. |
| Dropcontact | Asynchronous business contact enrichment | `DROPCONTACT_API_KEY` | Individually selectable. RINGO stores its task ID and resumes later instead of sending duplicate enrichment tasks. |
| Snov.io | Asynchronous name-and-domain email finder | `SNOV_CLIENT_ID`, `SNOV_CLIENT_SECRET` | Individually selectable. API access depends on the Snov.io plan; pending tasks resume before a new task is submitted. |
| Apollo | Name-and-domain person enrichment | `APOLLO_API_KEY` | Individually selectable. Phone and personal-email reveal are disabled; review Apollo's current credit charges before use. |

Official references:

- Geoapify Places: https://apidocs.geoapify.com/docs/places/
- Foursquare Place Search: https://docs.foursquare.com/fsq-developers-places/reference/place-search
- Foursquare changes/pricing: https://docs.foursquare.com/developer/reference/upcoming-changes
- Foursquare response fields: https://docs.foursquare.com/fsq-developers-places/reference/response-fields
- Nominatim policy: https://operations.osmfoundation.org/policies/nominatim/
- Overpass API: https://wiki.openstreetmap.org/wiki/Overpass_API

Never assume an API's name means a field is guaranteed. Phone, email, website, categories and addresses may all be absent. Store source attribution and do not convert missing values into guesses.


## RINGO manual email-provider selection

For each decision-maker, the person-level **Find work email** action requires the user to choose one configured provider from the selector. RINGO calls only that provider for the lookup; a no-match response, exhausted credits, paused subscription, or rate limit does not trigger another provider automatically. To try another source, the user selects it and starts a separate lookup. This keeps provider choice and potential credit use under the user's control.

An asynchronous Dropcontact or Snov.io task is saved and resumed when the user selects that same provider again, rather than sending a duplicate task. The preferred order in `EMAIL_FINDER_PROVIDER_ORDER` does not hide configured providers from the manual selector.

Every candidate is checked against the requested person's name (when the provider returns it), business-email syntax, and the company's requested domain. Personal email addresses, foreign domains, and explicit person-name mismatches are rejected. RINGO does not request mobile numbers or personal-email reveal. Results are cached separately per selected provider for `EMAIL_FINDER_CACHE_TTL_DAYS`; empty/quota results use a shorter retry window controlled by `EMAIL_FINDER_NEGATIVE_CACHE_HOURS`.

Required secrets are added in the backend deployment environment only. They are never returned by the provider catalog or sent to the browser. An integration is shown as configured only after its required credentials exist.
