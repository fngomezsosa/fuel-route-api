"""Build `data/us_places.csv.gz` from the GeoNames US dump.

This is a one-off maintenance command: its output is committed to the repo,
so evaluators never need to run it.

    curl -O https://download.geonames.org/export/dump/US.zip
    python manage.py build_places --geonames US.zip

Source: GeoNames (https://www.geonames.org), licensed CC BY 4.0.
"""

import csv
import gzip
import io
import re
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from fuelroute.services.geo import US_STATES, normalize_place_name

# Populated-place feature codes we skip: abandoned, historical, destroyed.
SKIPPED_CODES = {"PPLQ", "PPLH", "PPLW"}
# Tie-breaker when two places share a name and population (lower is better).
CODE_RANK = {"PPLC": 0, "PPLA": 1, "PPLA2": 2, "PPLA3": 3, "PPLA4": 4, "PPL": 5, "PPLS": 6, "PPLL": 7, "PPLX": 8}
ALIAS_MIN_POPULATION = 1000
_ASCII_NAME = re.compile(r"^[A-Za-z][A-Za-z .'\-]{2,}$")


def _iter_rows(path: Path, member: str = "US.txt"):
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf, zf.open(member) as raw:
            yield from io.TextIOWrapper(raw, encoding="utf-8")
    else:
        with path.open(encoding="utf-8") as fh:
            yield from fh


class Command(BaseCommand):
    help = "Extract US populated places from a GeoNames dump into data/us_places.csv.gz."

    def add_arguments(self, parser):
        parser.add_argument("--geonames", required=True, help="Path to GeoNames US.zip or US.txt")
        parser.add_argument("--output", default=str(settings.FUEL_ROUTE["PLACES_FILE"]))
        parser.add_argument(
            "--neighbors", nargs="*", default=[],
            help="GeoNames CA.zip / MX.zip: border-area places used to reject non-US coordinates.",
        )
        parser.add_argument("--neighbors-output", default=str(settings.FUEL_ROUTE["NEIGHBOR_PLACES_FILE"]))

    def handle(self, *args, **opts):
        src = Path(opts["geonames"])
        if not src.exists():
            raise CommandError(f"File not found: {src}")
        if opts["neighbors"]:
            self._build_neighbors([Path(p) for p in opts["neighbors"]], Path(opts["neighbors_output"]))

        # (key, state, is_alias) -> (sort_key, row)
        best: dict[tuple, tuple] = {}

        def offer(key, state, is_alias, name, lat, lon, pop, code):
            if not key:
                return
            sort_key = (-pop, CODE_RANK.get(code, 9))
            k = (key, state, is_alias)
            if k not in best or sort_key < best[k][0]:
                best[k] = (sort_key, (key, state, name, lat, lon, pop, int(is_alias)))

        for line in _iter_rows(src):
            r = line.rstrip("\n").split("\t")
            # Columns: 1 name, 2 asciiname, 3 alternatenames, 4 lat, 5 lon,
            # 6 feature class, 7 feature code, 10 admin1 (state), 14 population
            if len(r) < 15 or r[6] != "P" or r[7] in SKIPPED_CODES or r[10] not in US_STATES:
                continue
            name, state, code = r[1], r[10], r[7]
            lat, lon, pop = round(float(r[4]), 5), round(float(r[5]), 5), int(r[14] or 0)
            primary = normalize_place_name(name)
            offer(primary, state, False, name, lat, lon, pop, code)

            aliases = {normalize_place_name(r[2])}
            if name.endswith(" City"):
                aliases.add(normalize_place_name(name[: -len(" City")]))  # "New York City" -> "New York"
            if pop >= ALIAS_MIN_POPULATION:
                aliases.update(normalize_place_name(a) for a in r[3].split(",") if _ASCII_NAME.match(a))
            for alias in aliases - {primary}:
                offer(alias, state, True, name, lat, lon, pop, code)

        primary_keys = {(k, s) for (k, s, a) in best if not a}
        rows = [
            row for (k, s, a), (_, row) in best.items() if not (a and (k, s) in primary_keys)
        ]
        rows.sort(key=lambda r: (r[1], r[0], r[6]))

        out = Path(opts["output"])
        out.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(out, "wt", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["key", "state", "name", "lat", "lon", "population", "is_alias"])
            w.writerows(rows)
        aliases = sum(r[6] for r in rows)
        self.stdout.write(self.style.SUCCESS(
            f"Wrote {len(rows)} places ({len(rows) - aliases} primary, {aliases} aliases) to {out}"
        ))

    def _build_neighbors(self, paths: list[Path], out: Path):
        """Populated places of Canada/Mexico near the US (coordinates only).

        Only the band that can be confused with US territory is kept: Canada
        south of 50.5N or west of 129W (Alaska border), Mexico north of 25N.
        """
        seen = set()
        for path in paths:
            if not path.exists():
                raise CommandError(f"File not found: {path}")
            country = path.stem.upper()[:2]
            for line in _iter_rows(path, f"{country}.txt"):
                r = line.rstrip("\n").split("\t")
                if len(r) < 15 or r[6] != "P" or r[7] in SKIPPED_CODES or r[8] != country:
                    continue
                lat, lon = float(r[4]), float(r[5])
                if (country == "CA" and (lat < 50.5 or lon < -129)) or (country == "MX" and lat > 25.0):
                    seen.add((country, round(lat, 3), round(lon, 3)))
        with gzip.open(out, "wt", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["country", "lat", "lon"])
            w.writerows(sorted(seen))
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(seen)} neighbor-country places to {out}"))
