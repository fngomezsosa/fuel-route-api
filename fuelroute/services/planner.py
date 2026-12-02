"""Trip planning: the single service used by both the JSON API and the map page.

Per request, in the ideal case:
  resolve start/finish offline (0 external calls)
  -> fetch the route (1 external call, cached by coordinates)
  -> select stations in the corridor (in-memory, vectorized)
  -> run the greedy optimizer
The whole response is also cached by (start, finish), so a repeated request
makes 0 external calls.
"""

from __future__ import annotations

import hashlib
import logging
import time
from urllib.parse import urlencode

import numpy as np
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse

from .geo import densify
from .geocoding import resolve_location
from .optimizer import plan_fuel_stops
from .routing import Route, get_routing_client
from .stations import get_station_index

logger = logging.getLogger(__name__)
CACHE_VERSION = "v2"


def _assumptions() -> dict:
    cfg = settings.FUEL_ROUTE
    return {
        "range_miles": cfg["RANGE_MILES"],
        "mpg": cfg["MPG"],
        "start_tank": "full",
        "start_tank_pricing": "fuel used from the starting tank is charged at the first fuel stop's price",
        "stop_penalty_usd": cfg["STOP_PENALTY_USD"],
        "min_fuel_at_arrival": 0,
        "corridor_miles": cfg["CORRIDOR_MILES"],
        "station_location_precision": "city-level",
    }


def _cache_key(prefix: str, *parts) -> str:
    raw = "|".join(str(p) for p in (CACHE_VERSION, *parts))
    return f"{prefix}:{hashlib.sha256(raw.encode()).hexdigest()}"


def _normalize_query(text: str) -> str:
    return " ".join(text.lower().split())


def get_route(start, finish) -> tuple[Route, int, bool]:
    """Route between two ResolvedLocations. Returns (route, external_calls, cache_hit)."""
    key = _cache_key(
        "route", settings.FUEL_ROUTE["ROUTING_PROVIDER"],
        f"{start.lat:.5f},{start.lon:.5f}", f"{finish.lat:.5f},{finish.lon:.5f}",
    )
    cached = cache.get(key)
    if cached:
        return Route.from_dict(cached), 0, True
    client = get_routing_client()
    try:
        route = client.route((start.lat, start.lon), (finish.lat, finish.lon))
    finally:
        calls = client.calls
    cache.set(key, route.as_dict())
    return route, calls, False


def _price_initial_tank(gallons: float, stops, cands, index) -> dict:
    """Value the fuel used from the starting tank.

    Priced at the first fuel stop. A trip with no stops is priced at the first
    station along the route (nearest to the start, cheapest at that mile), and
    if the corridor has no station at all, at the average price of the dataset.
    """
    gallons = max(0.0, float(gallons))
    if stops:
        price, basis = stops[0].price, "first_fuel_stop"
    elif len(cands):
        price, basis = float(cands.price[0]), "first_station_on_route"
    elif len(index):
        price, basis = float(index.price.mean()), "dataset_average"
    else:
        price, basis = 0.0, "unavailable"
    return {"gallons": gallons, "price_per_gallon": round(price, 3), "cost": gallons * price, "priced_at": basis}


def build_plan(start, finish, route: Route) -> dict:
    """Pure computation: stations + optimal stops for an already fetched route."""
    cfg = settings.FUEL_ROUTE
    coords = np.asarray(route.coordinates, dtype=float)
    lats, lons, miles = densify(coords[:, 1], coords[:, 0], cfg["DENSIFY_STEP_MILES"])
    # Calibrate geometry mileage to the provider's road distance so mile
    # markers add up to the reported route length.
    if miles[-1] > 0:
        miles = miles * (route.distance_miles / miles[-1])
    total_miles = float(miles[-1])

    index = get_station_index()
    cands = index.along_route(lats, lons, miles, cfg["CORRIDOR_MILES"])
    stops = plan_fuel_stops(
        cands.mile_marker, cands.price, total_miles, cfg["RANGE_MILES"], cfg["MPG"], cfg["STOP_PENALTY_USD"]
    )

    fuel_stops = []
    for s in stops:
        i = int(cands.index[s.candidate])
        rec = index.records[i]
        fuel_stops.append({
            "station": rec["name"],
            "opis_id": rec["opis_id"],
            "address": rec["address"],
            "city": rec["city"],
            "state": rec["state"],
            "lat": rec["lat"],
            "lon": rec["lon"],
            "mile_marker": round(s.mile, 1),
            "distance_from_route_miles": round(float(cands.offset_miles[s.candidate]), 1),
            "price_per_gallon": round(float(s.price), 3),
            "gallons": round(float(s.gallons), 2),
            "cost": round(float(s.cost), 2),
        })

    en_route_gallons = float(sum(s.gallons for s in stops))
    en_route_cost = float(sum(s.cost for s in stops))
    initial_tank = _price_initial_tank(route.distance_miles / cfg["MPG"] - en_route_gallons, stops, cands, index)
    penalty_total = cfg["STOP_PENALTY_USD"] * len(stops)
    return {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_hours, 2),
            "provider": route.provider,
            "geometry": {"type": "LineString", "coordinates": route.coordinates},
        },
        "fuel_stops": fuel_stops,
        # Whole trip: distance / mpg gallons, starting tank included.
        "total_gallons": round(en_route_gallons + initial_tank["gallons"], 2),
        "total_fuel_cost": round(en_route_cost + initial_tank["cost"], 2),
        # Only what is bought at the fuel stops.
        "en_route_gallons": round(en_route_gallons, 2),
        "en_route_fuel_cost": round(en_route_cost, 2),
        "initial_tank": {**initial_tank, "gallons": round(initial_tank["gallons"], 2),
                         "cost": round(initial_tank["cost"], 2)},
        "optimization": {
            "objective": "en_route_fuel_cost + stop_penalty_usd * number_of_stops",
            "stop_penalty_usd": cfg["STOP_PENALTY_USD"],
            "number_of_stops": len(stops),
            "objective_usd": round(en_route_cost + penalty_total, 2),
        },
        "stations_considered": len(cands),
        "assumptions": _assumptions(),
    }


def plan_trip(start_text: str, finish_text: str) -> dict:
    """Full pipeline with caching. Raises FuelRouteError subclasses on failure."""
    t0 = time.perf_counter()
    cfg = settings.FUEL_ROUTE
    plan_key = _cache_key(
        "plan", _normalize_query(start_text), _normalize_query(finish_text),
        cfg["RANGE_MILES"], cfg["MPG"], cfg["CORRIDOR_MILES"], cfg["STOP_PENALTY_USD"], cfg["ROUTING_PROVIDER"],
    )
    plan = cache.get(plan_key)
    external_calls, cache_status = 0, "hit"

    if plan is None:
        start = resolve_location(start_text, "start")
        finish = resolve_location(finish_text, "finish")
        route, route_calls, route_hit = get_route(start, finish)
        external_calls = start.external_calls + finish.external_calls + route_calls
        cache_status = "route_hit" if route_hit else "miss"
        plan = build_plan(start, finish, route)
        cache.set(plan_key, plan)

    map_url = reverse("route-map") + "?" + urlencode({"start": start_text, "finish": finish_text})
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    logger.info("plan %r -> %r: cache=%s external_calls=%d %.1fms",
                start_text, finish_text, cache_status, external_calls, elapsed_ms)
    return {
        **plan,
        "map_url": map_url,
        "meta": {"cache": cache_status, "external_api_calls": external_calls, "elapsed_ms": elapsed_ms},
    }
