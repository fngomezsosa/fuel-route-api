import pytest
from django.core.cache import cache

from fuelroute.services import geocoding
from fuelroute.services.stations import reset_station_index


@pytest.fixture(autouse=True)
def isolated_state(settings, tmp_path):
    """Fresh in-memory cache, station index and settings for every test."""
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    settings.FUEL_ROUTE = {**settings.FUEL_ROUTE, "NOMINATIM_ENABLED": False, "ORS_API_KEY": "",
                           "ROUTING_PROVIDER": "osrm"}
    cache.clear()
    reset_station_index()
    geocoding._place_tree.cache_clear()
    yield
    cache.clear()
    reset_station_index()
    geocoding._place_tree.cache_clear()
