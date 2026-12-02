import pytest

from fuelroute.models import Place
from fuelroute.services.exceptions import LocationError
from fuelroute.services.geocoding import parse_city_state, resolve_location


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dallas, TX", ("Dallas", "TX")),
        ("dallas, tx", ("dallas", "TX")),
        ("Dallas, Texas", ("Dallas", "TX")),
        ("Dallas, TX, USA", ("Dallas", "TX")),
        ("Dallas, TX 75201", ("Dallas", "TX")),
        ("Winston-Salem, North Carolina, United States", ("Winston-Salem", "NC")),
        ("Dallas", None),
        ("Toronto, ON", None),
    ],
)
def test_parse_city_state(text, expected):
    assert parse_city_state(text) == expected


@pytest.fixture
def places(db):
    Place.objects.bulk_create([
        Place(key="NEWYORKCITY", state="NY", name="New York City", lat=40.71427, lon=-74.00597, population=8_804_190),
        Place(key="NEWYORK", state="NY", name="New York City", lat=40.71427, lon=-74.00597,
              population=8_804_190, is_alias=True),
        Place(key="SPRINGFIELD", state="IL", name="Springfield", lat=39.80172, lon=-89.64371, population=114_394),
        Place(key="SPRINGFIELD", state="IL", name="Springfield", lat=41.0, lon=-88.0, population=100),
    ])


def test_resolves_city_offline_via_alias(places):
    loc = resolve_location("New York, NY", "start")
    assert (loc.lat, loc.lon, loc.source, loc.external_calls) == (40.71427, -74.00597, "offline", 0)


def test_picks_most_populated_place_on_ambiguous_names(places):
    loc = resolve_location("Springfield, IL", "start")
    assert loc.lat == pytest.approx(39.80172)


def test_resolves_coordinates_inside_us(places):
    loc = resolve_location("39.8, -89.6", "start")
    assert (loc.lat, loc.lon, loc.source) == (39.8, -89.6, "coordinates")


@pytest.mark.parametrize("text", ["48.8566,2.3522", "51.05,-114.07", "25.0,-60.0"])
def test_rejects_coordinates_outside_us(places, text):
    with pytest.raises(LocationError, match="not inside the United States"):
        resolve_location(text, "finish")


def test_rejects_out_of_range_coordinates(places):
    with pytest.raises(LocationError, match="out-of-range"):
        resolve_location("123.0,-200.0", "start")


def test_unknown_city_without_nominatim_is_a_clear_400(places):
    with pytest.raises(LocationError) as exc:
        resolve_location("Atlantis, NV", "finish")
    assert exc.value.status_code == 400
    assert exc.value.details == {"field": "finish"}


def test_point_closer_to_a_canadian_place_is_rejected(db, settings, tmp_path):
    """Nearest-place classification: near the border, the closest town decides."""
    import gzip

    neighbors = tmp_path / "neighbors.csv.gz"
    with gzip.open(neighbors, "wt") as fh:
        fh.write("country,lat,lon\nCA,42.30,-83.02\n")  # Windsor, ON
    settings.FUEL_ROUTE = {**settings.FUEL_ROUTE, "NEIGHBOR_PLACES_FILE": neighbors}
    Place.objects.create(key="DETROIT", state="MI", name="Detroit", lat=42.33, lon=-83.05, population=600_000)

    assert resolve_location("42.34,-83.06", "start").source == "coordinates"  # downtown Detroit
    with pytest.raises(LocationError, match="not inside the United States"):
        resolve_location("42.29,-83.00", "start")  # Windsor side of the river
