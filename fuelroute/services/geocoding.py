"""Resolve user/CSV locations to coordinates.

Resolution order (cheapest first):
1. "lat,lon" literals            -> no lookup at all
2. "City, ST" in the offline     -> one indexed SQLite query (GeoNames data)
   places table
3. Nominatim (OpenStreetMap)     -> one HTTP call, cached, rate limited to 1 req/s
"""

from __future__ import annotations

import csv
import gzip
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import requests
from django.conf import settings
from django.core.cache import cache
from scipy.spatial import cKDTree

from .exceptions import LocationError
from .geo import (
    STATE_NAME_TO_CODE,
    US_STATES,
    in_us_bounding_boxes,
    miles_to_chord,
    normalize_place_name,
    to_unit_xyz,
)

logger = logging.getLogger(__name__)

_COORDS_RE = re.compile(r"^\s*(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
_COUNTRY_SUFFIXES = {"US", "USA", "U S", "U S A", "UNITED STATES", "UNITED STATES OF AMERICA"}
# A point farther than this from any known US populated place is treated as
# "not in the US" (e.g. the ocean, or deep inside Canada/Mexico).
MAX_MILES_FROM_US_PLACE = 40.0


@dataclass(frozen=True)
class ResolvedLocation:
    lat: float
    lon: float
    label: str
    source: str  # "coordinates" | "offline" | "nominatim"
    external_calls: int = 0

    def as_dict(self) -> dict:
        return {"query_label": self.label, "lat": round(self.lat, 6), "lon": round(self.lon, 6), "source": self.source}


# --- Offline lookup ---------------------------------------------------------


def lookup_place(city: str, state: str):
    """Return the best offline match for (city, state) or None.

    Primary names win over alternate-name aliases; ties go to the most
    populated place (GeoNames often has several same-named places per state).
    """
    from fuelroute.models import Place  # local import: keeps this module importable without apps ready

    key = normalize_place_name(city)
    if not key:
        return None
    return (
        Place.objects.filter(key=key, state=state.upper())
        .order_by("is_alias", "-population")
        .values("name", "state", "lat", "lon")
        .first()
    )


def _load_neighbor_places() -> np.ndarray:
    path = settings.FUEL_ROUTE["NEIGHBOR_PLACES_FILE"]
    if not Path(path).exists():
        return np.empty((0, 2))
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        return np.array([(float(r["lat"]), float(r["lon"])) for r in csv.DictReader(fh)], dtype=float).reshape(-1, 2)


@lru_cache(maxsize=1)
def _place_tree():
    """KD-tree over US places + Canadian/Mexican border-area places.

    Returns (tree, is_us) or None when the places table is empty.
    """
    from fuelroute.models import Place

    us = np.array(list(Place.objects.filter(is_alias=False).values_list("lat", "lon")), dtype=float).reshape(-1, 2)
    if len(us) == 0:
        return None
    foreign = _load_neighbor_places()
    coords = np.vstack((us, foreign))
    is_us = np.concatenate((np.ones(len(us), bool), np.zeros(len(foreign), bool)))
    return cKDTree(to_unit_xyz(coords[:, 0], coords[:, 1])), is_us


def is_in_us(lat: float, lon: float) -> bool:
    """Bounding-box check, then nearest-populated-place classification.

    The point counts as US only if its nearest known populated place (among US,
    Canadian and Mexican places) is a US one and lies within
    MAX_MILES_FROM_US_PLACE. Accuracy near the borders is a few miles.
    """
    if not in_us_bounding_boxes(lat, lon):
        return False
    loaded = _place_tree()
    if loaded is None:  # places table not loaded: fall back to the bounding boxes only
        return True
    tree, is_us = loaded
    dist, idx = tree.query(
        to_unit_xyz([lat], [lon])[0], distance_upper_bound=miles_to_chord(MAX_MILES_FROM_US_PLACE)
    )
    return bool(np.isfinite(dist) and is_us[idx])


def parse_city_state(text: str):
    """Split "City, ST" / "City, State, USA" into (city, state_code) or None."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if parts and " ".join(re.sub(r"[^A-Z]", " ", parts[-1].upper()).split()) in _COUNTRY_SUFFIXES:
        parts = parts[:-1]
    if len(parts) < 2:
        return None
    state_raw = parts[-1].upper().strip(". ")
    # Tolerate a trailing ZIP code: "Dallas, TX 75201".
    state_raw = re.sub(r"\s+\d{5}(-\d{4})?$", "", state_raw)
    state = state_raw if state_raw in US_STATES else STATE_NAME_TO_CODE.get(state_raw)
    if not state:
        return None
    return ", ".join(parts[:-1]), state


# --- Nominatim --------------------------------------------------------------


class JsonDiskCache:
    """Tiny get/set cache persisted to a JSON file (used by offline batch jobs)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value, timeout=None):
        self._data[key] = value
        self.path.write_text(json.dumps(self._data, indent=1, sort_keys=True))


class NominatimClient:
    """Nominatim search client: US-only, cached, max 1 request per second."""

    _lock = threading.Lock()
    _last_call = 0.0
    MISS = "__miss__"

    def __init__(self, cache_backend=None):
        cfg = settings.FUEL_ROUTE
        self.url = cfg["NOMINATIM_URL"]
        self.user_agent = cfg["NOMINATIM_USER_AGENT"]
        self.timeout = cfg["HTTP_TIMEOUT_SECONDS"]
        self.cache = cache_backend if cache_backend is not None else cache
        self.calls = 0  # external HTTP calls made by this instance

    def search(self, query: str):
        """Return {"lat", "lon", "label"} or None. Raises requests errors on failure."""
        key = "nominatim:" + normalize_place_name(query)[:200]
        cached = self.cache.get(key)
        if cached is not None:
            return None if cached == self.MISS else cached

        with NominatimClient._lock:
            wait = 1.0 - (time.monotonic() - NominatimClient._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                resp = requests.get(
                    self.url,
                    params={"q": query, "format": "jsonv2", "countrycodes": "us", "limit": 1},
                    headers={"User-Agent": self.user_agent},
                    timeout=self.timeout,
                )
            finally:
                NominatimClient._last_call = time.monotonic()
                self.calls += 1
        resp.raise_for_status()
        hits = resp.json()
        result = (
            {"lat": float(hits[0]["lat"]), "lon": float(hits[0]["lon"]), "label": hits[0].get("display_name", query)}
            if hits else None
        )
        self.cache.set(key, result if result else self.MISS)
        return result


# --- Public entry point -----------------------------------------------------


def resolve_location(text: str, field: str = "location") -> ResolvedLocation:
    """Resolve a user-supplied location string. Raises LocationError (HTTP 400)."""
    text = (text or "").strip()
    if not text:
        raise LocationError(f"'{field}' is required.", field=field)

    m = _COORDS_RE.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise LocationError(f"'{field}' has out-of-range coordinates; expected 'lat,lon'.", field=field)
        if not is_in_us(lat, lon):
            raise LocationError(f"'{field}' ({lat}, {lon}) is not inside the United States.", field=field)
        return ResolvedLocation(lat, lon, f"{lat:.5f},{lon:.5f}", "coordinates")

    parsed = parse_city_state(text)
    if parsed:
        hit = lookup_place(*parsed)
        if hit:
            return ResolvedLocation(hit["lat"], hit["lon"], f"{hit['name']}, {hit['state']}", "offline")

    if not settings.FUEL_ROUTE["NOMINATIM_ENABLED"]:
        raise LocationError(
            f"Could not resolve '{field}' = '{text}'. Use 'City, ST' (e.g. 'Dallas, TX') or 'lat,lon'.",
            field=field,
        )

    client = NominatimClient()
    try:
        hit = client.search(text)
    except requests.RequestException as exc:
        logger.warning("Nominatim lookup failed for %r: %s", text, exc)
        raise LocationError(
            f"Could not resolve '{field}' = '{text}' (geocoder unavailable). Use 'City, ST' or 'lat,lon'.",
            field=field,
        ) from exc
    if not hit:
        raise LocationError(f"Could not find '{field}' = '{text}' in the United States.", field=field)
    if not in_us_bounding_boxes(hit["lat"], hit["lon"]):
        raise LocationError(f"'{field}' = '{text}' is not inside the United States.", field=field)
    return ResolvedLocation(hit["lat"], hit["lon"], hit["label"], "nominatim", external_calls=client.calls)
