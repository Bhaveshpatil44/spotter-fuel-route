import logging
import math
import time
from dataclasses import dataclass

import requests
from django.conf import settings

from .geocoding import Location

logger = logging.getLogger(__name__)

OSRM_TIMEOUT = (3.05, 15)
METERS_PER_MILE = 1609.344
NO_ROUTE_CODES = {"NoRoute", "NoSegment"}


@dataclass(frozen=True)
class Route:
    distance_miles: float
    duration_seconds: float
    coordinates: list[tuple[float, float]]  # (longitude, latitude), GeoJSON order


class RoutingUnavailable(Exception):
    pass


class RoutingTimeout(RoutingUnavailable):
    pass


class NoRouteFound(Exception):
    pass


def fetch_route(start: Location, finish: Location) -> Route:
    """One OSRM request returning distance, duration and the full route geometry."""
    waypoints = f"{start.longitude},{start.latitude};{finish.longitude},{finish.latitude}"
    started = time.perf_counter()
    try:
        response = requests.get(
            f"{settings.OSRM_BASE_URL}/route/v1/driving/{waypoints}",
            params={
                "overview": "full",
                "geometries": "geojson",
                "steps": "false",
                "alternatives": "false",
            },
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=OSRM_TIMEOUT,
        )
    except requests.Timeout as error:
        logger.warning("OSRM timed out for %s", waypoints)
        raise RoutingTimeout("The routing service did not respond in time") from error
    except requests.RequestException as error:
        logger.warning("OSRM request failed for %s: %s", waypoints, error)
        raise RoutingUnavailable("The routing service is unavailable") from error

    try:
        body = response.json()
    except ValueError:
        body = {}
    code = body.get("code") if isinstance(body, dict) else None
    if code in NO_ROUTE_CODES:
        raise NoRouteFound("No drivable route exists between these locations")
    if response.status_code != 200 or code != "Ok":
        logger.warning("OSRM returned HTTP %s, code %r", response.status_code, code)
        raise RoutingUnavailable("The routing service returned an error")

    route = _parse_route(body)
    logger.info(
        "OSRM route %.1f mi, %d points in %.0f ms",
        route.distance_miles,
        len(route.coordinates),
        (time.perf_counter() - started) * 1000,
    )
    return route


def _parse_route(body: dict) -> Route:
    try:
        best = body["routes"][0]
        distance = float(best["distance"]) / METERS_PER_MILE
        duration = float(best["duration"])
        coordinates = [(float(lon), float(lat)) for lon, lat in best["geometry"]["coordinates"]]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise RoutingUnavailable("The routing service returned an unexpected response") from error
    if len(coordinates) < 2 or not all(math.isfinite(v) for v in (distance, duration)):
        raise RoutingUnavailable("The routing service returned an unexpected response")
    return Route(distance, duration, coordinates)
