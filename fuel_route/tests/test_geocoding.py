import pytest
import requests
import responses

from fuel_route.geocoding import (
    GeocodingUnavailable,
    LocationNotFound,
    LocationOutsideUSA,
    load_place_index,
    resolve_location,
)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


def nominatim_result(country="us", state_iso="US-DC", lat="38.8977", lon="-77.0365"):
    return [
        {
            "lat": lat,
            "lon": lon,
            "display_name": "1600 Pennsylvania Avenue NW, Washington, DC, USA",
            "address": {"country_code": country, "ISO3166-2-lvl4": state_iso},
        }
    ]


@pytest.mark.parametrize(
    "query", ["Chicago, IL", "chicago, illinois", "  Chicago ,  IL ", "Chicago, IL, USA"]
)
def test_city_and_state_resolve_locally(query, http):
    location = resolve_location(query)
    name, latitude, longitude = load_place_index()[("CHICAGO", "IL")]
    assert location.name == f"{name}, IL"
    assert (location.latitude, location.longitude) == (latitude, longitude)
    assert location.source == "gazetteer"
    assert len(http.calls) == 0


def test_abbreviated_city_names_resolve_locally(http):
    abbreviated, full = resolve_location("St. Louis, MO"), resolve_location("Saint Louis, MO")
    assert (abbreviated.name, abbreviated.latitude) == (full.name, full.latitude)
    assert resolve_location("Boise, ID").name == "Boise City, ID"
    assert len(http.calls) == 0


def test_free_form_address_uses_nominatim_once_then_cache(http):
    http.get(NOMINATIM_URL, json=nominatim_result())
    query = "1600 Pennsylvania Ave NW, Washington, DC 20500"

    first = resolve_location(query)
    second = resolve_location(query)

    assert first.source == second.source == "nominatim"
    assert (first.latitude, first.longitude) == (38.8977, -77.0365)
    assert not first.from_cache and second.from_cache
    assert len(http.calls) == 1
    request = http.calls[0].request
    assert "countrycodes=us" in request.url
    assert request.headers["User-Agent"] == "spotter-fuel-route/1.0"


def test_unknown_city_with_valid_state_falls_back_to_nominatim(http):
    http.get(NOMINATIM_URL, json=nominatim_result(state_iso="US-NJ", lat="40.9", lon="-74.1"))
    location = resolve_location("Mahwah, NJ")
    assert location.source == "nominatim"
    assert len(http.calls) == 1


def test_nominatim_without_results_is_not_found(http):
    http.get(NOMINATIM_URL, json=[])
    with pytest.raises(LocationNotFound):
        resolve_location("Nowhere At All")


@pytest.mark.parametrize(
    ("country", "state_iso"), [("ca", "CA-ON"), ("pr", "PR-SJ"), ("us", "US-ZZ")]
)
def test_non_us_results_are_rejected(country, state_iso, http):
    http.get(NOMINATIM_URL, json=nominatim_result(country=country, state_iso=state_iso))
    with pytest.raises(LocationOutsideUSA):
        resolve_location("Toronto")


@pytest.mark.parametrize("query", ["Calgary, AB", "Toronto, ON", "Tijuana, BC, USA"])
def test_non_us_region_codes_are_rejected_without_a_lookup(query, http):
    with pytest.raises(LocationOutsideUSA):
        resolve_location(query)
    assert len(http.calls) == 0


@pytest.mark.parametrize(
    "failure",
    [
        {"body": requests.Timeout()},
        {"body": requests.ConnectionError()},
        {"status": 503},
        {"body": "not json"},
    ],
)
def test_nominatim_failures_raise_unavailable(failure, http):
    http.get(NOMINATIM_URL, **failure)
    with pytest.raises(GeocodingUnavailable):
        resolve_location("Some Street Address")


def test_failed_lookups_are_not_cached(http):
    http.get(NOMINATIM_URL, status=503)
    with pytest.raises(GeocodingUnavailable):
        resolve_location("Retry Later Road")
    http.replace(responses.GET, NOMINATIM_URL, json=nominatim_result())
    assert resolve_location("Retry Later Road").source == "nominatim"
    assert len(http.calls) == 2
