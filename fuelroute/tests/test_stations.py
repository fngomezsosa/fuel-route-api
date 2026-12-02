import numpy as np
import pytest

from fuelroute.services.geo import densify, haversine_miles
from fuelroute.services.stations import StationIndex

MILES_PER_DEG_LAT = 69.09  # at this latitude, good enough for building fixtures


def station(name, lat, lon, price=3.0):
    return {"id": hash(name), "opis_id": 1, "name": name, "address": "", "city": name, "state": "KS",
            "price": price, "lat": lat, "lon": lon}


@pytest.fixture
def straight_route():
    """An east-west route along latitude 39 from lon -101 to -95 (~320 miles)."""
    return densify(np.array([39.0, 39.0]), np.array([-101.0, -95.0]), step_miles=1.0)


def test_corridor_keeps_near_and_drops_far(straight_route):
    lats, lons, miles = straight_route
    index = StationIndex([
        station("on_route", 39.0, -100.0),
        station("5_north", 39.0 + 5 / MILES_PER_DEG_LAT, -98.0),
        station("9_south", 39.0 - 9 / MILES_PER_DEG_LAT, -97.0),
        station("15_north", 39.0 + 15 / MILES_PER_DEG_LAT, -98.0),
        station("past_the_end", 39.0, -94.5),  # ~27 miles beyond the finish
        station("far_away", 45.0, -120.0),
    ])
    c = index.along_route(lats, lons, miles, corridor_miles=10)
    names = [index.records[i]["name"] for i in c.index]
    assert names == ["on_route", "5_north", "9_south"]
    # Offsets are measured to the nearest densified point (1-mile step), so they
    # can be off by up to half a step.
    np.testing.assert_allclose(c.offset_miles, [0, 5, 9], atol=0.5)


def test_mile_marker_is_distance_along_route(straight_route):
    lats, lons, miles = straight_route
    index = StationIndex([station("a", 39.02, -99.0), station("b", 39.0, -101.0)])
    c = index.along_route(lats, lons, miles, corridor_miles=10)
    by_name = {index.records[i]["name"]: m for i, m in zip(c.index, c.mile_marker)}
    assert by_name["b"] == pytest.approx(0.0)
    assert by_name["a"] == pytest.approx(haversine_miles(39.0, -101.0, 39.0, -99.0), abs=1.0)


def test_results_sorted_by_mile_then_price(straight_route):
    lats, lons, miles = straight_route
    index = StationIndex([
        station("late", 39.0, -96.0, 2.5),
        station("early_expensive", 39.0, -100.0, 3.5),
        station("early_cheap", 39.0, -100.0, 3.1),
    ])
    c = index.along_route(lats, lons, miles, corridor_miles=10)
    assert [index.records[i]["name"] for i in c.index] == ["early_cheap", "early_expensive", "late"]
    assert list(c.price) == [3.1, 3.5, 2.5]


def test_empty_index_and_no_matches(straight_route):
    lats, lons, miles = straight_route
    assert len(StationIndex([]).along_route(lats, lons, miles, 10)) == 0
    assert len(StationIndex([station("x", 30.0, -80.0)]).along_route(lats, lons, miles, 10)) == 0
