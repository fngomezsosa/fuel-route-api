"""Endpoint tests with the routing provider mocked (no network)."""

from decimal import Decimal
from unittest import mock

import numpy as np
import pytest
from rest_framework.test import APIClient

from fuelroute.models import FuelStation, Place
from fuelroute.services.exceptions import RoutingServiceError
from fuelroute.services.routing import Route, RoutingClient

# A straight east-west "highway" along latitude 39 from Denver-ish (-105) to
# Kansas City-ish (-94.6): ~560 miles, so exactly one purchase is required.
START = (39.0, -105.0)
FINISH = (39.0, -94.6)


class FakeRoutingClient(RoutingClient):
    name = "fake"

    def __init__(self, distance_scale=1.0):
        self.calls = 0
        self.timeout = 1
        self.distance_scale = distance_scale

    def route(self, start, end):
        self.calls += 1
        lons = np.linspace(start[1], end[1], 200)
        lats = np.linspace(start[0], end[0], 200)
        from fuelroute.services.geo import cumulative_miles

        dist = float(cumulative_miles(lats, lons)[-1]) * self.distance_scale
        return Route([[float(x), float(y)] for x, y in zip(lons, lats)], dist, dist / 60, self.name)


@pytest.fixture
def data(db):
    Place.objects.bulk_create([
        Place(key="DENVER", state="CO", name="Denver", lat=START[0], lon=START[1], population=700_000),
        Place(key="KANSASCITY", state="MO", name="Kansas City", lat=FINISH[0], lon=FINISH[1], population=500_000),
        Place(key="HAYS", state="KS", name="Hays", lat=39.0, lon=-99.3, population=20_000),
    ])

    def st(opis_id, name, lon, price, lat=39.0):
        return FuelStation(opis_id=opis_id, name=name, address="I-70", city=name, state="KS",
                           price=Decimal(price), lat=lat, lon=lon, geo_source="geonames")

    FuelStation.objects.bulk_create([
        st(1, "Expensive Early", -102.0, "3.900"),
        st(2, "Cheap Middle", -99.0, "2.900"),
        st(3, "Pricey Late", -96.0, "3.500"),
        st(4, "Cheaper But Far Off Route", -99.0, "1.000", lat=40.0),  # ~69 miles north
    ])


@pytest.fixture
def fake_router():
    client = FakeRoutingClient()
    with mock.patch("fuelroute.services.planner.get_routing_client", return_value=client):
        yield client


@pytest.fixture
def api():
    return APIClient()


def test_post_returns_route_stops_and_cost(data, fake_router, api):
    resp = api.post("/api/route/", {"start": "Denver, CO", "finish": "Kansas City, MO"}, format="json")
    assert resp.status_code == 200, resp.content
    body = resp.json()

    assert body["route"]["geometry"]["type"] == "LineString"
    assert len(body["route"]["geometry"]["coordinates"]) == 200
    distance = body["route"]["distance_miles"]
    assert 550 < distance < 570

    # One stop, at the cheapest station in the corridor, buying just enough.
    (stop,) = body["fuel_stops"]
    assert stop["station"] == "Cheap Middle"
    assert stop["price_per_gallon"] == 2.9
    bought = (distance - 500) / 10
    assert stop["gallons"] == pytest.approx(bought, abs=0.02)
    assert body["en_route_gallons"] == pytest.approx(bought, abs=0.02)
    assert body["en_route_fuel_cost"] == pytest.approx(bought * 2.9, abs=0.05)

    # The whole trip's fuel (distance / mpg) is costed: the 50-gallon starting
    # tank is charged at the first stop's price.
    assert body["initial_tank"] == {"gallons": 50.0, "price_per_gallon": 2.9, "cost": 145.0,
                                    "priced_at": "first_fuel_stop"}
    assert body["total_gallons"] == pytest.approx(distance / 10, abs=0.02)
    assert body["total_fuel_cost"] == pytest.approx(distance / 10 * 2.9, abs=0.05)
    assert body["optimization"]["number_of_stops"] == 1
    assert body["optimization"]["stop_penalty_usd"] == 15
    assert body["optimization"]["objective_usd"] == pytest.approx(body["en_route_fuel_cost"] + 15, abs=0.01)
    assert set(stop) >= {"station", "city", "state", "lat", "lon", "mile_marker", "price_per_gallon", "gallons", "cost"}

    assert body["assumptions"]["range_miles"] == 500
    assert body["assumptions"]["mpg"] == 10
    assert body["assumptions"]["start_tank"] == "full"
    assert body["assumptions"]["stop_penalty_usd"] == 15
    assert body["map_url"].startswith("/api/route/map/?start=Denver")
    assert body["meta"] == {**body["meta"], "cache": "miss", "external_api_calls": 1}
    assert fake_router.calls == 1


def test_get_with_query_params_works_and_second_call_is_cached(data, fake_router, api):
    params = {"start": "Denver, CO", "finish": "Kansas City, MO"}
    first = api.get("/api/route/", params).json()
    second = api.get("/api/route/", params).json()
    assert first["fuel_stops"] == second["fuel_stops"]
    assert second["meta"]["cache"] == "hit"
    assert second["meta"]["external_api_calls"] == 0
    assert fake_router.calls == 1  # routing provider hit only once


def test_route_cache_is_shared_between_equivalent_inputs(data, fake_router, api):
    api.get("/api/route/", {"start": "Denver, CO", "finish": "Kansas City, MO"})
    body = api.get("/api/route/", {"start": "39.0,-105.0", "finish": "Kansas City, MO"}).json()
    assert body["meta"] == {**body["meta"], "cache": "route_hit", "external_api_calls": 0}
    assert fake_router.calls == 1


def test_short_trip_has_no_stops_but_still_costs_its_fuel(data, fake_router, api):
    body = api.get("/api/route/", {"start": "Denver, CO", "finish": "Hays, KS"}).json()
    assert body["fuel_stops"] == []
    assert body["en_route_fuel_cost"] == 0
    # No stop to price the starting tank: use the first station along the route
    # ("Expensive Early", $3.90; "Cheap Middle" lies past Hays, outside the corridor).
    gallons = body["route"]["distance_miles"] / 10
    assert body["initial_tank"]["priced_at"] == "first_station_on_route"
    assert body["initial_tank"]["price_per_gallon"] == 3.9
    assert body["total_gallons"] == pytest.approx(gallons, abs=0.01)
    assert body["total_fuel_cost"] == pytest.approx(gallons * 3.9, abs=0.05)


def test_stop_penalty_is_configurable_and_part_of_the_cache_key(data, fake_router, api, settings):
    params = {"start": "Denver, CO", "finish": "Kansas City, MO"}
    assert api.get("/api/route/", params).json()["optimization"]["stop_penalty_usd"] == 15
    settings.FUEL_ROUTE = {**settings.FUEL_ROUTE, "STOP_PENALTY_USD": 0.0}
    body = api.get("/api/route/", params).json()
    assert body["optimization"]["stop_penalty_usd"] == 0
    assert body["meta"]["cache"] == "route_hit"  # new plan, same route


@pytest.mark.parametrize(
    ("payload", "field"),
    [({"finish": "Kansas City, MO"}, "start"), ({"start": "Denver, CO"}, "finish"), ({}, "start")],
)
def test_missing_fields_are_400(data, fake_router, api, payload, field):
    resp = api.post("/api/route/", payload, format="json")
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_request"
    assert field in resp.json()["detail"]
    assert fake_router.calls == 0


def test_location_outside_us_is_400(data, fake_router, api):
    resp = api.post("/api/route/", {"start": "Denver, CO", "finish": "48.8566,2.3522"}, format="json")
    assert resp.status_code == 400
    assert resp.json() == {
        "error": "invalid_location",
        "detail": "'finish' (48.8566, 2.3522) is not inside the United States.",
        "field": "finish",
    }
    assert fake_router.calls == 0


def test_unresolvable_city_is_400(data, fake_router, api):
    resp = api.get("/api/route/", {"start": "Nowhere Town, KS", "finish": "Denver, CO"})
    assert resp.status_code == 400
    assert resp.json()["field"] == "start"


def test_gap_longer_than_range_is_422(data, api):
    # Leave only the station that is far off the corridor: ~560 miles with no fuel.
    FuelStation.objects.exclude(name="Cheaper But Far Off Route").delete()
    with mock.patch("fuelroute.services.planner.get_routing_client", return_value=FakeRoutingClient()):
        resp = api.get("/api/route/", {"start": "Denver, CO", "finish": "Kansas City, MO"})
    assert resp.status_code == 422
    assert resp.json()["error"] == "no_fuel_coverage"
    assert "gap" in resp.json()["detail"]


def test_routing_provider_failure_is_502(data, api):
    failing = mock.Mock(calls=1)
    failing.route.side_effect = RoutingServiceError("osrm routing request failed: Timeout.")
    with mock.patch("fuelroute.services.planner.get_routing_client", return_value=failing):
        resp = api.get("/api/route/", {"start": "Denver, CO", "finish": "Kansas City, MO"})
    assert resp.status_code == 502
    assert resp.json()["error"] == "routing_unavailable"


def test_map_page_renders_leaflet_with_route_data(data, fake_router, api):
    resp = api.get("/api/route/map/", {"start": "Denver, CO", "finish": "Kansas City, MO"})
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "leaflet@1.9.4" in html
    assert 'id="map-data"' in html
    assert "Cheap Middle" in html


def test_map_page_shows_errors(data, fake_router, api):
    resp = api.get("/api/route/map/", {"start": "Denver, CO", "finish": "48.8566,2.3522"})
    assert resp.status_code == 400
    assert "not inside the United States" in resp.content.decode()


def test_map_page_sends_a_referrer_policy_that_osm_tiles_accept(data, fake_router, api):
    """OSM tile servers answer "403 Access blocked" when no Referer is sent.

    Django's default policy ("same-origin") drops the Referer on cross-origin
    tile requests; the map must send at least the page origin.
    """
    resp = api.get("/api/route/map/", {"start": "Denver, CO", "finish": "Kansas City, MO"})
    assert resp.status_code == 200
    assert resp["Referrer-Policy"] == "strict-origin-when-cross-origin"
    html = resp.content.decode()
    assert '<meta name="referrer" content="strict-origin-when-cross-origin">' in html
    assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in html
    assert "OpenStreetMap</a> contributors" in html  # attribution stays visible


def test_map_error_page_also_sends_the_referrer_policy(data, fake_router, api):
    resp = api.get("/api/route/map/", {"start": "Denver, CO", "finish": "48.8566,2.3522"})
    assert resp.status_code == 400
    assert resp["Referrer-Policy"] == "strict-origin-when-cross-origin"
