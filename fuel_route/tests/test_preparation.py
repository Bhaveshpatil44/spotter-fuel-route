import csv
import hashlib
import io
import zipfile

import pytest
from django.conf import settings
from django.core.management import call_command

from fuel_route.places import place_key, state_code
from fuel_route.preparation import (
    PLACE_FIELDS,
    STATION_FIELDS,
    build_place_index,
    common_place_name,
    prepare,
    write_csv,
)

GAZETTEER_HEADER = "USPS|GEOID|GEOIDFQ|ANSICODE|NAME|LSAD|FUNCSTAT|ALAND|AWATER|ALAND_SQMI|AWATER_SQMI|INTPTLAT|INTPTLONG"  # noqa: E501
FUEL_HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price"


def gazetteer_row(state, name, lsad, lat, lon, land_area=1000):
    return {
        "USPS": state,
        "NAME": name,
        "LSAD": lsad,
        "ALAND": str(land_area),
        "INTPTLAT": str(lat),
        "INTPTLONG": str(lon),
    }


def write_gazetteer(path, rows):
    lines = [GAZETTEER_HEADER]
    for row in rows:
        lines.append(
            f"{row['USPS']}|0|0|0|{row['NAME']}|{row['LSAD']}|A|{row['ALAND']}|0|0|0|"
            f"{row['INTPTLAT']}|{row['INTPTLONG']}"
        )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("gazetteer.txt", "\n".join(lines) + "\n")


def write_fuel_csv(path, lines):
    path.write_text("\n".join([FUEL_HEADER, *lines]) + "\n", encoding="utf-8")


@pytest.fixture
def sources(tmp_path):
    gazetteer = tmp_path / "gazetteer.zip"
    write_gazetteer(
        gazetteer,
        [
            gazetteer_row("OK", "Big Cabin town", "43", 36.53, -95.22),
            gazetteer_row("WI", "Tomah city", "25", 43.98, -90.50),
            gazetteer_row("MO", "St. Robert city", "25", 37.83, -92.13),
            gazetteer_row("IL", "Wilmington city", "25", 41.32, -88.16),
            gazetteer_row("IL", "Wilmington village", "47", 39.48, -90.49),
        ],
    )
    fuel = tmp_path / "fuel.csv"
    write_fuel_csv(
        fuel,
        [
            '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.10',
            '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.10',
            '7,WOODSHED BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.30',
            '7,WOODSHED OF BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.60',
            '7,WOODSHED BIG CABIN,"I-44, EXIT 283",Big Cabin,OK,307,3.20',
            '9,KWIK TRIP #796,"I-94,  EXIT 143",Tomah                ,WI,420,3.28733333',
            "10,ST ROBERT STOP,I-44 EXIT 161,Saint Robert,MO,1,3.00",
            "11,FAR AWAY,I-55 EXIT 241,Wilmington,IL,1,3.00",
            "12,NOWHERE STOP,I-10 EXIT 1,Unknownville,TX,1,3.00",
            "13,CANADA STOP,HWY 1,Calgary,AB,1,4.00",
            "14,BAD PRICE,I-80 EXIT 1,Tomah,WI,1,0",
            "15,BAD PRICE,I-80 EXIT 1,Tomah,WI,1,n/a",
        ],
    )
    return fuel, gazetteer


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Mc Kees Rocks", "McKees Rocks"),
        ("De Forest", "DeForest"),
        ("Land O Lakes", "Land O' Lakes"),
        ("St. Louis", "Saint Louis"),
        ("Ft Worth", "Fort Worth"),
        ("Mt Pleasant", "Mount Pleasant"),
        ("S Coffeyville", "South Coffeyville"),
        ("Cañon City", "Canon City"),
        ("Winston Salem", "Winston-Salem"),
        ("TOMAH   ", "Tomah"),
    ],
)
def test_place_key_treats_spelling_variants_as_equal(left, right):
    assert place_key(left) == place_key(right)


def test_place_key_keeps_distinct_names_apart():
    assert place_key("Round O") != place_key("Round")
    assert place_key("Boise City") != place_key("Boise")


def test_state_code_accepts_codes_and_names_only_for_us():
    assert state_code(" il ") == "IL"
    assert state_code("Illinois") == "IL"
    assert state_code("District of Columbia") == "DC"
    assert state_code("ON") is None
    assert state_code("PR") is None


@pytest.mark.parametrize(
    ("official", "common"),
    [
        ("Abbeville city", "Abbeville"),
        ("Abanda CDP", "Abanda"),
        ("Juneau city and borough", "Juneau"),
        ("Salt Lake City city", "Salt Lake City"),
        ("Carson City", "Carson City"),
        ("Indianapolis city (balance)", "Indianapolis"),
        ("Town of Pecos city", "Pecos"),
    ],
)
def test_common_place_name(official, common):
    assert common_place_name(official) == common


def test_place_index_prefers_incorporated_place_over_cdp():
    index, ambiguous = build_place_index(
        [
            gazetteer_row("GA", "Franklin CDP", "57", 33.0, -84.0),
            gazetteer_row("GA", "Franklin city", "25", 33.28, -85.10),
        ]
    )
    assert index[("FRANKLIN", "GA")].latitude == 33.28
    assert not ambiguous


def test_place_index_rejects_distant_same_named_places():
    index, ambiguous = build_place_index(
        [
            gazetteer_row("IL", "Wilmington city", "25", 41.32, -88.16),
            gazetteer_row("IL", "Wilmington village", "47", 39.48, -90.49),
        ]
    )
    assert ("WILMINGTON", "IL") not in index
    assert ambiguous == {("WILMINGTON", "IL")}


def test_place_index_resolves_co_located_places_to_the_largest():
    index, _ = build_place_index(
        [
            gazetteer_row("WI", "Pewaukee city", "25", 43.066, -88.244, land_area=50_000),
            gazetteer_row("WI", "Pewaukee village", "47", 43.087, -88.256, land_area=10_000),
        ]
    )
    assert index[("PEWAUKEE", "WI")].latitude == 43.066


def test_place_index_aliases_never_override_real_places():
    nashville = "Nashville-Davidson metropolitan government (balance)"
    louisville_metro = "Louisville/Jefferson County metro government (balance)"
    index, _ = build_place_index(
        [
            gazetteer_row("TN", nashville, "00", 36.17, -86.78),
            gazetteer_row("KY", louisville_metro, "00", 38.2, -85.7),
            gazetteer_row("KY", "Louisville city", "25", 38.25, -85.75),
            gazetteer_row("ID", "Boise City city", "25", 43.6, -116.23),
            gazetteer_row("PR", "San Juan zona urbana", "62", 18.4, -66.06),
        ]
    )
    assert index[("NASHVILLE", "TN")].name == "Nashville-Davidson"
    assert index[("LOUISVILLE", "KY")].name == "Louisville"
    assert index[("BOISE", "ID")].name == "Boise City"
    assert not any(state == "PR" for _, state in index)


def test_prepare_cleans_aggregates_and_matches(sources):
    stations, places, report = prepare(*sources)
    by_id = {station["opis_id"]: station for station in stations}

    assert report.rows_read == 12
    assert report.exact_duplicates_removed == 1
    assert report.non_us_rows_removed == 1
    assert report.invalid_price_rows_removed == 2
    assert report.station_count == 5
    assert report.matched_stations == 3
    assert report.unmatched_stations == 1
    assert report.ambiguous_stations == 1
    assert set(by_id) == {7, 9, 10}

    big_cabin = by_id[7]
    assert big_cabin["price"] == pytest.approx(3.25)
    assert (big_cabin["price_min"], big_cabin["price_max"]) == (3.10, 3.60)
    assert big_cabin["price_observations"] == 4
    assert big_cabin["name"] == "WOODSHED OF BIG CABIN"
    assert (big_cabin["latitude"], big_cabin["longitude"]) == (36.53, -95.22)
    assert big_cabin["coordinate_precision"] == "city"

    tomah = by_id[9]
    assert tomah["city"] == "Tomah"
    assert tomah["address"] == "I-94, EXIT 143"
    assert tomah["price"] == 3.28733333

    assert by_id[10]["matched_place"] == "St. Robert"
    assert {place["key"] for place in places} >= {"BIGCABIN", "TOMAH", "SAINTROBERT"}


def test_unexpected_fuel_csv_columns_are_rejected(tmp_path, sources):
    _, gazetteer = sources
    fuel = tmp_path / "reordered.csv"
    fuel.write_text("Truckstop Name,OPIS Truckstop ID,Address,City,State,Rack ID,Retail Price\n")
    with pytest.raises(ValueError, match="Unexpected fuel CSV columns"):
        prepare(fuel, gazetteer)


def test_name_ties_resolve_to_first_seen(tmp_path, sources):
    _, gazetteer = sources
    fuel = tmp_path / "tie.csv"
    write_fuel_csv(
        fuel,
        [
            "9,BETA STOP,I-94 EXIT 143,Tomah,WI,420,3.00",
            "9,ALPHA STOP,I-94 EXIT 143,Tomah,WI,420,3.10",
            "9,BETA STOP,I-94 EXIT 143,Tomah,WI,420,3.20",
            "9,ALPHA STOP,I-94 EXIT 143,Tomah,WI,420,3.30",
        ],
    )
    [station], _, _ = prepare(fuel, gazetteer)
    assert station["name"] == "BETA STOP"
    assert station["price"] == pytest.approx(3.15)


def test_command_writes_identical_outputs_and_leaves_sources_untouched(sources, tmp_path):
    fuel, gazetteer = sources
    source_hash = hashlib.sha256(fuel.read_bytes()).hexdigest()
    out = tmp_path / "out"

    call_command(
        "prepare_stations", fuel_csv=fuel, gazetteer=gazetteer, output_dir=out, stdout=io.StringIO()
    )
    first = (out / "stations.csv").read_bytes(), (out / "us_places.csv").read_bytes()
    stdout = io.StringIO()
    call_command(
        "prepare_stations", fuel_csv=fuel, gazetteer=gazetteer, output_dir=out, stdout=stdout
    )

    assert ((out / "stations.csv").read_bytes(), (out / "us_places.csv").read_bytes()) == first
    assert hashlib.sha256(fuel.read_bytes()).hexdigest() == source_hash
    assert "matched to a place:          3 (60.00%)" in stdout.getvalue()
    header = next(csv.reader(io.StringIO(first[0].decode())))
    assert header == STATION_FIELDS


def test_committed_data_files_are_reproducible_from_raw_files(tmp_path):
    raw = settings.DATA_DIR / "raw"
    stations, places, _ = prepare(
        raw / "fuel-prices-for-be-assessment.csv", raw / "2026_Gaz_place_national.zip"
    )
    write_csv(tmp_path / "stations.csv", STATION_FIELDS, stations)
    write_csv(tmp_path / "us_places.csv", PLACE_FIELDS, places)
    for name in ("stations.csv", "us_places.csv"):
        assert (tmp_path / name).read_bytes() == (settings.DATA_DIR / name).read_bytes()
