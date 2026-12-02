"""Fuel-stop optimization: dynamic programming with a fixed cost per stop.

Model
-----
* The route is a line from mile 0 to `total_miles`; stations sit on it at
  their mile markers with a fixed price per gallon.
* The tank holds `range_miles` worth of fuel. The vehicle starts full and may
  arrive at the destination empty. Fuel is tracked in "miles of driving"
  (gallons = miles / mpg).
* Objective: minimize  (fuel bought en route) + stop_penalty × (number of stops).
  The starting tank is not part of the objective: it is already in the truck,
  so no routing decision changes what it cost.

Why a small state space is enough
---------------------------------
For a fixed set of stops, there is an optimal purchase plan in which, at every
stop, the driver either fills the tank or buys just enough to reach the next
stop with an empty tank (Khuller, Malekian & Mestre, "To fill or not to fill:
the gas station problem", 2007). Hence the fuel on arrival at station j is
either 0, or R - d(i, j) for an earlier station i that is cheaper than j
(where the tank was filled). The start behaves like a station selling free
fuel where the tank is already full, which yields the arrival state
R - mile(j).

DP over (station, arrival fuel), solved backwards from the destination. From
state (i, g) the options are:
  * finish:        buy max(0, D - pos_i - g) if the destination is in range
  * go to j, empty: buy d(i,j) - g (needs g <= d(i,j)), pay the stop penalty at j
  * go to j, full:  buy R - g, arrive with R - d(i,j); only when j is pricier
Each station is processed once with one vectorized numpy expression over
(its arrival states) x (stations within one tank).

Stations sharing a mile marker (same city) are reduced to the cheapest one
first, since a pricier station at the same position is never better.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .exceptions import InfeasibleRouteError

EPS = 1e-9
_FINISH, _EMPTY, _FILL = 0, 1, 2


@dataclass(frozen=True)
class PlannedStop:
    candidate: int  # position in the input arrays
    mile: float
    price: float
    gallons: float
    cost: float


def check_coverage(miles: np.ndarray, total_miles: float, range_miles: float) -> None:
    """Raise InfeasibleRouteError if any gap between refuel points exceeds the range."""
    points = np.sort(np.concatenate(([0.0], miles[(miles >= 0) & (miles <= total_miles)], [total_miles])))
    gaps = np.diff(points)
    if len(gaps) and gaps.max() > range_miles + EPS:
        k = int(np.argmax(gaps))
        raise InfeasibleRouteError(
            f"No fuel station within the {range_miles:g}-mile range between mile {points[k]:.0f} "
            f"and mile {points[k + 1]:.0f} of the route ({gaps[k]:.0f}-mile gap). "
            "Try a wider corridor or a different route.",
            gap_start_mile=round(float(points[k]), 1),
            gap_end_mile=round(float(points[k + 1]), 1),
        )


def plan_fuel_stops(
    miles: np.ndarray,
    prices: np.ndarray,
    total_miles: float,
    range_miles: float,
    mpg: float,
    stop_penalty: float = 0.0,
) -> list[PlannedStop]:
    """Return the purchases minimizing en-route fuel cost + stop_penalty × stops.

    `miles` and `prices` are aligned arrays (any order). Stops are returned in
    route order; stops where nothing is bought are never reported.
    """
    miles = np.asarray(miles, dtype=float)
    prices = np.asarray(prices, dtype=float)
    R, D, P = float(range_miles), float(total_miles), float(stop_penalty)
    check_coverage(miles, D, R)

    # Stations on the route, cheapest per mile marker, in route order.
    on_route = np.nonzero((miles >= 0) & (miles <= D))[0]
    on_route = on_route[np.lexsort((prices[on_route], miles[on_route]))]
    _, first = np.unique(miles[on_route], return_index=True)
    keep = on_route[first]

    # Node 0 is the start (free fuel, already full); nodes 1..n are stations.
    pos = np.concatenate(([0.0], miles[keep]))
    cpm = np.concatenate(([0.0], prices[keep] / mpg))  # cost per mile of fuel
    n = len(pos)

    # Arrival states per station: g = 0 ("empty") plus R - d(i, j) for every
    # cheaper station i within one tank behind j (the start included).
    g_vals: list[np.ndarray] = [np.array([R])]
    src_slot: list[dict[int, int]] = [{}]
    for j in range(1, n):
        lo = int(np.searchsorted(pos, pos[j] - R - EPS, side="left"))
        behind = np.arange(lo, j)
        cheaper = behind[cpm[behind] < cpm[j] - EPS]
        g_vals.append(np.concatenate(([0.0], R - (pos[j] - pos[cheaper]))))
        src_slot.append({int(i): k + 1 for k, i in enumerate(cheaper)})

    cost: list[np.ndarray | None] = [None] * n
    action: list[np.ndarray | None] = [None] * n
    target: list[np.ndarray | None] = [None] * n

    for i in range(n - 1, -1, -1):
        g = g_vals[i]
        best = np.full(len(g), np.inf)
        act = np.full(len(g), -1)
        tgt = np.full(len(g), -1)

        if D - pos[i] <= R + EPS:
            best = np.maximum(0.0, D - pos[i] - g) * cpm[i]
            act[:] = _FINISH

        hi = int(np.searchsorted(pos, pos[i] + R + EPS, side="right"))
        js = np.arange(i + 1, hi)
        if len(js):
            d = pos[js] - pos[i]
            c_empty = np.array([cost[j][0] for j in js])
            empty = (d[None, :] - g[:, None]) * cpm[i] + P + c_empty[None, :]
            empty[g[:, None] > d[None, :] + EPS] = np.inf

            pricier = cpm[js] > cpm[i] + EPS
            c_fill = np.array([cost[j][src_slot[j][i]] if p else np.inf for j, p in zip(js, pricier)])
            fill = (R - g)[:, None] * cpm[i] + P + c_fill[None, :]

            options = np.hstack((empty, fill))
            k = np.argmin(options, axis=1)
            val = options[np.arange(len(g)), k]
            better = val < best - EPS
            best = np.where(better, val, best)
            act = np.where(better, np.where(k < len(js), _EMPTY, _FILL), act)
            tgt = np.where(better, js[k % len(js)], tgt)

        cost[i], action[i], target[i] = best, act, tgt

    if not np.isfinite(cost[0][0]):  # coverage check should make this unreachable
        raise InfeasibleRouteError("No feasible refueling plan for this route.")

    # Walk the decisions forward from the start.
    stops: list[PlannedStop] = []
    i, slot = 0, 0
    while True:
        g = g_vals[i][slot]
        a, j = int(action[i][slot]), int(target[i][slot])
        if a == _FINISH:
            buy, next_slot = max(0.0, D - pos[i] - g), None
        elif a == _EMPTY:
            buy, next_slot = pos[j] - pos[i] - g, 0
        else:
            buy, next_slot = R - g, src_slot[j][i]
        if i > 0 and buy > EPS:
            station = int(keep[i - 1])
            gallons = buy / mpg
            stops.append(PlannedStop(station, float(pos[i]), float(prices[station]), gallons, gallons * prices[station]))
        if next_slot is None:
            return stops
        i, slot = j, next_slot
