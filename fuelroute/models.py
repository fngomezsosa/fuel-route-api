from django.db import models


class Place(models.Model):
    """A US populated place from GeoNames, used for offline geocoding.

    `key` is a normalized form of the name (see `services.geo.normalize_place_name`)
    so that lookups are insensitive to case, punctuation and common
    abbreviations ("St." -> "Saint", "Mc Lean" -> "McLean", ...).
    Alias rows (`is_alias=True`) come from GeoNames alternate names and are only
    used when no primary name matches.
    """

    key = models.CharField(max_length=200)
    state = models.CharField(max_length=2)
    name = models.CharField(max_length=200)
    lat = models.FloatField()
    lon = models.FloatField()
    population = models.BigIntegerField(default=0)
    is_alias = models.BooleanField(default=False)

    class Meta:
        indexes = [models.Index(fields=["key", "state"])]

    def __str__(self) -> str:
        return f"{self.name}, {self.state}"


class FuelStation(models.Model):
    """A deduplicated, geocoded truck stop with its retail diesel price."""

    opis_id = models.IntegerField()
    name = models.CharField(max_length=200)
    address = models.CharField(max_length=300)
    city = models.CharField(max_length=120)
    state = models.CharField(max_length=2)
    rack_id = models.IntegerField(null=True)
    price = models.DecimalField(max_digits=8, decimal_places=5)
    lat = models.FloatField()
    lon = models.FloatField()
    # "geonames", "nominatim" or "manual": where the (city-level) coordinates came from.
    geo_source = models.CharField(max_length=20)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["opis_id", "address", "city", "state"], name="uniq_station"),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
