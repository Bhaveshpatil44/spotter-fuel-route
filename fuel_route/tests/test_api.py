import itertools

import numpy as np
import pytest
import requests

from fuel_route.geocoding import load_place_index
from fuel_route.geometry import haversine_miles
from fuel_route.stations import Station, StationCatalogue

API = "/api/v1/fuel-route/"
MAP = "/fuel-route/map/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
METERS_PER_MILE = 1609.344
TRIP_MILES = 1000.0


def place(key, state):
    _, latitude, longitude = load_place_index()[(key, state)]
    return latitude, longitude


CHICAGO = place("CHICAGO", "IL")
DENVER = place("DENVER", "CO")
OSRM_URL = (
    "https://router.project-osrm.org/route/v1/driving/"
    f"{CHICAGO[1]},{CHICAGO[0]};{DENVER[1]},{DENVER[0]}"
)


def point_along(fraction):
    return (
        CHICAGO[0] + (DENVER[0] - CHICAGO[0]) * fraction,
        CHICAGO[1] + (DENVER[1] - CHICAGO[1]) * fraction,
    )


ROUTE_POINTS = [point_along(f) for f in np.linspace(0, 1, 801)]


def expected_mile(fraction, distance_miles=TRIP_MILES):
    """Route mile of a vertex of the mocked route, by summing great-circle steps."""

    def length(points):
        return sum(haversine_miles(*a, *b) for a, b in itertools.pairwise(points))

    return length(ROUTE_POINTS[: round(fraction * 800) + 1]) / length(ROUTE_POINTS) * distance_miles


def osrm_route(distance_miles=TRIP_MILES):
    coordinates = [[longitude, latitude] for latitude, longitude in ROUTE_POINTS]
    return {
        "code": "Ok",
        "routes": [
            {
                "distance": distance_miles * METERS_PER_MILE,
                "duration": distance_miles / 60 * 3600,
                "geometry": {"type": "LineString", "coordinates": coordinates},
            }
        ],
    }


def station(opis_id, fraction, price):
    latitude, longitude = point_along(fraction)
    return Station(
        opis_id=opis_id,
        name=f"STATION {opis_id}",
        address="I-80, EXIT 1",
        city="Somewhere",
        state="IA",
        latitude=latitude,
        longitude=longitude,
        coordinate_precision="city",
        price=price,
    )


@pytest.fixture
def catalogue(monkeypatch):
    stations = StationCatalogue(
        [
            station(1, 0.0, 1.00),
            station(2, 0.45, 3.50),
            station(3, 0.55, 3.00),
            station(4, 0.90, 3.20),
        ],
        version="test",
    )
    monkeypatch.setattr("fuel_route.planning.load_catalogue", lambda: stations)
    return stations


@pytest.fixture
def osrm(http):
    http.get(OSRM_URL, json=osrm_route())
    return http


def get_trip(client, start="Chicago, IL", finish="Denver, CO", **extra):
    return client.get(API, {"start": start, "finish": finish, **extra})


def test_plan_returns_route_stops_and_reconciled_summary(client, catalogue, osrm):
    response = get_trip(client)
    assert response.status_code == 200
    body = response.json()

    assert set(body) == {"trip", "route", "fuel_stops", "summary", "assumptions", "meta"}
    assert body["trip"]["start"]["name"] == "Chicago, IL"
    assert body["trip"]["start"]["source"] == "gazetteer"
    assert body["trip"]["distance_miles"] == TRIP_MILES
    assert body["route"]["provider"] == "osrm"
    assert body["route"]["geometry"]["type"] == "LineString"
    assert len(body["route"]["geometry"]["coordinates"]) > 100
    assert body["route"]["map_url"] == f"{MAP}?start=Chicago%2C+IL&finish=Denver%2C+CO"

    stops = body["fuel_stops"]
    assert [stop["opis_id"] for stop in stops] == [2, 3]
    assert [stop["sequence"] for stop in stops] == [1, 2]
    mile_2, mile_3 = expected_mile(0.45), expected_mile(0.55)
    gallons_2 = (mile_3 - mile_2) / 10 - (50 - mile_2 / 10)
    gallons_3 = (TRIP_MILES - mile_3) / 10
    assert [stop["route_mile"] for stop in stops] == pytest.approx([mile_2, mile_3], abs=0.1)
    assert stops[0]["gallons"] == pytest.approx(gallons_2, abs=0.01)
    assert stops[1]["gallons"] == pytest.approx(gallons_3, abs=0.01)
    assert stops[1]["arrival_fuel_gallons"] == pytest.approx(0.0, abs=0.01)
    assert {stop["coordinate_precision"] for stop in stops} == {"city"}

    summary = body["summary"]
    assert summary["fuel_consumed_gallons"] == 100.0
    assert summary["initial_fuel_gallons"] == 50.0
    assert summary["fuel_consumed_gallons"] == pytest.approx(
        summary["initial_fuel_gallons"]
        + summary["fuel_purchased_gallons"]
        - summary["arrival_fuel_gallons"],
        abs=0.02,
    )
    assert summary["en_route_fuel_cost"] == pytest.approx(
        sum(stop["cost"] for stop in stops), abs=0.01 * len(stops)
    )
    assert summary["en_route_fuel_cost"] == pytest.approx(
        gallons_2 * 3.5 + gallons_3 * 3.0, abs=0.01
    )
    assert summary["initial_fuel_cost_included"] is False
    assert summary["currency"] == "USD"
    assert summary["stations_in_corridor"] == 4
    assert body["assumptions"]["max_range_miles"] == 500
    assert body["meta"]["external_calls"] == {"routing": 1, "geocoding": 0}
    assert body["meta"]["cached"] is False
    assert len(osrm.calls) == 1


def test_station_at_the_origin_is_never_used_even_when_cheapest(client, catalogue, osrm):
    stops = get_trip(client).json()["fuel_stops"]
    assert 1 not in {stop["opis_id"] for stop in stops}
    assert all(stop["route_mile"] > 0 for stop in stops)


def test_repeated_request_is_served_from_cache_without_external_calls(client, catalogue, osrm):
    first = get_trip(client).json()
    second = get_trip(client, start="chicago,   il", finish="DENVER, CO").json()

    assert second["meta"]["cached"] is True
    assert second["meta"]["external_calls"] == {"routing": 0, "geocoding": 0}
    assert second["trip"]["start"]["query"] == "chicago, il"
    assert second["fuel_stops"] == first["fuel_stops"]
    assert len(osrm.calls) == 1


def test_differently_worded_trip_reuses_the_cached_route(client, catalogue, osrm):
    get_trip(client)
    body = get_trip(client, start="Chicago, Illinois", finish="Denver, Colorado").json()
    assert body["meta"]["cached"] is False
    assert body["meta"]["external_calls"] == {"routing": 0, "geocoding": 0}
    assert len(osrm.calls) == 1


def test_trip_within_starting_range_needs_no_stops(client, monkeypatch, http):
    monkeypatch.setattr(
        "fuel_route.planning.load_catalogue", lambda: StationCatalogue([], version="empty")
    )
    http.get(OSRM_URL, json=osrm_route(distance_miles=420))
    body = get_trip(client).json()
    assert body["fuel_stops"] == []
    assert body["summary"]["en_route_fuel_cost"] == 0
    assert body["summary"]["arrival_fuel_gallons"] == pytest.approx(8.0)


def test_infeasible_trip_reports_the_gap_and_keeps_the_route_cached(client, monkeypatch, http):
    monkeypatch.setattr(
        "fuel_route.planning.load_catalogue", lambda: StationCatalogue([], version="empty")
    )
    http.get(OSRM_URL, json=osrm_route())

    response = get_trip(client)
    retry = get_trip(client)

    assert response.status_code == 422
    assert response.json()["error"] == {
        "code": "no_feasible_fuel_plan",
        "message": "No fuel available between mile 0.0 and mile 1000.0",
        "details": {"gap_start_mile": 0.0, "gap_end_mile": 1000.0},
    }
    assert retry.status_code == 422
    assert len(http.calls) == 1


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"start": "Chicago, IL"}, "finish"),
        ({"finish": "Denver, CO"}, "start"),
        ({"start": "   ", "finish": "Denver, CO"}, "start"),
        ({"start": "x" * 201, "finish": "Denver, CO"}, "start"),
        ({"start": "Chicago, IL", "finish": "Denver, CO", "mpg": "20"}, "mpg"),
    ],
)
def test_invalid_queries_are_rejected(client, params, field, http):
    response = client.get(API, params)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert field in error["details"]
    assert len(http.calls) == 0


@pytest.mark.parametrize(
    ("start", "finish"),
    [("Chicago, IL", " chicago,  il "), ("Chicago, IL", "Chicago, Illinois")],
)
def test_same_start_and_finish_is_rejected(client, start, finish, http):
    response = get_trip(client, start=start, finish=finish)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "same_location"
    assert len(http.calls) == 0


def test_unknown_location(client, http):
    http.get(NOMINATIM_URL, json=[])
    response = get_trip(client, finish="Qwertyville Nowhere")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "location_not_found"


def test_location_outside_the_usa(client, http):
    response = get_trip(client, finish="Toronto, ON")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "location_outside_usa"
    assert len(http.calls) == 0


def test_free_form_address_counts_one_geocoding_call(client, catalogue, osrm):
    osrm.get(
        NOMINATIM_URL,
        json=[
            {
                "lat": str(DENVER[0]),
                "lon": str(DENVER[1]),
                "display_name": "Denver, Colorado, United States",
                "address": {"country_code": "us", "ISO3166-2-lvl4": "US-CO"},
            }
        ],
    )
    body = get_trip(client, finish="Denver city centre").json()
    assert body["trip"]["finish"]["source"] == "nominatim"
    assert body["meta"]["external_calls"] == {"routing": 1, "geocoding": 1}


@pytest.mark.parametrize(
    ("osrm_response", "http_status", "code"),
    [
        ({"status": 400, "json": {"code": "NoRoute"}}, 422, "no_route"),
        ({"body": requests.Timeout()}, 504, "routing_provider_timeout"),
        ({"status": 500, "body": "error"}, 502, "routing_provider_error"),
        ({"json": {"code": "Ok", "routes": []}}, 502, "routing_provider_error"),
    ],
)
def test_routing_failures_map_to_status_codes(
    client, catalogue, http, osrm_response, http_status, code
):
    http.get(OSRM_URL, **osrm_response)
    response = get_trip(client)
    assert response.status_code == http_status
    assert response.json()["error"]["code"] == code


def test_geocoding_outage_is_a_bad_gateway(client, http):
    http.get(NOMINATIM_URL, status=503)
    response = get_trip(client, finish="1600 Pennsylvania Ave NW, Washington DC")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "geocoding_provider_error"


def test_failed_route_is_not_cached(client, catalogue, http):
    http.get(OSRM_URL, status=500)
    assert get_trip(client).status_code == 502
    http.replace("GET", OSRM_URL, json=osrm_route())
    assert get_trip(client).status_code == 200
    assert len(http.calls) == 2


def test_unsupported_method_uses_the_error_format(client):
    response = client.post(API, {"start": "Chicago, IL", "finish": "Denver, CO"})
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_unexpected_errors_use_the_error_format(client, monkeypatch):
    def broken(start, finish):
        raise RuntimeError("boom")

    monkeypatch.setattr("fuel_route.views.plan_trip", broken)
    response = get_trip(client)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "boom" not in response.content.decode()


@pytest.mark.parametrize("params", [{}, {"start": "Chicago, IL", "finish": "Denver, CO"}])
def test_map_page_is_a_shell_that_calls_the_api_from_the_browser(client, http, params):
    response = client.get(MAP, params)
    assert response.status_code == 200
    content = response.content.decode()
    assert f'data-api-url="{API}"' in content
    assert 'id="start"' in content and 'id="finish"' in content
    assert "leaflet@1.9.4" in content
    assert "Approximate city-level location" in content
    assert "tiles.stadiamaps.com/tiles/alidade_smooth" in content
    assert "tile.openstreetmap.org" not in content
    assert "OpenMapTiles" in content
    assert len(http.calls) == 0


def test_map_page_lets_tile_requests_carry_the_site_origin(client):
    # Tile servers reject requests without a Referer; Django's default policy sends none.
    response = client.get(MAP)
    assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"


def test_home_redirects_to_the_map(client):
    response = client.get("/")
    assert response.status_code == 302
    assert response["Location"] == MAP
