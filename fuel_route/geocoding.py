"""Resolve a start or finish query to a US location.

"City, ST" and "City, State" are answered from the local Census Gazetteer index without any
network call. "City, XX" with a two-letter code that is not a US state (e.g. "Toronto, ON") is
rejected locally. Anything else goes to Nominatim, restricted to the United States and cached.
"""

import csv
import hashlib
import logging
import re
from dataclasses import dataclass, replace
from functools import cache

import requests
from django.conf import settings
from django.core.cache import cache as django_cache

from .places import US_STATES, place_key, state_code

logger = logging.getLogger(__name__)

NOMINATIM_TIMEOUT = (3.05, 10)
GEOCODE_CACHE_SECONDS = 30 * 24 * 3600
_TWO_LETTER_CODE = re.compile(r"[A-Za-z]{2}")
_COUNTRY_SUFFIX = re.compile(r",?\s*(USA|US|U\.S\.A\.|United States( of America)?)\s*$", re.I)


@dataclass(frozen=True)
class Location:
    query: str
    name: str
    latitude: float
    longitude: float
    source: str
    from_cache: bool = False


class LocationNotFound(Exception):
    pass


class LocationOutsideUSA(LocationNotFound):
    pass


class GeocodingUnavailable(Exception):
    pass


@cache
def load_place_index() -> dict[tuple[str, str], tuple[str, float, float]]:
    with (settings.DATA_DIR / "us_places.csv").open(encoding="utf-8", newline="") as handle:
        return {
            (row["key"], row["state"]): (
                row["name"],
                float(row["latitude"]),
                float(row["longitude"]),
            )
            for row in csv.DictReader(handle)
        }


def resolve_location(query: str) -> Location:
    query = " ".join(query.split())
    city, comma, region = _COUNTRY_SUFFIX.sub("", query).rpartition(",")
    city, region = city.strip(), region.strip()
    if comma and city:
        code = state_code(region)
        if code:
            place = load_place_index().get((place_key(city), code))
            if place:
                name, latitude, longitude = place
                return Location(query, f"{name}, {code}", latitude, longitude, "gazetteer")
        elif _TWO_LETTER_CODE.fullmatch(region):
            raise LocationOutsideUSA(f"{region.upper()} is not a US state or DC")
    return _lookup_nominatim(query)


def _lookup_nominatim(query: str) -> Location:
    cache_key = "geocode:" + hashlib.sha256(query.lower().encode()).hexdigest()
    cached = django_cache.get(cache_key)
    if cached is not None:
        return replace(cached, query=query, from_cache=True)

    try:
        response = requests.get(
            f"{settings.NOMINATIM_BASE_URL}/search",
            params={
                "q": query,
                "format": "jsonv2",
                "countrycodes": "us",
                "addressdetails": 1,
                "limit": 1,
            },
            headers={"User-Agent": settings.HTTP_USER_AGENT},
            timeout=NOMINATIM_TIMEOUT,
        )
        response.raise_for_status()
        results = response.json()
    except (requests.RequestException, ValueError) as error:
        logger.warning("Nominatim lookup failed for %r: %s", query, error)
        raise GeocodingUnavailable("The geocoding service is unavailable") from error

    location = _parse_nominatim(query, results)
    django_cache.set(cache_key, location, GEOCODE_CACHE_SECONDS)
    return location


def _parse_nominatim(query: str, results) -> Location:
    if not isinstance(results, list) or not results:
        raise LocationNotFound(f"Could not find a US location matching {query!r}")
    result = results[0]
    address = result.get("address", {})
    state = _state_from_address(address)
    if address.get("country_code") != "us" or state is None:
        raise LocationOutsideUSA(f"{query!r} does not resolve to a location in the USA")
    try:
        latitude, longitude = float(result["lat"]), float(result["lon"])
    except (KeyError, TypeError, ValueError) as error:
        raise LocationNotFound(f"Could not find a US location matching {query!r}") from error
    return Location(query, result.get("display_name", query), latitude, longitude, "nominatim")


def _state_from_address(address: dict) -> str | None:
    iso = address.get("ISO3166-2-lvl4", "")
    if iso.startswith("US-") and iso[3:] in US_STATES:
        return iso[3:]
    return state_code(address.get("state", ""))
