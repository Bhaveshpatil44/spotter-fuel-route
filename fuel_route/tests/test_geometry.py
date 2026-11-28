import numpy as np
import pytest

from fuel_route.geometry import (
    MILES_PER_DEGREE,
    cumulative_miles,
    haversine_miles,
    project_onto_polyline,
    thin_polyline,
)
from fuel_route.routing import Route
from fuel_route.stations import Station, StationCatalogue

LATITUDE = 40.0


def test_haversine_matches_known_distances():
    jfk_to_lax = haversine_miles(40.6413, -73.7781, 33.9416, -118.4085)
    assert jfk_to_lax == pytest.approx(2475, rel=0.005)
    assert haversine_miles(40, -100, 41, -100) == pytest.approx(MILES_PER_DEGREE)
    assert haversine_miles(35, -90, 35, -90) == 0


def test_cumulative_miles_along_a_meridian():
    latitudes = np.array([30.0, 31.0, 32.0, 34.0])
    cumulative = cumulative_miles(np.full(4, -100.0), latitudes)
    assert cumulative == pytest.approx(np.array([0, 1, 2, 4]) * MILES_PER_DEGREE)


def test_thin_polyline_keeps_both_ends_and_spacing():
    cumulative = np.linspace(0, 10, 101)
    keep = thin_polyline(cumulative, 2.5)
    assert keep[0] == 0 and keep[-1] == 100
    assert np.diff(cumulative[keep]) == pytest.approx([2.5, 2.5, 2.5, 2.5])


def straight_route(start_lon=-100.0, end_lon=-98.0, points=201):
    longitudes = np.linspace(start_lon, end_lon, points)
    latitudes = np.full(points, LATITUDE)
    return longitudes, latitudes, cumulative_miles(longitudes, latitudes)


def degrees_north(miles):
    return miles / MILES_PER_DEGREE


def test_projection_gives_perpendicular_distance_and_mile_marker():
    longitudes, latitudes, cumulative = straight_route()
    points_lon = np.array([-99.0, -99.0, -100.0])
    points_lat = np.array([LATITUDE, LATITUDE + degrees_north(5), LATITUDE - degrees_north(3)])

    distances, miles = project_onto_polyline(
        longitudes, latitudes, cumulative, points_lon, points_lat
    )

    assert distances == pytest.approx([0, 5, 3], abs=0.02)
    assert miles == pytest.approx([cumulative[-1] / 2, cumulative[-1] / 2, 0], abs=0.05)


def test_projection_clamps_points_beyond_the_ends():
    longitudes, latitudes, cumulative = straight_route()
    distances, miles = project_onto_polyline(
        longitudes, latitudes, cumulative, np.array([-97.9, -100.1]), np.full(2, LATITUDE)
    )
    assert miles == pytest.approx([cumulative[-1], 0])
    assert distances == pytest.approx(
        [haversine_miles(LATITUDE, -98, LATITUDE, -97.9)] * 2, rel=0.01
    )


def test_projection_handles_repeated_vertices():
    longitudes = np.array([-100.0, -100.0, -99.0])
    latitudes = np.full(3, LATITUDE)
    cumulative = cumulative_miles(longitudes, latitudes)
    distances, miles = project_onto_polyline(
        longitudes, latitudes, cumulative, np.array([-99.5]), np.array([LATITUDE])
    )
    assert distances == pytest.approx([0], abs=1e-6)
    assert miles == pytest.approx([cumulative[-1] / 2], abs=0.05)


def test_bounded_projection_matches_brute_force_within_the_bound():
    rng = np.random.default_rng(7)
    longitudes = np.linspace(-104, -88, 400)
    latitudes = 40 + 1.5 * np.sin(np.linspace(0, 9, 400)) + rng.normal(0, 0.02, 400)
    cumulative = cumulative_miles(longitudes, latitudes)
    point_lon = rng.uniform(-105, -87, 3000)
    point_lat = rng.uniform(37, 43, 3000)

    exact = project_onto_polyline(longitudes, latitudes, cumulative, point_lon, point_lat)
    bounded = project_onto_polyline(
        longitudes, latitudes, cumulative, point_lon, point_lat, max_distance_miles=10
    )

    inside = exact[0] <= 10
    assert 50 < inside.sum() < 3000
    assert np.array_equal(inside, bounded[0] <= 10)
    assert bounded[0][inside] == pytest.approx(exact[0][inside])
    assert bounded[1][inside] == pytest.approx(exact[1][inside])
    assert np.all(bounded[0][~inside] > 10)


def station(opis_id, longitude, latitude, price=3.0):
    return Station(
        opis_id=opis_id,
        name=f"STATION {opis_id}",
        address="I-80, EXIT 1",
        city="Somewhere",
        state="NE",
        latitude=latitude,
        longitude=longitude,
        coordinate_precision="city",
        price=price,
    )


@pytest.fixture
def route():
    longitudes, latitudes, cumulative = straight_route()
    return Route(
        distance_miles=cumulative[-1] * 1.1,
        duration_seconds=7200,
        coordinates=list(zip(longitudes, latitudes, strict=True)),
    )


def test_corridor_filter_includes_nearby_and_orders_by_route_mile(route):
    catalogue = StationCatalogue(
        [
            station(1, -98.5, LATITUDE + degrees_north(9.9)),
            station(2, -99.5, LATITUDE),
            station(3, -99.0, LATITUDE + degrees_north(10.1)),
            station(4, -99.0, LATITUDE + degrees_north(60)),
            station(5, -97.5, LATITUDE),
            station(6, -99.5, LATITUDE - degrees_north(2), price=2.9),
        ]
    )

    found = catalogue.along_route(route, corridor_miles=10)

    assert [s.station.opis_id for s in found] == [6, 2, 1]
    on_route = found[1]
    assert on_route.distance_from_route_miles == pytest.approx(0, abs=0.01)
    assert on_route.route_mile == pytest.approx(route.distance_miles / 4, rel=0.01)
    assert found[2].distance_from_route_miles == pytest.approx(9.9, abs=0.05)
    assert all(s.route_mile < route.distance_miles for s in found)


def test_corridor_filter_drops_stations_past_the_destination(route):
    catalogue = StationCatalogue(
        [station(1, -98.0, LATITUDE), station(2, -97.95, LATITUDE + degrees_north(1))]
    )
    assert catalogue.along_route(route, corridor_miles=10) == []


def test_stations_sharing_a_city_point_are_ordered_by_price_then_id(route):
    catalogue = StationCatalogue(
        [
            station(30, -99.0, LATITUDE, price=3.2),
            station(10, -99.0, LATITUDE, price=3.1),
            station(20, -99.0, LATITUDE, price=3.1),
        ]
    )
    found = catalogue.along_route(route, corridor_miles=10)
    assert [s.station.opis_id for s in found] == [10, 20, 30]
    assert len({s.route_mile for s in found}) == 1


def test_degenerate_route_has_no_stations():
    catalogue = StationCatalogue([station(1, -99.0, LATITUDE)])
    route = Route(0.0, 0.0, [(-99.0, LATITUDE), (-99.0, LATITUDE)])
    assert catalogue.along_route(route, corridor_miles=10) == []


def test_catalogue_loads_prepared_csv(settings):
    catalogue = StationCatalogue.from_csv(settings.DATA_DIR / "stations.csv")
    assert len(catalogue.stations) == len(catalogue.latitudes) > 6000
    assert {s.coordinate_precision for s in catalogue.stations} == {"city"}
    assert all(2 < s.price < 7 for s in catalogue.stations)
