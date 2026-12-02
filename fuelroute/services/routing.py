"""Routing providers behind a small abstract interface.

`get_routing_client()` returns the configured provider. OSRM (public demo
server, no key) is the default. If `ORS_API_KEY` is set, OpenRouteService is
used as an automatic fallback when OSRM is unreachable (that request then makes
2 external calls instead of 1). Set `ROUTING_PROVIDER=ors` to use ORS only.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass

import requests
from django.conf import settings

from .exceptions import RouteNotFoundError, RoutingServiceError

logger = logging.getLogger(__name__)

METERS_PER_MILE = 1609.344

# One shared session per process: keeps TLS connections alive between requests.
_session = requests.Session()


@dataclass
class Route:
    coordinates: list  # GeoJSON order: [[lon, lat], ...]
    distance_miles: float
    duration_hours: float
    provider: str

    def as_dict(self) -> dict:
        return {
            "coordinates": self.coordinates,
            "distance_miles": self.distance_miles,
            "duration_hours": self.duration_hours,
            "provider": self.provider,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Route":
        return cls(**d)


class RoutingClient(ABC):
    name = "abstract"

    def __init__(self):
        self.timeout = settings.FUEL_ROUTE["HTTP_TIMEOUT_SECONDS"]
        self.calls = 0  # external HTTP calls made by this instance

    @abstractmethod
    def route(self, start: tuple[float, float], end: tuple[float, float]) -> Route:
        """Driving route between two (lat, lon) points."""

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        self.calls += 1
        try:
            return _session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise RoutingServiceError(f"{self.name} routing request failed: {exc.__class__.__name__}.") from exc


class OSRMClient(RoutingClient):
    name = "osrm"

    def __init__(self, base_url: str | None = None):
        super().__init__()
        self.base_url = (base_url or settings.FUEL_ROUTE["OSRM_BASE_URL"]).rstrip("/")

    def route(self, start, end) -> Route:
        url = f"{self.base_url}/route/v1/driving/{start[1]:.6f},{start[0]:.6f};{end[1]:.6f},{end[0]:.6f}"
        resp = self._request("GET", url, params={"overview": "full", "geometries": "geojson"})
        try:
            data = resp.json()
        except ValueError as exc:
            raise RoutingServiceError(f"OSRM returned a non-JSON response (HTTP {resp.status_code}).") from exc
        code = data.get("code")
        if code in {"NoRoute", "NoSegment"}:
            raise RouteNotFoundError("No drivable route found between start and finish.")
        if resp.status_code != 200 or code != "Ok" or not data.get("routes"):
            raise RoutingServiceError(f"OSRM error (HTTP {resp.status_code}, code={code}).")
        r = data["routes"][0]
        return Route(
            coordinates=r["geometry"]["coordinates"],
            distance_miles=r["distance"] / METERS_PER_MILE,
            duration_hours=r["duration"] / 3600.0,
            provider=self.name,
        )


class OpenRouteServiceClient(RoutingClient):
    name = "openrouteservice"

    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        super().__init__()
        self.api_key = api_key or settings.FUEL_ROUTE["ORS_API_KEY"]
        self.base_url = (base_url or settings.FUEL_ROUTE["ORS_BASE_URL"]).rstrip("/")
        if not self.api_key:
            raise RoutingServiceError("OpenRouteService selected but ORS_API_KEY is not set.")

    def route(self, start, end) -> Route:
        resp = self._request(
            "POST",
            f"{self.base_url}/v2/directions/driving-car/geojson",
            json={"coordinates": [[start[1], start[0]], [end[1], end[0]]]},
            headers={"Authorization": self.api_key, "Accept": "application/geo+json"},
        )
        if resp.status_code == 404:
            raise RouteNotFoundError("No drivable route found between start and finish.")
        if resp.status_code != 200:
            raise RoutingServiceError(f"OpenRouteService error (HTTP {resp.status_code}).")
        feature = resp.json()["features"][0]
        summary = feature["properties"]["summary"]
        return Route(
            coordinates=feature["geometry"]["coordinates"],
            distance_miles=summary["distance"] / METERS_PER_MILE,
            duration_hours=summary["duration"] / 3600.0,
            provider=self.name,
        )


class FallbackRoutingClient(RoutingClient):
    """Try providers in order; move on only when one is unavailable."""

    name = "fallback"

    def __init__(self, clients: list[RoutingClient]):
        super().__init__()
        self.clients = clients

    @property
    def calls(self):  # type: ignore[override]
        return sum(c.calls for c in self.clients)

    @calls.setter
    def calls(self, value):
        pass

    def route(self, start, end) -> Route:
        last_exc = None
        for client in self.clients:
            try:
                return client.route(start, end)
            except RoutingServiceError as exc:
                logger.warning("Routing provider %s failed: %s", client.name, exc.message)
                last_exc = exc
        raise last_exc


def get_routing_client() -> RoutingClient:
    cfg = settings.FUEL_ROUTE
    if cfg["ROUTING_PROVIDER"] in {"ors", "openrouteservice"}:
        return OpenRouteServiceClient()
    if cfg["ORS_API_KEY"]:
        return FallbackRoutingClient([OSRMClient(), OpenRouteServiceClient()])
    return OSRMClient()
