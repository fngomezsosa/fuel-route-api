import itertools
import random

import numpy as np
import pytest

from fuelroute.services.exceptions import InfeasibleRouteError
from fuelroute.services.optimizer import plan_fuel_stops

RANGE, MPG = 500.0, 10.0


def plan(miles, prices, total, rng=RANGE, mpg=MPG, penalty=0.0):
    return plan_fuel_stops(np.array(miles, float), np.array(prices, float), total, rng, mpg, penalty)


def fuel_cost(stops):
    return sum(s.cost for s in stops)


def objective(stops, penalty):
    return fuel_cost(stops) + penalty * len(stops)


# --- Basic behaviour ----------------------------------------------------------


def test_short_trip_needs_no_stops():
    assert plan([100, 200], [3.0, 2.0], total=450, penalty=15) == []


def test_trip_exactly_one_tank_needs_no_stops():
    assert plan([250], [3.0], total=500) == []


def test_trip_with_no_stations_but_within_range():
    assert plan([], [], total=300) == []


def test_buys_only_what_is_needed_to_finish():
    # Start full (500 mi), one station at mile 400, destination at 700:
    # arrive with 100 mi left, need 300 mi -> buy 200 mi = 20 gal.
    (stop,) = plan([400], [3.0], total=700, penalty=15)
    assert stop.mile == 400
    assert stop.gallons == pytest.approx(20.0)
    assert stop.cost == pytest.approx(60.0)


def test_long_trip_with_several_stops_prefers_cheap_stations():
    #   mile:   300    450    700    900   1250
    #   price:  3.50   3.00   4.00   2.50  3.20      destination: 1400
    stops = plan([300, 450, 700, 900, 1250], [3.5, 3.0, 4.0, 2.5, 3.2], total=1400, penalty=15)
    # Mile 450 ($3.00): buy just enough to reach the $2.50 station at 900;
    # at 900 buy the last 500 miles.
    assert [(s.mile, s.price) for s in stops] == [(450, 3.0), (900, 2.5)]
    assert [s.gallons for s in stops] == pytest.approx([40.0, 50.0])
    assert fuel_cost(stops) == pytest.approx(40 * 3.0 + 50 * 2.5)
    # Total purchased equals the distance beyond the starting tank.
    assert sum(s.gallons for s in stops) == pytest.approx((1400 - 500) / 10)


def test_input_order_does_not_matter():
    a = plan([300, 450, 700, 900, 1250], [3.5, 3.0, 4.0, 2.5, 3.2], total=1400, penalty=15)
    b = plan([1250, 700, 300, 900, 450], [3.2, 4.0, 3.5, 2.5, 3.0], total=1400, penalty=15)
    assert [(s.mile, s.gallons) for s in a] == [(s.mile, s.gallons) for s in b]


def test_stations_at_the_same_mile_use_the_cheapest():
    (stop,) = plan([400, 400, 400], [3.3, 3.1, 3.2], total=700, penalty=15)
    assert stop.price == 3.1
    assert stop.candidate == 1  # index into the input arrays


# --- Stop penalty -------------------------------------------------------------


def test_penalty_removes_a_small_top_up_stop():
    # mile 400 $2.00, mile 450 $3.00, mile 800 $3.10, destination 1200.
    miles, prices = [400, 450, 800], [2.0, 3.0, 3.1]

    # Without a penalty the cheapest plan tops up 5 gal at mile 450 to save $0.50.
    free = plan(miles, prices, total=1200, penalty=0)
    assert [s.mile for s in free] == [400, 450, 800]
    assert fuel_cost(free) == pytest.approx(172.5)

    # With a $15 penalty that top-up is not worth it: 2 stops, $0.50 more fuel.
    paid = plan(miles, prices, total=1200, penalty=15)
    assert [s.mile for s in paid] == [400, 800]
    assert [s.gallons for s in paid] == pytest.approx([40.0, 30.0])
    assert fuel_cost(paid) == pytest.approx(173.0)
    assert objective(paid, 15) < objective(free, 15)


def test_large_penalty_minimizes_number_of_stops():
    miles = list(range(100, 1500, 50))
    prices = [3 + 0.4 * np.sin(m / 70) for m in miles]
    stops = plan(miles, prices, total=1500, penalty=10_000)
    assert len(stops) == 2  # 1500 miles needs at least 2 refuels on a 500-mile tank


# --- Infeasible routes --------------------------------------------------------


def test_impossible_gap_raises():
    with pytest.raises(InfeasibleRouteError) as exc:
        plan([300, 900], [3.0, 3.0], total=1200)  # 600-mile gap between stations
    assert exc.value.details == {"gap_start_mile": 300.0, "gap_end_mile": 900.0}
    assert exc.value.status_code == 422


def test_impossible_first_and_last_legs_raise():
    with pytest.raises(InfeasibleRouteError):
        plan([600], [3.0], total=900)  # first station beyond the starting tank
    with pytest.raises(InfeasibleRouteError):
        plan([100], [3.0], total=700)  # 600 miles from the last station to the end


# --- Exhaustive comparison ----------------------------------------------------


def _min_fuel_cost(stops, prices, total, rng):
    """Exact min fuel cost when buying only at `stops` (integer units).

    DP over (stop, fuel on arrival); the start tank is full and free. With
    integer distances an optimal plan buys integer amounts, so this is exact.
    """
    pts = [0, *stops, total]
    price = [0.0, *prices]
    best = {rng: 0.0}  # fuel on arrival at pts[0] -> cost
    for i in range(len(pts) - 1):
        leg = pts[i + 1] - pts[i]
        nxt: dict[int, float] = {}
        for f, c in best.items():
            for g in range(max(f, leg), rng + 1):  # fuel after buying at pts[i]
                if i == 0 and g != f:
                    continue  # no buying at the start
                cost = c + (g - f) * price[i]
                if cost < nxt.get(g - leg, float("inf")):
                    nxt[g - leg] = cost
        best = nxt
    return min(best.values(), default=float("inf"))


def _brute_force(miles, prices, total, rng, penalty):
    """Try every subset of stations as the set of stops."""
    best = float("inf")
    for r in range(len(miles) + 1):
        for subset in itertools.combinations(range(len(miles)), r):
            c = _min_fuel_cost([miles[k] for k in subset], [prices[k] for k in subset], total, rng)
            best = min(best, c + penalty * r)
    return best


@pytest.mark.parametrize("seed", range(60))
def test_dp_matches_brute_force_on_random_instances(seed):
    r = random.Random(seed)
    rng = 10
    total = r.randint(11, 35)
    miles = sorted(r.sample(range(1, total), k=min(total - 1, r.randint(2, 8))))
    prices = [round(r.uniform(2.5, 4.0), 2) for _ in miles]
    penalty = r.choice([0.0, 0.5, 2.0, 5.0, r.uniform(0, 10)])
    if np.diff([0, *miles, total]).max() > rng:
        with pytest.raises(InfeasibleRouteError):
            plan(miles, prices, total, rng=rng, mpg=1, penalty=penalty)
        return
    stops = plan(miles, prices, total, rng=rng, mpg=1, penalty=penalty)
    assert objective(stops, penalty) == pytest.approx(_brute_force(miles, prices, total, rng, penalty))
    assert sum(s.gallons for s in stops) == pytest.approx(max(0, total - rng))


def test_stops_are_in_route_order_and_cover_the_trip():
    miles = list(range(50, 3000, 75))
    prices = [3 + 0.5 * np.sin(m / 300) for m in miles]
    stops = plan(miles, prices, total=3000, penalty=15)
    assert all(a.mile < b.mile for a, b in itertools.pairwise(stops))
    assert all(s.gallons > 0 for s in stops)
    assert sum(s.gallons for s in stops) == pytest.approx((3000 - 500) / 10)
