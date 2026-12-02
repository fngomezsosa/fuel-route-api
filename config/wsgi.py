"""WSGI config for the fuel-route-api project."""

import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_wsgi_application()

# Warm the in-memory indexes (stations, places KD-tree) at worker start so the
# first request does not pay for building them. Failure here (e.g. DB not
# migrated yet) is not fatal.
try:
    from fuelroute.services.geocoding import is_in_us
    from fuelroute.services.stations import get_station_index

    get_station_index()
    is_in_us(39.8, -98.6)
except Exception as exc:  # pragma: no cover
    logging.getLogger("fuelroute").warning("Station index warm-up skipped: %s", exc)
