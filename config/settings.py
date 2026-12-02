"""
Django settings for the fuel-route-api project.

All tunables are read from environment variables (optionally from a `.env`
file in the project root). See `.env.example` for the full list.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value not in (None, "") else default


# --- Core -------------------------------------------------------------------

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [
    h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0").split(",") if h.strip()
]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "rest_framework",
    "fuelroute",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.middleware.common.CommonMiddleware",
]

# Django's default ("same-origin") strips the Referer header on cross-origin
# requests. OpenStreetMap's tile servers require it and answer 403
# ("Access blocked") without it, so send the origin only on cross-origin requests.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
    }
}

# File-based cache so cached routes survive restarts and are shared between
# worker processes. Switch to Redis/Memcached in production via env vars.
CACHES = {
    "default": {
        "BACKEND": os.environ.get("CACHE_BACKEND", "django.core.cache.backends.filebased.FileBasedCache"),
        "LOCATION": os.environ.get("CACHE_LOCATION", str(BASE_DIR / ".cache" / "django")),
        "TIMEOUT": int(os.environ.get("CACHE_TIMEOUT_SECONDS", 60 * 60 * 24 * 7)),
        "OPTIONS": {"MAX_ENTRIES": 5000},
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"fuelroute": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")}},
}

# --- Fuel route settings ----------------------------------------------------

FUEL_ROUTE = {
    # Vehicle / trip assumptions.
    "RANGE_MILES": env_float("VEHICLE_RANGE_MILES", 500.0),
    "MPG": env_float("VEHICLE_MPG", 10.0),
    # Fixed cost (USD) charged by the optimizer for every fuel stop: it stands
    # for the time and hassle of stopping and trades off against fuel savings.
    "STOP_PENALTY_USD": max(0.0, env_float("STOP_PENALTY_USD", 15.0)),
    # Max distance between a station and the route to be considered.
    "CORRIDOR_MILES": env_float("CORRIDOR_MILES", 10.0),
    # Spacing used to densify the route polyline.
    "DENSIFY_STEP_MILES": env_float("DENSIFY_STEP_MILES", 1.0),
    # Routing provider: "osrm" (default, no key) or "ors" (OpenRouteService).
    "ROUTING_PROVIDER": os.environ.get("ROUTING_PROVIDER", "osrm").strip().lower(),
    "OSRM_BASE_URL": os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org"),
    "ORS_BASE_URL": os.environ.get("ORS_BASE_URL", "https://api.openrouteservice.org"),
    "ORS_API_KEY": os.environ.get("ORS_API_KEY", ""),
    "HTTP_TIMEOUT_SECONDS": env_float("HTTP_TIMEOUT_SECONDS", 20.0),
    # Nominatim fallback for locations not found in the offline places table.
    "NOMINATIM_ENABLED": env_bool("NOMINATIM_ENABLED", True),
    "NOMINATIM_URL": os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"),
    "NOMINATIM_USER_AGENT": os.environ.get("NOMINATIM_USER_AGENT", "fuel-route-api/1.0 (technical assessment)"),
    # Data files.
    "PLACES_FILE": BASE_DIR / "data" / "us_places.csv.gz",
    "NEIGHBOR_PLACES_FILE": BASE_DIR / "data" / "neighbor_places.csv.gz",
    "STATIONS_RAW_FILE": BASE_DIR / "data" / "fuel-prices-for-be-assessment.csv",
    "STATIONS_GEOCODED_FILE": BASE_DIR / "data" / "stations_geocoded.csv",
    "NOMINATIM_DISK_CACHE": BASE_DIR / "data" / "nominatim_cache.json",
    "GEOCODE_OVERRIDES_FILE": BASE_DIR / "data" / "geocode_overrides.csv",
}
