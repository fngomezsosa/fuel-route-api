import numpy as np
import pytest

from fuelroute.services.geo import (
    EARTH_RADIUS_MILES,
    densify,
    haversine_miles,
    miles_to_chord,
    normalize_place_name,
    to_unit_xyz,
)


class TestHaversine:
    def test_same_point_is_zero(self):
        assert haversine_miles(40.0, -100.0, 40.0, -100.0) == pytest.approx(0.0)

    def test_new_york_to_los_angeles(self):
        # Reference great-circle distance is ~2,445 miles.
        d = haversine_miles(40.7128, -74.0060, 34.0522, -118.2437)
        assert d == pytest.approx(2445, abs=5)

    def test_one_degree_of_latitude(self):
        assert haversine_miles(0, 0, 1, 0) == pytest.approx(2 * np.pi * EARTH_RADIUS_MILES / 360, rel=1e-9)

    def test_is_symmetric_and_vectorized(self):
        lat1 = np.array([30.0, 35.0, 40.0])
        lon1 = np.array([-90.0, -95.0, -100.0])
        d1 = haversine_miles(lat1, lon1, 41.0, -101.0)
        d2 = haversine_miles(41.0, -101.0, lat1, lon1)
        assert d1.shape == (3,)
        np.testing.assert_allclose(d1, d2)


def test_unit_sphere_chord_matches_haversine():
    a = to_unit_xyz([39.0], [-104.9])[0]
    b = to_unit_xyz([39.1], [-105.0])[0]
    chord = np.linalg.norm(a - b)
    miles = haversine_miles(39.0, -104.9, 39.1, -105.0)
    assert chord == pytest.approx(miles_to_chord(miles), rel=1e-9)


def test_densify_spacing_and_endpoints():
    lats = np.array([40.0, 40.0])
    lons = np.array([-100.0, -99.0])  # ~53 miles at this latitude
    d_lat, d_lon, miles = densify(lats, lons, step_miles=1.0)
    total = haversine_miles(40.0, -100.0, 40.0, -99.0)
    assert miles[-1] == pytest.approx(total)
    assert (d_lat[0], d_lon[0]) == (40.0, -100.0)
    assert d_lon[-1] == pytest.approx(-99.0)
    assert np.all(np.diff(miles)[:-1] == pytest.approx(1.0))
    assert len(miles) == int(np.ceil(total)) + 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("St. Louis", "SAINTLOUIS"),
        ("Saint Louis", "SAINTLOUIS"),
        ("Mc Lean", "MCLEAN"),
        ("McLean", "MCLEAN"),
        ("Ft Worth", "FORTWORTH"),
        ("S Coffeyville", "SOUTHCOFFEYVILLE"),
        ("Brook Park", "BROOKPARK"),
        ("Española", "ESPANOLA"),
        ("  new   york ", "NEWYORK"),
    ],
)
def test_normalize_place_name(raw, expected):
    assert normalize_place_name(raw) == expected
