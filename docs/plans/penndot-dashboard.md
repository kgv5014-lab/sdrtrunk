# PennDOT and web dashboard handoff

Based on 7d62839c. Read docs/RULES.md before continuing. Implementation lives under transcriber.
See the Dashboard section in transcriber/README.md for activation, credentials and rollback.
No personal configuration, credentials, camera frames or feed payloads belong in Git.

## Data flow

* config.py defaults traffic.rcrs to false. traffic.py uses the existing Traffic511 polling thread.
  [PennDOT API documentation](https://www.pa.gov/agencies/penndot/programs-and-doing-business/online-services/developer-resources-documentation-api)
  describes liveEvents, plannedEvents and winterConditions. Authentication is per request to a fixed
  HTTPS origin with redirects disabled. HTTP 401/403 stops authenticated attempts until restart.
  rcrs_account.py reads a user-scoped Windows DPAPI blob if both environment values are not provided.
  The Windows helper assumes the interactive user and service account on the PC are the same.
* The local area filter uses the first inside point among incident, from and to coordinates. A segment
  crossing the box with all three points outside can be missed. Coordinates are not routing distances.
  Reopened records are excluded. Supplemental feed failures retain cached results and report errors.
  Live failure attempts 511PA fallback. No independent public traffic poll runs when RCRS works.
* server.py serves /dashboard, /cameras, /api/traffic and /api/traffic/cameras. Dashboard omits cameras.
  The directory endpoint omits events. Image requests use existing known-image checks and no-store responses.
  share.py marks internal guest requests using ASGI scope, independent of client query parameters.
  Guest traffic excludes RCRS events, errors and supplemental feeds. The main server is still private-network only.
* web/app.html and app-frame.js route tabs. Dashboard preferences and camera favorites are per browser.
  map.html skips unchanged marker rebuilds and adds optional winter and planned layers. Cameras show
  twelve tiles per page. IntersectionObserver and pageSeen gate image refresh. No direct camera streaming.
  Audio playback in Listen is independent of the new views.

## Verification and follow-up

A read-only parser smoke test used a broad Pennsylvania bounding box. All three feeds returned HTTP 200.
227 of 229 live records, 3 of 3 planned and 259 of 260 winter records passed the point and reopening filters.
These are transient counts, not expected counts in the local service area. Automated tests use synthetic data.
After deployment, check the actual dashboard with the local area, pan the map, check a nearby camera,
switch views, hide the tab and inspect browser network activity. Check phone layout, Windows user identity
after watchdog startup, and fallback after disabling RCRS. No physical phone or production UI acceptance yet.
