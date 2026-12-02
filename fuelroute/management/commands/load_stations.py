"""Load fuel stations into the database.

Default (fast, no network): load the committed, already geocoded file
`data/stations_geocoded.csv`.

    python manage.py load_stations

Full rebuild from the raw assessment CSV (one-off; requires `load_places`):

    python manage.py load_stations --rebuild [--raw path.csv] [--no-nominatim]

The rebuild cleans the data, drops Canadian rows, deduplicates, geocodes every
(city, state) offline with GeoNames, falls back to Nominatim (1 req/s, cached
in data/nominatim_cache.json) for the few cities GeoNames misses, rewrites
`data/stations_geocoded.csv`, and loads the result.
"""

import csv
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from fuelroute.models import FuelStation, Place
from fuelroute.services.geo import US_STATES
from fuelroute.services.geocoding import JsonDiskCache, NominatimClient, lookup_place
from fuelroute.services.stations import reset_station_index

GEOCODED_COLUMNS = ["opis_id", "name", "address", "city", "state", "rack_id", "price", "lat", "lon", "geo_source"]


def _clean(value: str) -> str:
    return " ".join((value or "").split())


class Command(BaseCommand):
    help = "Load (and optionally rebuild/geocode) fuel stations."

    def add_arguments(self, parser):
        cfg = settings.FUEL_ROUTE
        parser.add_argument("--rebuild", action="store_true", help="Re-clean and re-geocode from the raw CSV.")
        parser.add_argument("--raw", default=str(cfg["STATIONS_RAW_FILE"]), help="Raw assessment CSV.")
        parser.add_argument("--geocoded", default=str(cfg["STATIONS_GEOCODED_FILE"]), help="Geocoded CSV path.")
        parser.add_argument("--no-nominatim", action="store_true", help="Skip the Nominatim fallback on rebuild.")

    def handle(self, *args, **opts):
        geocoded_path = Path(opts["geocoded"])
        if opts["rebuild"]:
            rows = self._rebuild(Path(opts["raw"]), use_nominatim=not opts["no_nominatim"])
            self._write_geocoded(rows, geocoded_path)
        else:
            if not geocoded_path.exists():
                raise CommandError(f"{geocoded_path} not found. Run with --rebuild to create it.")
            with geocoded_path.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
        self._load_db(rows)

    # -- rebuild pipeline ----------------------------------------------------

    def _rebuild(self, raw_path: Path, use_nominatim: bool) -> list[dict]:
        if not raw_path.exists():
            raise CommandError(
                f"Raw CSV not found: {raw_path}. The original assessment file is not distributed with the "
                "repository: copy fuel-prices-for-be-assessment.csv into data/, or pass --raw /path/to/file.csv."
            )
        if not Place.objects.exists():
            raise CommandError("Places table is empty. Run `python manage.py load_places` first.")

        stats = Counter()
        best: dict[tuple, dict] = {}
        with raw_path.open(encoding="utf-8-sig", newline="") as fh:
            for raw in csv.DictReader(fh):
                stats["raw_rows"] += 1
                state = _clean(raw["State"]).upper()
                if state not in US_STATES:
                    stats["dropped_non_us"] += 1
                    continue
                try:
                    price = Decimal(_clean(raw["Retail Price"]))
                    opis_id = int(_clean(raw["OPIS Truckstop ID"]))
                except (InvalidOperation, ValueError):
                    stats["dropped_invalid"] += 1
                    continue
                if price <= 0:
                    stats["dropped_invalid"] += 1
                    continue
                row = {
                    "opis_id": opis_id,
                    "name": _clean(raw["Truckstop Name"]),
                    "address": _clean(raw["Address"]),
                    "city": _clean(raw["City"]),
                    "state": state,
                    "rack_id": _clean(raw["Rack ID"]) or None,
                    "price": price,
                }
                # Dedup rule: one station per (OPIS ID, address, city, state);
                # when the feed lists it more than once, keep the lowest price
                # (and the name that came with that price).
                key = (opis_id, row["address"].upper(), row["city"].upper(), state)
                if key in best:
                    stats["duplicates_merged"] += 1
                    if price >= best[key]["price"]:
                        continue
                best[key] = row

        stations = list(best.values())
        cities = sorted({(s["city"], s["state"]) for s in stations})
        self.stdout.write(f"{stats['raw_rows']} raw rows -> {len(stations)} unique US stations in {len(cities)} cities "
                          f"(non-US dropped: {stats['dropped_non_us']}, duplicates merged: "
                          f"{stats['duplicates_merged']}, invalid: {stats['dropped_invalid']})")

        coords: dict[tuple, tuple] = {}
        overrides = self._load_overrides()
        missing = []
        for city, state in cities:
            if (city.upper(), state) in overrides:
                coords[(city, state)] = (*overrides[(city.upper(), state)], "manual")
                continue
            hit = lookup_place(city, state)
            if hit:
                coords[(city, state)] = (hit["lat"], hit["lon"], "geonames")
            else:
                missing.append((city, state))
        self.stdout.write(f"Offline matched {len(coords)}/{len(cities)} cities "
                          f"({len(overrides)} manual overrides); {len(missing)} unmatched.")

        if missing and use_nominatim:
            client = NominatimClient(cache_backend=JsonDiskCache(settings.FUEL_ROUTE["NOMINATIM_DISK_CACHE"]))
            for city, state in missing:
                try:
                    hit = client.search(f"{city}, {US_STATES[state]}, USA")
                except requests.RequestException as exc:
                    self.stderr.write(f"  Nominatim error for {city}, {state}: {exc}")
                    continue
                if hit:
                    coords[(city, state)] = (round(hit["lat"], 5), round(hit["lon"], 5), "nominatim")
            self.stdout.write(f"Nominatim resolved {sum(1 for c in missing if c in coords)}/{len(missing)} "
                              f"({client.calls} HTTP calls, rest from cache).")

        unresolved = [c for c in missing if c not in coords]
        for city, state in unresolved:
            self.stderr.write(f"  Unresolved, stations dropped: {city}, {state}")

        out = []
        for s in stations:
            c = coords.get((s["city"], s["state"]))
            if c:
                out.append({**s, "lat": c[0], "lon": c[1], "geo_source": c[2]})
        out.sort(key=lambda r: (r["state"], r["city"], r["opis_id"], r["address"]))
        return out

    @staticmethod
    def _load_overrides() -> dict[tuple, tuple]:
        """Hand-verified coordinates for cities the automatic geocoders get wrong."""
        path = settings.FUEL_ROUTE["GEOCODE_OVERRIDES_FILE"]
        if not path.exists():
            return {}
        with path.open(encoding="utf-8", newline="") as fh:
            return {(r["city"].upper(), r["state"]): (float(r["lat"]), float(r["lon"])) for r in csv.DictReader(fh)}

    def _write_geocoded(self, rows: list[dict], path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=GEOCODED_COLUMNS)
            w.writeheader()
            for r in rows:
                w.writerow({k: r[k] for k in GEOCODED_COLUMNS})
        self.stdout.write(f"Wrote {len(rows)} geocoded stations to {path}")

    # -- DB load -------------------------------------------------------------

    def _load_db(self, rows: list[dict]):
        objs = [
            FuelStation(
                opis_id=int(r["opis_id"]), name=r["name"], address=r["address"], city=r["city"], state=r["state"],
                rack_id=int(r["rack_id"]) if r.get("rack_id") not in (None, "") else None,
                price=Decimal(str(r["price"])), lat=float(r["lat"]), lon=float(r["lon"]), geo_source=r["geo_source"],
            )
            for r in rows
        ]
        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(objs, batch_size=2000)
        reset_station_index()
        self.stdout.write(self.style.SUCCESS(f"Loaded {len(objs)} stations into the database."))
