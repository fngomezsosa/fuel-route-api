"""In-memory station index and route-corridor selection.

All ~6.7k stations are loaded from the database once per process into numpy
arrays. Selecting stations along a route is fully vectorized:

1. bounding-box mask over all stations (one numpy expression),
2. a cKDTree built over the densified route points (unit-sphere xyz),
   queried with the remaining stations to get, for each one, the nearest
   route point and its distance,
3. keep stations within the corridor; their mile marker is the cumulative
   mileage of that nearest route point.

No Python loop ever iterates over the full station list during a request.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .geo import EARTH_RADIUS_MILES, miles_to_chord, to_unit_xyz

MILES_PER_DEGREE_LAT = 69.0


@dataclass
class Candidates:
    """Stations near a route, sorted by mile marker (then price)."""

    index: np.ndarray  # positions into StationIndex arrays
    mile_marker: np.ndarray
    offset_miles: np.ndarray  # straight-line distance from the route
    price: np.ndarray

    def __len__(self) -> int:
        return len(self.index)


class StationIndex:
    def __init__(self, records: list[dict]):
        self.records = records
        self.lat = np.array([r["lat"] for r in records], dtype=float)
        self.lon = np.array([r["lon"] for r in records], dtype=float)
        self.price = np.array([float(r["price"]) for r in records], dtype=float)
        self.xyz = to_unit_xyz(self.lat, self.lon) if records else np.empty((0, 3))

    @classmethod
    def from_db(cls) -> "StationIndex":
        from fuelroute.models import FuelStation

        fields = ("id", "opis_id", "name", "address", "city", "state", "price", "lat", "lon")
        return cls(list(FuelStation.objects.order_by("id").values(*fields)))

    def __len__(self) -> int:
        return len(self.records)

    def along_route(
        self, route_lat: np.ndarray, route_lon: np.ndarray, route_miles: np.ndarray, corridor_miles: float
    ) -> Candidates:
        empty = Candidates(*(np.empty(0, dtype=t) for t in (int, float, float, float)))
        if len(self) == 0 or len(route_lat) == 0:
            return empty

        # 1) Cheap bounding-box prefilter (degrees, padded by the corridor).
        pad_lat = corridor_miles / MILES_PER_DEGREE_LAT
        max_abs_lat = min(float(np.max(np.abs(route_lat))) + pad_lat, 89.0)
        pad_lon = corridor_miles / (MILES_PER_DEGREE_LAT * np.cos(np.radians(max_abs_lat)))
        mask = (
            (self.lat >= route_lat.min() - pad_lat) & (self.lat <= route_lat.max() + pad_lat)
            & (self.lon >= route_lon.min() - pad_lon) & (self.lon <= route_lon.max() + pad_lon)
        )
        idx = np.nonzero(mask)[0]
        if len(idx) == 0:
            return empty

        # 2) Nearest densified route point for each remaining station.
        tree = cKDTree(to_unit_xyz(route_lat, route_lon))
        chord, nearest = tree.query(self.xyz[idx], distance_upper_bound=miles_to_chord(corridor_miles))
        within = np.isfinite(chord)
        idx, chord, nearest = idx[within], chord[within], nearest[within]

        # 3) Mile markers + exact great-circle offset from the route.
        offset = 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2.0, 0.0, 1.0))
        mile = route_miles[nearest]
        price = self.price[idx]
        order = np.lexsort((price, mile))
        return Candidates(idx[order], mile[order], offset[order], price[order])


_index: StationIndex | None = None
_lock = threading.Lock()


def get_station_index() -> StationIndex:
    """Process-wide station index, built from the DB on first use."""
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = StationIndex.from_db()
    return _index


def reset_station_index() -> None:
    global _index
    with _lock:
        _index = None
