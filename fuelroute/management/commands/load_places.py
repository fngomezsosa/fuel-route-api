"""Load the committed offline places table (data/us_places.csv.gz) into the DB."""

import csv
import gzip
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from fuelroute.models import Place


class Command(BaseCommand):
    help = "Load US populated places (GeoNames, CC BY 4.0) used for offline geocoding."

    def add_arguments(self, parser):
        parser.add_argument("--file", default=str(settings.FUEL_ROUTE["PLACES_FILE"]))
        parser.add_argument("--force", action="store_true", help="Reload even if the table is already populated.")

    def handle(self, *args, **opts):
        path = Path(opts["file"])
        if not path.exists():
            raise CommandError(f"File not found: {path}. Run `build_places` first.")

        if Place.objects.exists() and not opts["force"]:
            self.stdout.write(f"Places already loaded ({Place.objects.count()} rows); use --force to reload.")
            return

        with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
            objs = [
                Place(
                    key=r["key"], state=r["state"], name=r["name"], lat=float(r["lat"]), lon=float(r["lon"]),
                    population=int(r["population"]), is_alias=r["is_alias"] == "1",
                )
                for r in csv.DictReader(fh)
            ]
        with transaction.atomic():
            Place.objects.all().delete()
            Place.objects.bulk_create(objs, batch_size=5000)
        self.stdout.write(self.style.SUCCESS(f"Loaded {len(objs)} places from {path}"))
