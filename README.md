# Spotter Fuel Route API

A Django REST API that takes a start and finish location in the USA, returns the driving route
as GeoJSON, and picks the cheapest places to refuel along it for a vehicle with a 500-mile range
at 10 miles per gallon. It also reports the money spent on fuel during the trip. A small web
page (plain HTML/JavaScript and Leaflet) calls the API and draws the route and the stops on a map.

Fuel prices come from the supplied `fuel-prices-for-be-assessment.csv`. Routing uses the public
[OSRM](https://project-osrm.org/) server, and a new trip costs **one routing request**.

## How it works

```
GET /api/v1/fuel-route/?start=Chicago, IL&finish=Denver, CO
        │
        ├─ resolve start/finish ── "City, ST" from the local Census Gazetteer (no network call),
        │                          anything else from Nominatim (US only, cached 30 days)
        ├─ one OSRM request ────── distance, duration and full route geometry
        ├─ stations along route ── in-memory catalogue, projected onto the route, 10-mile corridor
        ├─ optimiser ───────────── cheapest feasible purchases (50 gal tank, 10 MPG)
        └─ response ────────────── GeoJSON route, ordered stops, cost summary, assumptions
```

- **Station data is prepared offline.** The CSV has no coordinates, so `prepare_stations` matches
  each station's city and state to the US Census Gazetteer and writes `data/stations.csv`. No
  station is geocoded while a request is being served.
- **Caching.** Finished responses are cached per start/finish query, and OSRM routes per pair of
  resolved coordinates, in Django's file-based cache for 24 hours. A repeated trip, or the same
  trip worded differently, makes no external call.
- **No database models.** The station catalogue is about 6,300 static rows. It is loaded into
  NumPy arrays once per process (about 75 ms) and never changes between requests. SQLite is
  only Django's default setting.

### Fuel optimisation

The vehicle leaves with a full 50-gallon tank, can hold at most 50 gallons, and can buy any
amount at a station. The route is fixed, so stations are ordered by their mile along it.

At each station, in route order:

1. Find the first station ahead that is **no more expensive** than this one (the destination
   counts as the cheapest point).
2. If it is within 500 miles, buy **just enough** to reach it.
3. Otherwise **fill the tank** and continue to the next station.
4. If the next station or the destination is more than 500 miles away, no plan exists, and the
   API says where the gap is.

"Next cheaper or equal" is found for all stations in one pass with a monotonic stack, so the
optimiser is O(n) after sorting and runs in under 1 ms.

**Why this is the cheapest plan.** This is the standard greedy strategy for the fixed-route
refuelling problem with linear prices and fuel that can be bought in any amount. The argument
has two steps:

- *A station no more expensive than here is within range.* Every station before it costs more,
  so any fuel another plan buys before reaching it could be bought here instead at a lower or
  equal price. Buying just enough to arrive there empty is therefore never worse.
- *No station within range is as cheap.* Every gallon this tank can hold will be burned within
  the next 500 miles, where all fuel costs more. Any plan that leaves with less than a full
  tank can move its next purchases here and pay less.

Applying the step that fits at each station gives a plan no other plan can beat. It reports no
plan only when two consecutive stations (or the origin and the first station) are more than one
tank apart, which no plan can cross.

Fuel is never bought at the origin itself, so stations whose position is mile 0 are ignored.

**Small top-ups are intentional.** The plan strictly minimises cost, with no minimum purchase
and no penalty per stop. If a cheap station is followed by more cheap stations, it can be
cheapest to top up a gallon or two at each. For example, New York → Los Angeles buys 1.13 gal in
Omaha and 1.29 gal in Lexington, NE. A driver might skip those, but doing so would cost more,
and the brief asks for the cost-effective plan.

**How it is tested.** The argument above is the basis for correctness; the tests are evidence,
not a proof:

- Every plan is replayed through an independent tank simulator. It checks that the tank never
  goes negative or above 50 gallons, that the destination is reached, and that the totals
  reconcile.
- A dynamic-programming search over discrete fuel levels (1, 0.1 and 0.01 gallon steps) is
  compared with the optimiser on 640 seeded random trips with up to 30 stations. For these
  trips every distance is a whole number of fuel steps, so the search's answer is the true
  optimum for that trip, and the optimiser matched it every time.
- This covers only grid-aligned, small random cases, not every possible input.
- Deliberately broken versions of the optimiser (always fill up, never fill up, use the next
  station instead of the next cheaper one) fail these tests.

## Requirements

- Python 3.12 or newer (developed and tested on 3.14)
- Django 6.1.3, Django REST Framework 3.18.3, NumPy, requests (see `requirements.txt`)
- Internet access for OSRM, Nominatim (free-form addresses only) and map tiles

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt     # or requirements.txt without the test tools
cp .env.example .env                    # optional; every setting has a default
python manage.py runserver
```

Then open <http://127.0.0.1:8000/> for the map, or call the API directly.

### Configuration

All settings are optional environment variables (see `.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_SECRET_KEY` | development key | Set a real key outside local use |
| `DJANGO_DEBUG` | `true` | Django debug mode |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated host names |
| `OSRM_BASE_URL` | `https://router.project-osrm.org` | Routing server |
| `NOMINATIM_BASE_URL` | `https://nominatim.openstreetmap.org` | Geocoder for free-form addresses |
| `HTTP_USER_AGENT` | `spotter-fuel-route/1.0` | Sent to OSRM and Nominatim, as their usage policies require |
| `ROUTE_CORRIDOR_MILES` | `10` | Maximum distance between a station and the route |
| `MAP_TILE_URL` | Stadia Maps "Alidade Smooth" | Leaflet tile URL template for the map background |
| `MAP_TILE_ATTRIBUTION` | Stadia Maps, OpenMapTiles, OpenStreetMap | Attribution HTML shown on the map; change it with the provider |
| `MAP_TILE_MAX_ZOOM` | `20` | Highest zoom the tile provider serves |

### Data preparation

The prepared files are committed, so this step is only needed if a source file changes:

```bash
python manage.py prepare_stations          # add -v 2 to list unmatched cities
```

It reads `data/raw/fuel-prices-for-be-assessment.csv` (never modified) and the
[2026 Census Gazetteer places file](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html)
(`data/raw/2026_Gaz_place_national.zip`), and rewrites `data/stations.csv` and
`data/us_places.csv`. The output is deterministic, and a test checks that the committed files
match a fresh run.

| Step | Rows |
|---|---|
| Rows in the supplied CSV | 8,151 |
| Exact duplicate rows removed | 26 |
| Canadian rows removed (AB, BC, MB, NB, NS, ON, QC, SK, YT) | 620 |
| Rows with invalid prices | 0 |
| US stations (OPIS ID + address + city + state) | 6,626 |
| Matched to a Gazetteer place, kept | **6,324 (95.4%)** |
| City not found, excluded (mostly New England/NJ townships) | 299 |
| City name ambiguous, excluded (e.g. two Wilmington, IL about 140 miles apart) | 3 |

- **Repeated prices.** Each station ID has one rack and up to several price observations with no
  date. The price used is their **median**; the minimum, maximum and count are kept in
  `stations.csv`. It is a summary of the supplied data, not a verified current price.
- **Station names.** 227 stations appear under more than one name. The most frequent name is
  used, and ties go to the name that appears first in the file.
- **City matching.** Names are compared after normalisation: case, punctuation, `St`/`Saint`,
  `Ft`/`Fort`, `Mt`/`Mount`, accents (`Cañon City`) and Gazetteer suffixes (`Abbeville city`).
  Where a name matches several places, an incorporated place beats a census-designated place, and
  places within 10 miles of each other count as one locality. Anything still ambiguous is
  excluded rather than guessed.

## API

### `GET /api/v1/fuel-route/`

| Parameter | Description |
|---|---|
| `start` | Start location: `"City, ST"`, `"City, State"` or a US street address (max 200 characters) |
| `finish` | Finish location, in the same forms |

```bash
curl -G "http://127.0.0.1:8000/api/v1/fuel-route/" \
     --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Denver, CO"
```

Example response (a real Chicago → Denver run served from cache; geometry shortened):

```json
{
  "trip": {
    "start": {"query": "Chicago, IL", "name": "Chicago, IL", "latitude": 41.837045,
              "longitude": -87.684939, "source": "gazetteer"},
    "finish": {"query": "Denver, CO", "name": "Denver, CO", "latitude": 39.76185,
               "longitude": -104.881105, "source": "gazetteer"},
    "distance_miles": 1002.7,
    "duration_hours": 17.8
  },
  "route": {
    "provider": "osrm",
    "geometry": {"type": "LineString",
                 "coordinates": [[-87.68488, 41.83705], [-87.68526, 41.84034], "...", [-104.8807, 39.76256]]},
    "map_url": "/fuel-route/map/?start=Chicago%2C+IL&finish=Denver%2C+CO"
  },
  "fuel_stops": [
    {"sequence": 1, "opis_id": 69840, "name": "KUM & GO #0370", "address": "I-80, EXIT 439 & SR-370",
     "city": "Gretna", "state": "NE", "latitude": 41.127917, "longitude": -96.196863,
     "coordinate_precision": "city", "route_mile": 482.9, "distance_from_route_miles": 0.2,
     "price_per_gallon": 2.92066666, "arrival_fuel_gallons": 1.71, "gallons": 5.93, "cost": 17.33},
    {"sequence": 2, "opis_id": 68368, "name": "AKAL TRAVEL CENTER", "address": "I-80 EX 360",
     "city": "Waco", "state": "NE", "latitude": 40.897, "longitude": -97.461747,
     "coordinate_precision": "city", "route_mile": 559.3, "distance_from_route_miles": 5.2,
     "price_per_gallon": 2.799, "arrival_fuel_gallons": 0.0, "gallons": 44.34, "cost": 124.1}
  ],
  "summary": {
    "distance_miles": 1002.7,
    "fuel_consumed_gallons": 100.27,
    "initial_fuel_gallons": 50.0,
    "fuel_purchased_gallons": 50.27,
    "arrival_fuel_gallons": 0.0,
    "stops": 2,
    "stations_in_corridor": 201,
    "en_route_fuel_cost": 141.43,
    "initial_fuel_cost_included": false,
    "currency": "USD"
  },
  "assumptions": {"max_range_miles": 500.0, "mpg": 10.0, "tank_gallons": 50.0, "...": "..."},
  "meta": {"cached": true, "external_calls": {"routing": 0, "geocoding": 0}, "elapsed_ms": 1.6}
}
```

Here the cheaper Waco station is 76 miles past Gretna, so at Gretna the plan buys only the
5.93 gallons needed to get there, then fills up at Waco for the rest of the trip.

- `fuel_consumed_gallons = initial_fuel_gallons + fuel_purchased_gallons - arrival_fuel_gallons`.
- `en_route_fuel_cost` is the sum of the stop costs. It **excludes** the initial full tank, whose
  purchase price is unknown, so it is the money spent on fuel during the trip, not an all-in fuel
  cost for the distance.
- Each stop shows the price used, the fuel in the tank on arrival, how much to buy, and how far
  the station is from the route.
- `route.geometry` is thinned to about one point every half mile (5,244 points for
  New York → Los Angeles) to keep responses small.
- `meta.external_calls` counts the OSRM and Nominatim requests made for this response.

### Errors

Every error uses the same shape: `{"error": {"code": ..., "message": ..., "details": {...}}}`.

| Status | Code | When |
|---|---|---|
| 400 | `invalid_request` | Missing, empty or overlong `start`/`finish`, or an unknown parameter |
| 400 | `same_location` | Start and finish are the same place |
| 422 | `location_not_found` | The location cannot be resolved |
| 422 | `location_outside_usa` | The location is outside the USA (e.g. `Toronto, ON`) |
| 422 | `no_route` | OSRM finds no drivable route |
| 422 | `no_feasible_fuel_plan` | A stretch of the route has no reachable station; `details` gives the gap's miles |
| 502 | `routing_provider_error` / `geocoding_provider_error` | The external service failed or returned something unexpected |
| 504 | `routing_provider_timeout` | OSRM did not answer within 15 seconds |
| 500 | `internal_error` | An unexpected server error (details are logged, not returned) |

### Web interface

Open <http://127.0.0.1:8000/> (it redirects to `/fuel-route/map/`). The page is a static shell
whose JavaScript calls the JSON API above, so it shows exactly what the API returns:

- Start and destination fields with validation, a "Plan route" button and three example trips.
- A loading indicator while a new trip is being planned.
- The route, the start and destination, and numbered fuel stops on a street map. Clicking
  a marker, or a stop in the side panel, shows the station, its mile on the route, the fuel on
  arrival, and how much to buy at what price.
- Distance, driving time, en-route fuel cost, fuel consumed, initial fuel, fuel purchased and
  fuel left on arrival.
- Whether the answer came from the cache, how many external calls it needed and the server
  time.
- Error messages from the API, shown in the panel or next to the field they concern.

Stop markers have a dashed outline, and every popup says the position is an approximate
city-level location, not the station's exact GPS position. Each trip gets its own URL
(`?start=...&finish=...`), so the browser's back button and the API's `route.map_url` link
both work. The layout stacks the map above the details on narrow screens.

### Map tiles and free services

Everything the project calls is free, with no paid plan, subscription or card. Only one
service, Stadia Maps, needs anything beyond the defaults, and only if the app is moved off
your own computer.

| Service | Used for | Key or account | Conditions |
|---|---|---|---|
| [Stadia Maps](https://stadiamaps.com/) "Alidade Smooth" raster tiles | Map background | None when the page is opened from `localhost` or `127.0.0.1` | Free plan is non-commercial. Keyless local use has strict, unpublished rate limits; regular HTTP 429 responses mean a free account (no card) is needed. A deployed site needs a free account with its domain registered. |
| [OSRM demo server](https://project-osrm.org/) | Routing | None | No uptime guarantee; light use only |
| [Nominatim](https://nominatim.org/) | Free-form addresses only | None | At most one request per second, identifying User-Agent, results cached |
| [Leaflet](https://leafletjs.com/) from unpkg | Map library | None | Pinned to 1.9.4 with integrity hashes |

The required attribution, "© Stadia Maps © OpenMapTiles © OpenStreetMap" with links, is
always shown in the map corner.

The tile provider is set in one place: `MAP_TILE_URL`, `MAP_TILE_ATTRIBUTION` and
`MAP_TILE_MAX_ZOOM` in `config/settings.py`, each overridable from `.env`. Any provider used
instead must be free under its own terms and must be credited.

**Why not OpenStreetMap's own tile server?** An earlier version used `tile.openstreetmap.org`,
and in a normal browser it showed "Access blocked" tiles (HTTP 403). The most likely cause is
Django's default `Referrer-Policy: same-origin`, which stops the browser sending a Referer
header to other sites, while OSM's tile policy requires one from browser apps. The tile
requests were confirmed to carry no Referer. Stadia's keyless local access depends on the same
header, and it returned HTTP 401 until the header was sent.

The project now sets `SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, the
browser's own default. Tile servers receive only the origin (`http://127.0.0.1:8000/`), never
the page path or the trip being searched. A test checks this header.

OSM describes its tile service as best-effort, with no guarantee, and says it may block apps
without notice, so it is not the default. It can still be selected through the settings above,
but it was not re-tested after the header fix, and a block already applied may persist. The [USGS National
Map](https://basemap.nationalmap.gov/arcgis/rest/services) also offers keyless US basemaps,
but its usage terms were not confirmed here.

### Postman

Import `postman/fuel-route.postman_collection.json` into Postman and run the collection. It holds
five trips and four error cases, each with tests for the status code, the response shape, fuel
totals and stop order. The base URL is the collection variable `baseUrl` (default
`http://127.0.0.1:8000`). The same collection runs from the command line with Postman's runner:

```bash
npx newman@6.2.1 run postman/fuel-route.postman_collection.json
```

Without Postman, the same checks can be made with `curl`, with the server running:

```bash
API=http://127.0.0.1:8000/api/v1/fuel-route/
curl -G $API --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Denver, CO"         # 200, 2 stops, $141.43
curl -G $API --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Denver, CO"         # 200, meta.cached: true
curl -G $API --data-urlencode "start=Chicago, IL"                                              # 400 invalid_request
curl -G $API --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Chicago, Illinois"  # 400 same_location
curl -G $API --data-urlencode "start=Chicago, IL" --data-urlencode "finish=Toronto, ON"        # 422 location_outside_usa
curl -X POST $API                                                                              # 405 method_not_allowed
```

## End-to-end results

These are from a run of the real web page in headless Microsoft Edge against the local server,
starting with an empty cache and using the public OSRM and Nominatim services. Each trip was
typed into the form and submitted. The test checked that the panel and markers matched the API
response, and that the response's fuel totals and stop costs reconciled.

| Trip | Distance | Stops | En-route cost | External calls (first request) |
|---|---|---|---|---|
| Chicago, IL → Denver, CO | 1,002.7 mi | 2 | $141.43 | 1 routing |
| New York, NY → Los Angeles, CA | 2,810.5 mi | 15 | $699.30 | 1 routing |
| Seattle, WA → Dallas, TX | 2,084.0 mi | 10 | $486.37 | 1 routing |
| Dallas, TX → Atlanta, GA | 778.8 mi | 3 | $78.18 | 1 routing |
| Los Angeles, CA → San Diego, CA | 123.6 mi | 0 | $0.00 | 1 routing |
| 1600 Pennsylvania Ave NW, Washington, DC → Chicago, IL | 696.0 mi | 1 | $58.99 | 1 routing, 1 geocoding |

Repeating any of these was answered from the cache with no external calls. The same run checked:

- `Toronto, ON` (outside the USA), `Chicago, Illinois` (same place) and an unknown place name
  all showed the right error.
- Validation, marker and list popups, the example buttons and the back button all worked.
- The 390-pixel mobile layout had no sideways scrolling.
- No JavaScript errors and no failed asset, tile or favicon loads.

## Performance

Measured locally on Windows 11, Python 3.14, against the public OSRM server:

| Trip | Route points | OSRM request | Local processing | Cached response |
|---|---|---|---|---|
| Los Angeles → San Diego (124 mi) | 2,076 | 1.6 s | 7 ms | – |
| Dallas → Atlanta (779 mi) | 8,184 | 1.5 s | 33 ms | – |
| Chicago → Denver (1,003 mi) | 9,245 | 2.8 s | 44 ms | 9 ms |
| Seattle → Dallas (2,084 mi) | 22,532 | 2.1 s | 110 ms | – |
| New York → Los Angeles (2,811 mi) | 35,364 | 2.3 s | 148 ms | 17 ms |

"Local processing" is the corridor search, optimiser and response building; "cached response" is
the end-to-end HTTP time for a repeated request. The first request after start-up also loads the
station catalogue (about 75 ms). Nearly all of a cold request is the OSRM round trip.

The corridor search sorts stations by longitude and, for each batch, compares them only with
route segments whose bounding box (widened by the corridor) overlaps the batch. This is exact,
and it brought New York → Los Angeles from about 1.6 s with a plain bounding-box filter down to
130 ms without needing SciPy.

## Testing

```bash
pytest          # 128 tests, about 4 seconds
ruff check . && ruff format --check .
```

External HTTP is mocked in every test, and an unmocked request fails, so the suite never calls a
live service. It covers:

- **Data preparation:** duplicates, Canadian rows, price validation, median aggregation, name
  resolution, Gazetteer matching and ambiguity, and determinism.
- **Optimiser:** hand-worked cases (full, partial and empty tanks, 500-mile boundaries,
  same-mile stations, equal prices, the origin rule), the tank simulator, and the DP oracle.
- **Geometry:** distances, mile markers, corridor edges, stations past the destination, and
  bounded projection against brute force.
- **Geocoding and routing:** local lookups, the Nominatim fallback and its cache, non-US inputs,
  timeouts and malformed responses.
- **API and web page:** every status code above, response reconciliation, cache hits with zero
  external calls, and the page shell.

## Assumptions and limitations

- **Vehicle:** 50-gallon tank, 10 MPG, 500-mile range, leaves full, no reserve at arrival, never
  buys at the origin.
- **The cost is en-route spending, not the whole trip's fuel cost.** `en_route_fuel_cost` covers
  the fuel bought along the way. The initial full tank (50 gallons) is used but not priced,
  because its purchase price is unknown, so the trip's total fuel cost would be higher.
- **Station positions are approximate.** They are city points from the Census Gazetteer, because
  60% of the supplied addresses are highway exits ("I-80, EXIT 439") that a free geocoder cannot
  place reliably. The API and map label them `coordinate_precision: "city"` / "approximate". A
  station can be some distance from its city point: Miccosukee Service Plaza, listed under Fort
  Lauderdale, is about 40 miles west on I-75.
- **Corridor:** stations within 10 miles of the route are considered. On the routes tested,
  5 miles gave plans $4–9 dearer and 15 miles changed nothing. Detour distance is shown but not
  added to fuel use.
- When the route passes the same city twice, a station there can be placed on either pass.
- **Coverage follows the CSV:** it has only 16 California rows, none near Los Angeles–San Diego,
  so that trip shows no stations (it needs none). Trips through areas the data does not cover
  can return `no_feasible_fuel_plan`.
- Prices are the supplied figures (USD per gallon, undated), not live prices.
- The map tiles use Stadia Maps' free, non-commercial plan, which allows keyless use only from
  `localhost`/`127.0.0.1` and is rate-limited. See "Map tiles and free services".
- The public OSRM server has no uptime guarantee and asks for light use. Durations are OSRM's
  estimates.
- 4.6% of US stations (302 of 6,626) could not be located and are not used.
- The cache lives in the `.cache` folder. Delete it to force fresh routing calls, for example
  before demonstrating the call counts.

## Project layout

```
config/                     Django settings and root URLs
data/raw/                   supplied fuel CSV and Census Gazetteer (unchanged)
data/stations.csv           prepared station catalogue
data/us_places.csv          place index for resolving "City, ST"
fuel_route/
  preparation.py            cleaning, aggregation and Gazetteer matching (prepare_stations)
  places.py                 place-name normalisation and US states
  geocoding.py              start/finish resolution
  routing.py                the OSRM request
  geometry.py               distances and projection onto the route
  stations.py               in-memory catalogue and corridor search
  optimizer.py              fuel purchase optimisation (no Django imports)
  planning.py               request flow, caching and external-call counting
  serializers.py            query validation and response shape
  views.py, urls.py         API endpoint, map page and error mapping
  templates/fuel_route/     Leaflet map page
  tests/                    pytest suite
postman/                    Postman collection
```
