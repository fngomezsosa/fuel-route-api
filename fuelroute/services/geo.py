"""Pure geographic helpers (no Django, no I/O)."""

from __future__ import annotations

import re
import unicodedata

import numpy as np

EARTH_RADIUS_MILES = 3958.7613

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_NAME_TO_CODE = {name.upper(): code for code, name in US_STATES.items()}

# Rough bounding boxes (lat_min, lat_max, lon_min, lon_max) for a cheap
# first-pass "is this in the US?" check. A nearest-place check follows.
US_BOXES = (
    (24.3, 49.5, -125.0, -66.8),  # contiguous US
    (51.0, 71.6, -179.9, -129.9),  # Alaska
    (18.8, 22.3, -160.5, -154.7),  # Hawaii
)

_ABBREVIATIONS = {
    "ST": "SAINT", "STE": "SAINTE", "FT": "FORT", "MT": "MOUNT", "PT": "PORT",
}
_DIRECTIONS = {"N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST"}


def normalize_place_name(name: str) -> str:
    """Normalize a city name into a lookup key.

    Upper-cases, drops punctuation, expands leading abbreviations
    ("St." -> "SAINT", "Ft" -> "FORT", "S Coffeyville" -> "SOUTHCOFFEYVILLE")
    and finally removes all spaces, so "Mc Lean"/"McLean" and
    "Brook Park"/"Brookpark" produce the same key.
    """
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    s = s.upper().replace("&", " AND ")
    s = re.sub(r"[.'`’]", "", s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    tokens = s.split()
    if not tokens:
        return ""
    if tokens[0] in _ABBREVIATIONS:
        tokens[0] = _ABBREVIATIONS[tokens[0]]
    elif tokens[0] in _DIRECTIONS and len(tokens) > 1:
        tokens[0] = _DIRECTIONS[tokens[0]]
    return "".join(tokens)


def in_us_bounding_boxes(lat: float, lon: float) -> bool:
    return any(a <= lat <= b and c <= lon <= d for a, b, c, d in US_BOXES)


def haversine_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles. Works on scalars or numpy arrays."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def to_unit_xyz(lat, lon) -> np.ndarray:
    """Project lat/lon (degrees) onto the unit sphere as (N, 3) xyz vectors.

    Euclidean (chord) distance between these vectors is a monotonic function of
    great-circle distance, so a KD-tree over them answers "within N miles"
    queries exactly, with no projection distortion over long routes.
    """
    lat = np.radians(np.asarray(lat, dtype=float))
    lon = np.radians(np.asarray(lon, dtype=float))
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    """Convert a great-circle distance in miles to a unit-sphere chord length."""
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def cumulative_miles(lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Cumulative along-path distance (miles) for each vertex of a polyline."""
    if len(lats) < 2:
        return np.zeros(len(lats))
    seg = haversine_miles(lats[:-1], lons[:-1], lats[1:], lons[1:])
    return np.concatenate(([0.0], np.cumsum(seg)))


def densify(lats: np.ndarray, lons: np.ndarray, step_miles: float = 1.0):
    """Resample a polyline to (roughly) one point every `step_miles`.

    Returns (lats, lons, miles) where `miles` is the cumulative distance of
    each resampled point. The original first and last points are preserved.
    Linear interpolation in lat/lon is accurate at a ~1 mile step.
    """
    lats = np.asarray(lats, dtype=float)
    lons = np.asarray(lons, dtype=float)
    cum = cumulative_miles(lats, lons)
    total = float(cum[-1]) if len(cum) else 0.0
    if total == 0.0:
        return lats[:1], lons[:1], np.zeros(1)
    targets = np.arange(0.0, total, step_miles)
    targets = np.append(targets, total)
    # np.interp needs strictly increasing x; drop zero-length segments.
    keep = np.concatenate(([True], np.diff(cum) > 0))
    cum_k, lat_k, lon_k = cum[keep], lats[keep], lons[keep]
    return np.interp(targets, cum_k, lat_k), np.interp(targets, cum_k, lon_k), targets
