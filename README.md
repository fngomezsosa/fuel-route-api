# Fuel Route API

A Django REST API that, given a start and a finish location in the USA, returns:

- the driving route (GeoJSON) and a link to an interactive map of it,
- the optimal fuel stops along the route, based on the truck-stop prices of the assessment's
  fuel-price CSV, for a vehicle with a **500-mile range**. "Optimal" means the lowest fuel cost
  plus a configurable **$15 fixed cost per stop**,
- the total fuel cost of the whole trip at **10 miles per gallon**.

The ideal request makes **exactly one external call** (to the routing provider). Locations are
resolved offline, stations are selected in memory, and repeated requests are served from cache
with **zero** external calls.

---

## Quick start

Requires Python 3.12+ (developed and tested on 3.13).

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py load_places      # offline US places table (GeoNames), ~10 s
python manage.py load_stations    # pre-geocoded stations from data/stations_geocoded.csv, ~1 s
python manage.py runserver
```

Then open <http://localhost:8000/api/route/map/?start=New+York,+NY&finish=Los+Angeles,+CA>.

**With Docker** (does migrate + data load on start, serves with gunicorn):

```bash
docker build -t fuel-route-api .
docker run --rm -p 8000:8000 fuel-route-api
```

**Tests:** `pytest` (122 tests, ~1.5 s, no network).

None of these steps needs the original assessment CSV: the cleaned and geocoded stations are
committed as `data/stations_geocoded.csv`. The raw file is only needed to rebuild that file
(see [Data pipeline](#data-pipeline-offline-run-once)).

Configuration is via environment variables; copy `.env.example` to `.env` to change anything
(range, mpg, corridor width, routing provider, cache backend, ...). No API key is required.

---

## API

### `POST /api/route/` (or `GET /api/route/?start=...&finish=...`)

```json
{ "start": "New York, NY", "finish": "Los Angeles, CA" }
```

Each location can be:

| Format       | Example                                    | Resolved by                      |
|--------------|--------------------------------------------|----------------------------------|
| `City, ST`   | `Dallas, TX`, `St. Louis, MO`              | offline table (0 external calls) |
| `City, State`| `Dallas, Texas`, `Dallas, TX, USA`         | offline table (0 external calls) |
| `lat,lon`    | `32.7767,-96.7970`                         | parsed directly                  |
| anything else| `1600 Pennsylvania Ave, Washington DC`     | Nominatim fallback (1 call, cached) |

### Response (trimmed)

```json
{
  "start":  {"query_label": "New York City, NY", "lat": 40.71427, "lon": -74.00597, "source": "offline"},
  "finish": {"query_label": "Los Angeles, CA",   "lat": 34.05223, "lon": -118.24368, "source": "offline"},
  "route": {
    "distance_miles": 2793.9,
    "duration_hours": 49.78,
    "provider": "osrm",
    "geometry": {"type": "LineString", "coordinates": [[-74.00597, 40.71427], "..."]}
  },
  "fuel_stops": [
    {
      "station": "SHEETZ #639", "opis_id": 72445, "address": "I-80 Exit 223",
      "city": "Youngstown", "state": "OH", "lat": 41.09978, "lon": -80.64952,
      "mile_marker": 390.6, "distance_from_route_miles": 3.7,
      "price_per_gallon": 3.059, "gallons": 35.23, "cost": 107.78
    }
  ],
  "total_gallons": 279.39,
  "total_fuel_cost": 853.33,
  "en_route_gallons": 229.39,
  "en_route_fuel_cost": 700.38,
  "initial_tank": {"gallons": 50.0, "price_per_gallon": 3.059, "cost": 152.95, "priced_at": "first_fuel_stop"},
  "optimization": {
    "objective": "en_route_fuel_cost + stop_penalty_usd * number_of_stops",
    "stop_penalty_usd": 15.0, "number_of_stops": 6, "objective_usd": 790.38
  },
  "stations_considered": 459,
  "assumptions": {
    "range_miles": 500.0, "mpg": 10.0, "start_tank": "full",
    "start_tank_pricing": "fuel used from the starting tank is charged at the first fuel stop's price",
    "stop_penalty_usd": 15.0, "min_fuel_at_arrival": 0, "corridor_miles": 10.0,
    "station_location_precision": "city-level"
  },
  "map_url": "/api/route/map/?start=New+York%2C+NY&finish=Los+Angeles%2C+CA",
  "meta": {"cache": "miss", "external_api_calls": 1, "elapsed_ms": 1898.7}
}
```

Cost fields:

| Field | Meaning |
|-------|---------|
| `total_fuel_cost` / `total_gallons` | Fuel for the **whole trip** (`distance / mpg` gallons): the starting tank plus everything bought on the way |
| `en_route_fuel_cost` / `en_route_gallons` | Only what is bought at `fuel_stops` |
| `initial_tank` | Fuel used from the starting tank, and the price it is charged at (see [Assumptions](#assumptions)) |
| `optimization` | What the stop selection minimized: `en_route_fuel_cost + stop_penalty_usd × number_of_stops` |

`meta.cache` is `miss` (route fetched), `route_hit` (route reused, plan recomputed) or `hit`
(whole response from cache). `meta.external_api_calls` counts HTTP calls made by this request.

### Errors

All errors are JSON with an `error` code and a human-readable `detail`:

| Status | `error`              | When |
|--------|----------------------|------|
| 400    | `invalid_request`    | `start`/`finish` missing, empty, too long, or identical |
| 400    | `invalid_location`   | Location cannot be parsed/found, or is outside the US (`field` says which one) |
| 422    | `route_not_found`    | The routing provider has no drivable route between the points |
| 422    | `no_fuel_coverage`   | Some stretch longer than 500 miles has no station in the corridor (`gap_start_mile`, `gap_end_mile`) |
| 502    | `routing_unavailable`| The routing provider failed or timed out |

### `GET /api/route/map/?start=...&finish=...`

An HTML page (Leaflet + OpenStreetMap tiles from CDN) that draws the route, the start and finish,
and numbered fuel stops whose popups show name, price, gallons and cost. It calls the same service
as the JSON endpoint, so it shares the cache.

OpenStreetMap's tile servers require a `Referer` header. Without one they return a
"403 Access blocked" image instead of the tile ([tile usage policy](https://operations.osmfoundation.org/policies/tiles/)).
Django's default `Referrer-Policy: same-origin` strips it on cross-origin requests, so the project
sets `SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"`, and the page repeats it in a
`<meta name="referrer">` tag. Browsers then send only the page origin, never the path or query
string. The OpenStreetMap attribution stays visible in the map corner.

### curl examples

```bash
# Cross-country
curl -s -X POST localhost:8000/api/route/ -H 'Content-Type: application/json' \
     -d '{"start": "New York, NY", "finish": "Los Angeles, CA"}' | jq '{total_fuel_cost, en_route_fuel_cost, total_gallons, stops: [.fuel_stops[] | {station, city, state, price_per_gallon, gallons}]}'

# Short trip: fits in one tank, no stops (its fuel is still costed via initial_tank)
curl -s 'localhost:8000/api/route/?start=Dallas,+TX&finish=Houston,+TX' | jq '{distance: .route.distance_miles, fuel_stops, total_fuel_cost, initial_tank}'

# Coordinates
curl -s 'localhost:8000/api/route/?start=41.8781,-87.6298&finish=39.7392,-104.9903' | jq .total_fuel_cost

# Error: outside the US -> 400
curl -s 'localhost:8000/api/route/?start=Chicago,+IL&finish=48.8566,2.3522'
```

A Postman collection with the same three cases (short, cross-country, error) is in
`postman_collection.json`.

---

## Assumptions

All configurable through environment variables (see `.env.example`).

- **Range:** 500 miles per full tank (`VEHICLE_RANGE_MILES`).
- **Efficiency:** 10 miles per gallon (`VEHICLE_MPG`), so a full tank is 50 gallons.
- **Start:** the vehicle leaves with a full tank. It may arrive at the destination empty (no reserve).
- **Starting-tank pricing:** `total_fuel_cost` covers all the fuel the trip burns
  (`distance / mpg` gallons). The fuel used from the starting tank
  (`distance / mpg − en_route_gallons`, i.e. 50 gallons on any trip that needs a stop) is charged
  at the **price of the first fuel stop**, since that is what it costs to replace. Fallbacks when
  there is no stop: the first station along the route (nearest the start, cheapest at that mile),
  or the dataset's average price if the corridor has no station. `initial_tank.priced_at` says
  which rule was used. `en_route_fuel_cost` is reported separately and covers only the purchases
  at `fuel_stops`.
- **Stop penalty:** each fuel stop costs a fixed **$15** in the optimization (`STOP_PENALTY_USD`).
  It stands for the time and hassle of stopping. It is **not** added to `total_fuel_cost`; it only
  decides whether saving a few cents per gallon is worth one more stop. Set it to `0` for the
  pure cheapest-fuel plan.
- **Optimization scope:** the optimizer minimizes `en_route_fuel_cost + $15 × stops`. The
  starting tank is outside that objective, because it is already in the truck and no stop choice
  changes what it cost to fill. Its valuation above is an accounting rule for reporting.
- **Corridor:** only stations within 10 straight-line miles of the route are considered
  (`CORRIDOR_MILES`). The detour to reach a station is not added to the fuel used.
- **Prices:** the CSV's `Retail Price` is the price per gallon and is constant for the trip.

---

## Fuel-stop algorithm

Minimize **fuel bought en route + $15 × number of stops**, with a 500-mile tank that starts full.
This is the "gas station problem" with a fixed cost per stop, solved exactly with dynamic
programming (`fuelroute/services/optimizer.py`).

**Key fact** (Khuller, Malekian & Mestre, *To fill or not to fill: the gas station problem*, 2007):
for a fixed set of stops, some optimal plan has the driver, at each stop, either **fill the
tank** or **buy just enough to reach the next stop**. So the fuel left on arrival at station `j`
can only be:

- `0`, or
- `R − d(i, j)`, where `i` is an earlier, cheaper station within one tank where the driver
  filled up. The start counts as a free station with a full tank, which gives the arrival state
  `R − mile(j)`.

**DP.** Let `C(i, g)` be the minimum cost from station `i`, arriving with fuel `g`, to the
destination. It is computed backwards from the destination. From `(i, g)` the options are:

| Option | Buy at `i` | Next state | Extra cost |
|--------|------------|------------|------------|
| Finish (destination within one tank) | `max(0, D − pos_i − g)` | — | — |
| Go to station `j` and arrive empty (`g ≤ d`) | `d(i, j) − g` | `(j, 0)` | $15 at `j` |
| Fill up and go to a pricier station `j` | `R − g` | `(j, R − d(i, j))` | $15 at `j` |

Implementation details:

- Before the DP, gaps between consecutive refuel points (start, stations, finish) are checked;
  a gap over 500 miles returns `422 no_fuel_coverage`.
- Stations sharing a mile marker (same city) are first reduced to the cheapest one.
- Each station is evaluated with one vectorized numpy expression over (its arrival states) ×
  (stations within one tank).
- On New York → Los Angeles (459 corridor stations, ~200 distinct positions) the DP takes about
  15 ms.

**Correctness check.** `fuelroute/tests/test_optimizer.py` tests the DP against a brute force on
60 random small instances. The brute force tries **every subset** of stations as the set of stops
and finds that subset's exact minimum fuel cost with an integer DP over fuel levels. The objective
matches on every instance. An extra offline run of 777 random instances (with duplicate mile
markers, price ties and stations at the endpoints) also found no mismatch.

**Effect of the penalty** on New York → Los Angeles:

| `STOP_PENALTY_USD` | Stops | En-route fuel | Total fuel (whole trip) |
|--------------------|-------|---------------|-------------------------|
| 0 (pure cheapest fuel) | 17 | $693.27 | $846.22 |
| **15 (default)** | **6** | **$700.38** | **$853.33** |
| 50 | 5 (the minimum for 2,794 mi) | $719.77 | $872.72 |

With no penalty, the cheapest plan includes many 1–2 gallon "top-ups" that save cents. The default
$15 removes 11 of those stops for $7.11 more fuel.

---

## Design decisions

### Data pipeline (offline, run once)

`python manage.py load_stations --rebuild` regenerates `data/stations_geocoded.csv` from the raw
assessment CSV.

**The original CSV is not in the repository** (it is listed in `.gitignore` and `.dockerignore`).
To rebuild, copy it to **`data/fuel-prices-for-be-assessment.csv`**, or point to it with
`--raw /path/to/fuel-prices-for-be-assessment.csv`. The rebuild also needs the places table
(`load_places`). The steps are:

1. **Cleaning:** whitespace is collapsed (the raw `City` values have trailing padding) and
   prices and IDs are validated.
2. **US only:** rows whose `State` is not one of the 50 states + DC are dropped. These are the
   Canadian provinces AB, BC, MB, NB, NS, ON, QC, SK and YT: **620 rows**.
3. **Deduplication:** the feed lists some truck stops several times, with different names
   (e.g. `PILOT TRAVEL CENTER #1243` and `PILOT #1243`) and sometimes different prices. Rows
   are merged on **(OPIS ID, address, city, state)**, and the **lowest price** is kept together
   with the name that came with it. The reasoning is that it is the same physical pump, and the
   lowest listed price is the one a driver choosing that station would aim for. This merges
   **905 rows**: 8,151 raw rows → **6,626 unique US stations** in 3,813 cities. After
   deduplication every OPIS ID is unique.
4. **Geocoding (city level):** the CSV has no coordinates, so each station gets the coordinates of
   its `(city, state)`:
   - **GeoNames offline gazetteer** (US populated places), matched on a normalized key
     (`St.`→`Saint`, `Ft`→`Fort`, `Mc Lean`=`McLean`, `S Coffeyville`→`South Coffeyville`,
     accents and spaces removed). When a name repeats inside a state, the most populated place
     wins. **3,803 / 3,813 cities** match.
   - **Manual override** (`data/geocode_overrides.csv`, 1 city): `Crescent, PA`. Nominatim's
     free-text answer for it was a park in Philadelphia, but the station is on SR-51 near
     Pittsburgh.
   - **Nominatim** fallback for the remaining **9 cities**. It runs at most 1 request per second,
     its results are cached in `data/nominatim_cache.json` (committed), and it **never runs
     during an API request**.
5. The result is saved to the database **and** committed as `data/stations_geocoded.csv` (with a
   `geo_source` column), so `load_stations` (no flags) loads it without any network access.

`data/us_places.csv.gz` (US populated places + alternate names, used for offline geocoding) and
`data/neighbor_places.csv.gz` (Canadian/Mexican border-area places, used for the US check) are
built from the GeoNames dumps by `python manage.py build_places --geonames US.zip --neighbors CA.zip MX.zip`.
They are committed, so this step is never needed for setup.

### Request flow

```
start/finish ──► resolve (offline SQLite lookup / lat,lon parse)      0 external calls
             ──► route (OSRM, cached by rounded coordinates)          1 external call
             ──► densify polyline to 1-mile steps, cumulative miles   numpy
             ──► corridor selection (bbox mask + cKDTree)             numpy/scipy
             ──► DP optimizer (fuel + stop penalty)                   ~15 ms
             ──► JSON (whole response cached by start/finish)
```

- **Layering:** views (`fuelroute/views.py`) only validate input with a DRF serializer and map
  domain exceptions to HTTP status codes. All logic is in `fuelroute/services/` (pure functions and
  small classes, testable without HTTP). The JSON endpoint and the map page call the same
  `planner.plan_trip()`.
- **Routing provider:** `RoutingClient` is an abstract class with two implementations,
  `OSRMClient` (default; public demo server, no key) and `OpenRouteServiceClient`
  (`ROUTING_PROVIDER=ors` + `ORS_API_KEY`). If `ORS_API_KEY` is set while using OSRM, ORS is used
  automatically when OSRM is down. That request then makes 2 calls instead of 1. A
  `requests.Session` keeps the TLS connection to the provider alive between requests.
- **US validation:** a location must fall inside the US bounding boxes (CONUS, Alaska, Hawaii)
  **and** its nearest populated place, among ~168k US and ~100k Canadian/Mexican border-area
  places, must be a US one within 40 miles. In practice this correctly rejects Windsor ON,
  Fort Erie ON, Ciudad Juárez and Tijuana, and accepts Detroit, Buffalo, El Paso and San Diego.
- **Station selection:** stations are loaded once per process into numpy arrays (and preloaded at
  worker start in `config/wsgi.py`). For each request:
  1. A vectorized bounding-box mask (route bbox padded by the corridor) drops most stations.
  2. A `scipy.spatial.cKDTree` is built over the ~1-mile-spaced route points, and the remaining
     stations are queried against it in one call. This returns each station's nearest route
     point and its distance. Points are projected to **3-D unit-sphere coordinates** rather than
     a local equirectangular plane. Chord distance on the sphere maps exactly to great-circle
     distance, so the 10-mile corridor stays exact across a 2,800-mile, multi-latitude route,
     where a single equirectangular projection would be off by ~10%.
  3. `mile_marker` = cumulative mileage of that nearest route point. Geometry mileage is scaled to
     the provider's road distance so markers add up to `route.distance_miles`.
- **Caching** (Django cache, file-based by default so it is shared across gunicorn workers and
  survives restarts; switch to Redis/Memcached via `CACHE_BACKEND`):
  - full response keyed by normalized `(start, finish)` + assumptions, so a repeat request makes 0
    external calls;
  - route keyed by rounded coordinates + provider, so `"New York, NY"` and `"40.71427,-74.00597"`
    share one routing call;
  - Nominatim lookups (positive and negative results).

---

## Performance

Measured on a laptop, gunicorn with 2 sync workers in Docker, `POST {"start": "New York, NY",
"finish": "Los Angeles, CA"}` (2,794 miles, 34,795 geometry points, 459 corridor stations, 6 stops):

| Scenario | Wall time (curl) | Server time | External calls |
|----------|------------------|-------------|----------------|
| Cold cache | **2.29 s** | 2.23 s | **1** (OSRM) |
| Warm cache | **~0.044 s** | ~11 ms | **0** |

In a cold request, OSRM itself takes 0.3–2 s (it varies a lot on the public demo server).
Everything else is small:

- geocoding: ~2 ms
- densify + corridor selection: ~10 ms
- DP optimizer: ~15 ms

Most of the remaining warm-path time is serializing and transferring the full route geometry
(~800 KB of JSON; **~245 KB with gzip**, enabled through `GZipMiddleware`).

---

## Known limitations

- **City-level station positions.** Stations are placed at their city's center, not at the
  highway exit in their address (`I-44, EXIT 283`). Mile markers and distances to the route are
  therefore approximate (typically within a few miles), and stations in big cities can look
  farther from the highway than they are. The 10-mile corridor absorbs most of this.
- **Ambiguous city names** inside one state resolve to the most populated match.
- **Detours** to reach a station are not added to the fuel consumed or the route.
- **Routes through Canada** (e.g. Seattle → Anchorage) usually return `422 no_fuel_coverage`,
  because Canadian stations are excluded from the data.
- **OSRM public demo server** has no SLA and a fair-use policy. Point `OSRM_BASE_URL` at a
  self-hosted OSRM, or configure OpenRouteService, for real traffic.
- **Prices** are a static snapshot from the provided CSV.
- **Response size:** the full-resolution geometry is returned. A client that only needs the stops
  can ignore it; simplifying it server-side (Douglas–Peucker) would be the next optimization.
- **US check near borders and coasts** is accurate to a few miles. Points a few miles offshore are
  accepted, and OSRM snaps them to the nearest road.

---

## Project layout

```
config/                     Django settings (env-driven), URLs, WSGI (preloads indexes)
fuelroute/
  services/
    geo.py                  haversine, densify, unit-sphere projection, name normalization
    geocoding.py            location parsing, offline lookup, US check, Nominatim client
    routing.py              RoutingClient, OSRMClient, OpenRouteServiceClient, fallback
    stations.py             in-memory StationIndex + corridor selection (cKDTree)
    optimizer.py            fuel-stop DP (fuel cost + per-stop penalty)
    planner.py              orchestration + caching (used by both endpoints)
    exceptions.py           domain errors -> HTTP status codes
  management/commands/      build_places, load_places, load_stations
  templates/fuelroute/      map.html (Leaflet)
  serializers.py, views.py, urls.py, models.py
  tests/                    pytest-django suite (routing mocked, no network)
data/
  fuel-prices-for-be-assessment.csv   raw input: NOT committed; place it here to --rebuild
  stations_geocoded.csv               cleaned + deduplicated + geocoded stations
  us_places.csv.gz                    offline geocoding table (from GeoNames)
  neighbor_places.csv.gz              CA/MX border-area places (from GeoNames)
  geocode_overrides.csv               hand-verified coordinates
  nominatim_cache.json                cached Nominatim answers used by the rebuild
```

---

## Data sources and licenses

- **GeoNames** gazetteer (`US.zip`, `CA.zip`, `MX.zip` from <https://download.geonames.org/export/dump/>),
  licensed under [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).
  `data/us_places.csv.gz` and `data/neighbor_places.csv.gz` are derived from it.
- **OpenStreetMap** data via Nominatim (geocoding fallback) and map tiles, © OpenStreetMap
  contributors, [ODbL](https://www.openstreetmap.org/copyright). Nominatim is used within its
  [usage policy](https://operations.osmfoundation.org/policies/nominatim/): at most 1 request per
  second, with an identifying User-Agent and caching.
- **OSRM** demo server (<https://router.project-osrm.org>) for routing.
- **Leaflet** 1.9.4 (BSD-2-Clause), loaded from unpkg with SRI hashes.
