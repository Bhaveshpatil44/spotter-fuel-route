"""Minimum-cost refuelling along a fixed route.

Model: the vehicle starts at mile 0 with `start_gallons`, burns 1/mpg gallons per mile, holds at
most `tank_gallons`, and may buy any amount at a station after leaving the origin. Fuel cannot
be bought at the origin, so stations located at mile 0 are never purchase points. Leftover fuel
at the destination has no value.

Greedy rule at each station: if a station no more expensive than this one (or the destination)
is within a full tank's range, buy just enough to reach the first such one; otherwise fill up and
continue to the next station. This is optimal for linear prices and continuous purchases:
fuel needed before the next cheaper-or-equal station is never cheaper anywhere in between, and
when nothing in range is as cheap, every gallon the tank can carry is best bought here.
"""

from dataclasses import dataclass

EPSILON = 1e-9


@dataclass(frozen=True)
class Purchase:
    index: int
    mile: float
    price: float
    gallons: float
    arrival_gallons: float

    @property
    def cost(self) -> float:
        return self.gallons * self.price


@dataclass(frozen=True)
class FuelPlan:
    distance_miles: float
    start_gallons: float
    consumed_gallons: float
    arrival_gallons: float
    purchases: list[Purchase]

    @property
    def purchased_gallons(self) -> float:
        return sum(purchase.gallons for purchase in self.purchases)

    @property
    def total_cost(self) -> float:
        return sum(purchase.cost for purchase in self.purchases)


class NoFeasiblePlan(Exception):
    def __init__(self, gap_start_mile: float, gap_end_mile: float):
        self.gap_start_mile = gap_start_mile
        self.gap_end_mile = gap_end_mile
        super().__init__(
            f"No fuel available between mile {gap_start_mile:.1f} and mile {gap_end_mile:.1f}"
        )


def plan_fuel_stops(
    stations: list[tuple[float, float]],
    distance_miles: float,
    *,
    tank_gallons: float = 50.0,
    mpg: float = 10.0,
    start_gallons: float = 50.0,
) -> FuelPlan:
    """Plan purchases for `stations`, a list of (route mile, price per gallon).

    Purchase.index refers to the position in `stations`. Stations at mile 0 are ignored.
    Raises NoFeasiblePlan if some stretch of the route is longer than the vehicle can cover.
    """
    if distance_miles < 0 or tank_gallons <= 0 or mpg <= 0:
        raise ValueError("distance must be non-negative; tank and mpg must be positive")
    if not 0 <= start_gallons <= tank_gallons:
        raise ValueError("start_gallons must be between 0 and tank_gallons")
    for mile, price in stations:
        if not 0 <= mile <= distance_miles or price < 0:
            raise ValueError(f"invalid station (mile={mile}, price={price})")

    order = sorted(
        (i for i, (mile, _) in enumerate(stations) if mile > EPSILON),
        key=lambda i: stations[i][0],
    )
    miles = [stations[i][0] for i in order] + [distance_miles]
    prices = [stations[i][1] for i in order]
    destination = len(order)
    max_range = tank_gallons * mpg
    next_cheaper = _next_cheaper_or_equal(prices)

    if miles[0] > start_gallons * mpg + EPSILON:
        raise NoFeasiblePlan(0.0, miles[0])

    fuel = start_gallons - miles[0] / mpg
    purchases = []
    node = 0
    while node < destination:
        target = next_cheaper[node]
        if miles[target] - miles[node] <= max_range + EPSILON:
            gallons = max(0.0, (miles[target] - miles[node]) / mpg - fuel)
        else:
            target = node + 1
            if miles[target] - miles[node] > max_range + EPSILON:
                raise NoFeasiblePlan(miles[node], miles[target])
            gallons = tank_gallons - fuel

        if gallons > EPSILON:
            purchases.append(
                Purchase(
                    index=order[node],
                    mile=miles[node],
                    price=prices[node],
                    gallons=gallons,
                    arrival_gallons=fuel,
                )
            )
            fuel += gallons
        fuel = max(0.0, fuel - (miles[target] - miles[node]) / mpg)
        node = target

    return FuelPlan(
        distance_miles=distance_miles,
        start_gallons=start_gallons,
        consumed_gallons=distance_miles / mpg,
        arrival_gallons=fuel,
        purchases=purchases,
    )


def _next_cheaper_or_equal(prices: list[float]) -> list[int]:
    """For each station, the index of the first later station with a price <= its own, or
    len(prices) (the destination) if none exists. Monotonic stack, O(n)."""
    result = [len(prices)] * len(prices)
    stack: list[int] = []
    for i in range(len(prices) - 1, -1, -1):
        while stack and prices[stack[-1]] > prices[i]:
            stack.pop()
        if stack:
            result[i] = stack[-1]
        stack.append(i)
    return result
