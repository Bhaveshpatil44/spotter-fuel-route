import pytest
import requests

from fuel_route.geocoding import Location
from fuel_route.routing import (
    NoRouteFound,
    RoutingTimeout,
    RoutingUnavailable,
    fetch_route,
)

CHICAGO = Location("Chicago, IL", "Chicago, IL", 41.837, -87.685, "gazetteer")
DENVER = Location("Denver, CO", "Denver, CO", 39.762, -104.876, "gazetteer")
ROUTE_URL = "https://router.project-osrm.org/route/v1/driving/-87.685,41.837;-104.876,39.762"


def osrm_body(coordinates=None, distance=1609344.0, duration=36000.0):
    return {
        "code": "Ok",
        "routes": [
            {
                "distance": distance,
                "duration": duration,
                "geometry": {
                    "type": "LineString",
                    "coordinates": coordinates or [[-87.685, 41.837], [-104.876, 39.762]],
                },
            }
        ],
    }


def test_single_request_returns_distance_duration_and_geometry(http):
    http.get(ROUTE_URL, json=osrm_body())

    route = fetch_route(CHICAGO, DENVER)

    assert route.distance_miles == pytest.approx(1000.0)
    assert route.duration_seconds == 36000.0
    assert route.coordinates == [(-87.685, 41.837), (-104.876, 39.762)]
    assert len(http.calls) == 1
    url = http.calls[0].request.url
    assert "overview=full" in url and "geometries=geojson" in url
    assert "alternatives=false" in url and "steps=false" in url


@pytest.mark.parametrize("code", ["NoRoute", "NoSegment"])
def test_no_route_is_reported_separately(code, http):
    http.get(ROUTE_URL, status=400, json={"code": code, "message": "Impossible route"})
    with pytest.raises(NoRouteFound):
        fetch_route(CHICAGO, DENVER)


def test_timeout_is_reported_as_timeout(http):
    http.get(ROUTE_URL, body=requests.Timeout())
    with pytest.raises(RoutingTimeout):
        fetch_route(CHICAGO, DENVER)


@pytest.mark.parametrize(
    "failure",
    [
        {"body": requests.ConnectionError()},
        {"status": 502, "body": "Bad gateway"},
        {"status": 429, "json": {"code": "TooBig"}},
        {"json": {"code": "Ok", "routes": []}},
        {"json": {"code": "Ok", "routes": [{"distance": 1, "duration": 1}]}},
        {"json": osrm_body(coordinates=[[-87.685, 41.837]])},
        {"json": osrm_body(distance="NaN")},
        {"body": "<html>maintenance</html>"},
    ],
)
def test_provider_errors_and_malformed_responses_are_unavailable(failure, http):
    http.get(ROUTE_URL, **failure)
    with pytest.raises(RoutingUnavailable) as error:
        fetch_route(CHICAGO, DENVER)
    assert not isinstance(error.value, RoutingTimeout)
