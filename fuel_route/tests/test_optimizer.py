import itertools
import math
import random

import pytest

from fuel_route.optimizer import NoFeasiblePlan, plan_fuel_stops

TANK = 50.0
MPG = 10.0
TOLERANCE = 1e-6


def simulate(plan, stations, *, tank=TANK, mpg=MPG):
    """Replay a plan mile by mile, independently of the optimizer's own bookkeeping."""
    fuel, position, cost = plan.start_gallons, 0.0, 0.0
    for purchase in plan.purchases:
        assert stations[purchase.index] == (purchase.mile, purchase.price)
        assert purchase.mile >= position
        fuel -= (purchase.mile - position) / mpg
        assert fuel >= -TOLERANCE, f"ran dry before mile {purchase.mile}"
        assert purchase.arrival_gallons == pytest.approx(fuel, abs=TOLERANCE)
        assert purchase.gallons > 0
        fuel += purchase.gallons
        assert fuel <= tank + TOLERANCE, f"overfilled at mile {purchase.mile}"
        cost += purchase.gallons * purchase.price
        position = purchase.mile
    fuel -= (plan.distance_miles - position) / mpg
    assert fuel >= -TOLERANCE, "ran dry before the destination"

    assert plan.arrival_gallons == pytest.approx(fuel, abs=TOLERANCE)
    assert plan.total_cost == pytest.approx(cost, abs=TOLERANCE)
    assert plan.consumed_gallons == pytest.approx(
        plan.start_gallons + plan.purchased_gallons - plan.arrival_gallons, abs=TOLERANCE
    )
    return cost


def oracle_cost(stations, distance, *, start_gallons, units_per_gallon, tank=TANK, mpg=MPG):
    """Exact minimum cost by dynamic programming over discrete fuel levels.

    Requires every station mile, the distance and the start fuel to be whole fuel units; then
    every optimal plan buys whole units, so the DP is exact rather than an approximation.
    Like the model, it never buys at the origin, so stations at mile 0 are left out.
    """
    miles_per_unit = mpg / units_per_gallon
    capacity = round(tank * units_per_gallon)
    nodes = [*sorted(s for s in stations if s[0] > 0), (distance, None)]

    def units(miles):
        value = miles / miles_per_unit
        assert math.isclose(value, round(value)), "instance is not on the fuel grid"
        return round(value)

    arrive = [math.inf] * (capacity + 1)
    start = round(start_gallons * units_per_gallon)
    first = units(nodes[0][0])
    if first > start:
        return None
    arrive[start - first] = 0.0

    for (mile, price), (next_mile, _) in itertools.pairwise(nodes):
        unit_price = price / units_per_gallon
        leave, best = [math.inf] * (capacity + 1), math.inf
        for level in range(capacity + 1):
            best = min(best + unit_price, arrive[level])
            leave[level] = best
        drive = units(next_mile) - units(mile)
        arrive = [leave[level + drive] if level + drive <= capacity else math.inf
                  for level in range(capacity + 1)]  # fmt: skip
    cost = min(arrive)
    return None if math.isinf(cost) else cost


def plan(stations, distance, start_gallons=50.0):
    result = plan_fuel_stops(stations, distance, start_gallons=start_gallons)
    simulate(result, stations)
    return result


def bought(result):
    return [(p.mile, pytest.approx(p.gallons)) for p in result.purchases]


def test_destination_within_starting_range_needs_no_stops():
    result = plan([(100, 3.0), (300, 2.5)], 420)
    assert result.purchases == []
    assert result.total_cost == 0
    assert result.arrival_gallons == pytest.approx(8.0)


def test_trip_with_no_stations_and_enough_fuel():
    result = plan([], 500)
    assert result.purchases == []
    assert result.arrival_gallons == pytest.approx(0.0)


def test_single_stop_buys_only_what_reaches_the_destination():
    result = plan([(400, 3.0)], 700)
    assert bought(result) == [(400, 20.0)]
    assert result.total_cost == pytest.approx(60.0)
    assert result.arrival_gallons == pytest.approx(0.0)


def test_multiple_stops_on_a_long_trip():
    stations = [(450, 3.0), (900, 3.0), (1350, 3.0)]
    result = plan(stations, 1600)
    assert [p.mile for p in result.purchases] == [450, 900, 1350]
    assert result.purchased_gallons == pytest.approx(110.0)
    assert result.total_cost == pytest.approx(330.0)


def test_cheap_station_followed_by_expensive_skips_the_expensive_one():
    result = plan([(300, 2.5), (600, 4.0)], 800)
    assert bought(result) == [(300, 30.0)]
    assert result.total_cost == pytest.approx(75.0)


def test_expensive_station_buys_only_what_the_cheap_tank_cannot_cover():
    result = plan([(300, 2.5), (600, 4.0)], 900)
    assert bought(result) == [(300, 30.0), (600, 10.0)]


def test_expensive_station_followed_by_cheaper_buys_just_enough():
    result = plan([(400, 4.0), (700, 2.5)], 1100, start_gallons=40.0)
    assert bought(result) == [(400, 30.0), (700, 40.0)]
    assert result.total_cost == pytest.approx(30 * 4.0 + 40 * 2.5)


def test_cheap_fuel_is_carried_as_far_as_the_tank_allows():
    stations = [(100, 2.0), (200, 5.0), (400, 5.0), (590, 4.0)]
    result = plan(stations, 900, start_gallons=10.0)
    assert bought(result) == [(100, 50.0), (590, 30.0)]


def test_purchases_never_exceed_tank_capacity():
    result = plan([(10, 1.0), (510, 9.0)], 1010, start_gallons=1.0)
    assert bought(result) == [(10, 50.0), (510, 50.0)]


def test_partial_tank_start():
    result = plan([(100, 3.0), (550, 3.5)], 800, start_gallons=12.5)
    assert bought(result) == [(100, 47.5), (550, 20.0)]


def test_station_at_the_origin_is_never_a_purchase_point():
    with pytest.raises(NoFeasiblePlan) as error:
        plan_fuel_stops([(0.0, 3.0)], 300, start_gallons=0.0)
    assert (error.value.gap_start_mile, error.value.gap_end_mile) == (0.0, 300)

    result = plan([(0.0, 1.0), (50, 3.0)], 300, start_gallons=10.0)
    assert bought(result) == [(50, 20.0)]
    assert all(purchase.mile > 0 for purchase in result.purchases)


def test_empty_start_cannot_buy_at_the_origin_itself():
    with pytest.raises(NoFeasiblePlan) as error:
        plan_fuel_stops([(0.1, 3.0)], 300, start_gallons=0.0)
    assert (error.value.gap_start_mile, error.value.gap_end_mile) == (0.0, 0.1)


def test_insufficient_initial_fuel_to_reach_first_station():
    with pytest.raises(NoFeasiblePlan) as error:
        plan_fuel_stops([(250, 3.0)], 600, start_gallons=20.0)
    assert (error.value.gap_start_mile, error.value.gap_end_mile) == (0.0, 250)


def test_gap_of_exactly_one_tank_is_feasible():
    result = plan([(300, 3.0)], 800)
    assert bought(result) == [(300, 30.0)]
    assert result.arrival_gallons == pytest.approx(0.0)


def test_gap_longer_than_one_tank_is_infeasible():
    with pytest.raises(NoFeasiblePlan) as error:
        plan_fuel_stops([(300, 3.0)], 800.01)
    assert (error.value.gap_start_mile, error.value.gap_end_mile) == (300, 800.01)


def test_gap_between_stations_is_reported():
    with pytest.raises(NoFeasiblePlan) as error:
        plan_fuel_stops([(200, 3.0), (400, 3.0), (950, 3.0)], 1200)
    assert (error.value.gap_start_mile, error.value.gap_end_mile) == (400, 950)


def test_stations_at_the_same_mile_use_the_cheaper_one():
    stations = [(400, 3.5), (400, 3.1), (400, 3.3)]
    result = plan(stations, 700)
    assert [(p.index, p.gallons) for p in result.purchases] == [(1, pytest.approx(20.0))]


def test_equal_prices_defer_purchases_to_the_later_station():
    result = plan([(200, 3.0), (450, 3.0)], 900)
    assert bought(result) == [(450, 40.0)]


def test_unsorted_input_is_handled_and_indices_refer_to_input():
    stations = [(700, 2.5), (400, 4.0)]
    result = plan(stations, 1100, start_gallons=40.0)
    assert [p.index for p in result.purchases] == [1, 0]


@pytest.mark.parametrize(
    "kwargs",
    [{"start_gallons": 51.0}, {"start_gallons": -1.0}, {"tank_gallons": 0.0}, {"mpg": 0.0}],
)
def test_invalid_vehicle_parameters_are_rejected(kwargs):
    with pytest.raises(ValueError):
        plan_fuel_stops([], 100, **kwargs)


@pytest.mark.parametrize("station", [(-1.0, 3.0), (101.0, 3.0), (50.0, -0.5)])
def test_invalid_stations_are_rejected(station):
    with pytest.raises(ValueError):
        plan_fuel_stops([station], 100)


def random_instance(rng, miles_per_unit):
    grid = lambda value: round(value / miles_per_unit) * miles_per_unit  # noqa: E731
    distance = grid(rng.uniform(50, 2500))
    price_pool = [round(rng.uniform(2.6, 4.6), 3) for _ in range(rng.randint(1, 6))]
    stations = [
        (grid(rng.uniform(0, distance)), rng.choice(price_pool)) for _ in range(rng.randint(0, 30))
    ]
    start_gallons = grid(rng.uniform(0, TANK * MPG)) / MPG
    return stations, distance, start_gallons


@pytest.mark.parametrize(("units_per_gallon", "instances"), [(1, 300), (10, 300), (100, 40)])
def test_greedy_matches_dynamic_programming_oracle(units_per_gallon, instances):
    rng = random.Random(20261127 + units_per_gallon)
    miles_per_unit = MPG / units_per_gallon
    feasible = 0
    for _ in range(instances):
        stations, distance, start_gallons = random_instance(rng, miles_per_unit)
        expected = oracle_cost(
            stations, distance, start_gallons=start_gallons, units_per_gallon=units_per_gallon
        )
        try:
            result = plan_fuel_stops(stations, distance, start_gallons=start_gallons)
        except NoFeasiblePlan:
            assert expected is None, (stations, distance, start_gallons)
            continue
        assert expected is not None, (stations, distance, start_gallons)
        assert simulate(result, stations) == pytest.approx(expected, abs=TOLERANCE)
        feasible += 1
    assert feasible >= instances // 4
