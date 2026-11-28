"""End-to-end trip planning: resolve both ends, fetch one route, pick stations, optimise fuel.

Two cache levels keep external calls down. A finished response is cached per (start, finish)
query, and the provider route is cached per pair of resolved coordinates, so a repeated or
differently-worded request for the same trip never calls the routing service again.
"""

import hashlib
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from .geocoding import Location, resolve_location
from .geometry import haversine_miles
from .optimizer import plan_fuel_stops
from .routing import Route, fetch_route
from .serializers import trip_payload
from .stations import load_catalogue

TANK_GALLONS = 50.0
MPG = 10.0
START_GALLONS = TANK_GALLONS
SAME_LOCATION_MILES = 0.5
CACHE_SECONDS = 24 * 3600

logger = logging.getLogger(__name__)


class SameLocation(Exception):
    pass


@dataclass(frozen=True)
class TripResult:
    payload: dict
    cached: bool
    routing_calls: int
    geocoding_calls: int
    elapsed_ms: float

    @property
    def meta(self) -> dict:
        return {
            "cached": self.cached,
            "external_calls": {"routing": self.routing_calls, "geocoding": self.geocoding_calls},
            "elapsed_ms": round(self.elapsed_ms, 1),
        }


def plan_trip(start_query: str, finish_query: str) -> TripResult:
    started = time.perf_counter()
    start_query, finish_query = " ".join(start_query.split()), " ".join(finish_query.split())
    if start_query.lower() == finish_query.lower():
        raise SameLocation("Start and finish are the same location")

    catalogue = load_catalogue()
    plan_key = _cache_key(
        "plan",
        start_query.lower(),
        finish_query.lower(),
        catalogue.version,
        settings.ROUTE_CORRIDOR_MILES,
        TANK_GALLONS,
        MPG,
        START_GALLONS,
    )
    payload = cache.get(plan_key)
    if payload is not None:
        payload["trip"]["start"]["query"] = start_query
        payload["trip"]["finish"]["query"] = finish_query
        return _result(payload, True, 0, 0, started)

    start, finish = resolve_location(start_query), resolve_location(finish_query)
    geocoding_calls = sum(
        location.source == "nominatim" and not location.from_cache for location in (start, finish)
    )
    separation = haversine_miles(start.latitude, start.longitude, finish.latitude, finish.longitude)
    if separation < SAME_LOCATION_MILES:
        raise SameLocation("Start and finish resolve to the same location")

    route, routing_calls = _get_route(start, finish)
    stations = catalogue.along_route(route, settings.ROUTE_CORRIDOR_MILES)
    fuel = plan_fuel_stops(
        [(station.route_mile, station.station.price) for station in stations],
        route.distance_miles,
        tank_gallons=TANK_GALLONS,
        mpg=MPG,
        start_gallons=START_GALLONS,
    )

    payload = trip_payload(
        start,
        finish,
        route,
        stations,
        fuel,
        tank_gallons=TANK_GALLONS,
        mpg=MPG,
        corridor_miles=settings.ROUTE_CORRIDOR_MILES,
    )
    cache.set(plan_key, payload, CACHE_SECONDS)
    return _result(payload, False, routing_calls, geocoding_calls, started)


def _get_route(start: Location, finish: Location) -> tuple[Route, int]:
    key = _cache_key(
        "route",
        f"{start.latitude:.6f},{start.longitude:.6f}",
        f"{finish.latitude:.6f},{finish.longitude:.6f}",
    )
    route = cache.get(key)
    if route is not None:
        return route, 0
    route = fetch_route(start, finish)
    cache.set(key, route, CACHE_SECONDS)
    return route, 1


def _result(payload, cached, routing_calls, geocoding_calls, started) -> TripResult:
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "Planned %s -> %s: cached=%s routing_calls=%d geocoding_calls=%d %.0f ms",
        payload["trip"]["start"]["name"],
        payload["trip"]["finish"]["name"],
        cached,
        routing_calls,
        geocoding_calls,
        elapsed_ms,
    )
    return TripResult(payload, cached, routing_calls, geocoding_calls, elapsed_ms)


def _cache_key(kind: str, *parts) -> str:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return f"{kind}:{digest}"
