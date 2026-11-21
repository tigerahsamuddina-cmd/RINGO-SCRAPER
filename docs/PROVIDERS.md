# Provider notes and operating limits

The exact free allowances and terms can change. Re-check each provider's current plan before increasing volume or deploying to multiple users.

| Provider | Current implementation | Key | Notes |
|---|---|---|---|
| Geoapify | Geocode target locality, then Places API search within a bounded radius | Optional | Official docs currently list up to 3,000 requests/day on the free plan. A search run may use two API calls (geocode + places). |
| Foursquare Places | Current `/places/search` endpoint, version `2025-06-17` | Optional | Current API requires Bearer service key and version header. Current pricing announcement lists 500 free Pro calls; subsequent use is usage-priced. Legacy v3 endpoints were deprecated in May 2026. |
| OpenStreetMap / Nominatim / Overpass | Geocode locality and search tagged objects around the point | No key | Nominatim policy: max one request/second across the application, identifying User-Agent, caching, attribution, and no heavy/bulk geocoding. Overpass public endpoints are shared infrastructure and can be overloaded. |

Official references:

- Geoapify Places: https://apidocs.geoapify.com/docs/places/
- Foursquare Place Search: https://docs.foursquare.com/fsq-developers-places/reference/place-search
- Foursquare changes/pricing: https://docs.foursquare.com/developer/reference/upcoming-changes
- Foursquare response fields: https://docs.foursquare.com/fsq-developers-places/reference/response-fields
- Nominatim policy: https://operations.osmfoundation.org/policies/nominatim/
- Overpass API: https://wiki.openstreetmap.org/wiki/Overpass_API

Never assume an API's name means a field is guaranteed. Phone, email, website, categories and addresses may all be absent. Store source attribution and do not convert missing values into guesses.
