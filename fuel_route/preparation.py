"""Builds the station catalogue and place index from the raw source files.

Raw inputs are read only; outputs are fully regenerated on every run.
"""

import csv
import io
import math
import statistics
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .geometry import haversine_miles
from .places import US_STATES, place_key

MIN_VALID_PRICE = 1.0
MAX_VALID_PRICE = 10.0
# Source prices carry at most 8 decimals; a median is stored at the same precision.
PRICE_DECIMALS = 8

FUEL_CSV_COLUMNS = [
    "OPIS Truckstop ID",
    "Truckstop Name",
    "Address",
    "City",
    "State",
    "Rack ID",
    "Retail Price",
]

STATION_FIELDS = [
    "opis_id",
    "name",
    "address",
    "city",
    "state",
    "latitude",
    "longitude",
    "coordinate_precision",
    "matched_place",
    "price",
    "price_min",
    "price_max",
    "price_observations",
]
PLACE_FIELDS = ["key", "state", "name", "latitude", "longitude"]

# Gazetteer names end with a lowercase legal/statistical area description ("Abbeville city",
# "Abanda CDP"). Longest first so "city and borough" wins over "borough".
_PLACE_SUFFIXES = sorted(
    [
        " city and borough",
        " metropolitan government",
        " consolidated government",
        " unified government",
        " metro government",
        " urban county",
        " municipality",
        " corporation",
        " borough",
        " village",
        " city",
        " town",
        " CDP",
    ],
    key=len,
    reverse=True,
)
_LEGAL_PREFIXES = ("Town of ", "City of ", "Village of ")
_CDP_LSAD = "57"
_CONSOLIDATED_LSADS = {"00", "CG", "MG", "UC", "UG"}
# Official names that differ from the name used in everyday addresses.
_COMMON_NAMES = {("Boise City", "ID"): "Boise"}
# Same-named places this close together (e.g. a Wisconsin city and its neighbouring village)
# describe one locality, so the largest one stands for it.
CO_LOCATED_PLACE_MILES = 10.0


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    latitude: float
    longitude: float
    land_area: int
    incorporated: bool


@dataclass
class PreparationReport:
    rows_read: int = 0
    exact_duplicates_removed: int = 0
    non_us_rows_removed: int = 0
    non_us_states: Counter = field(default_factory=Counter)
    invalid_price_rows_removed: int = 0
    station_count: int = 0
    stations_with_name_variants: int = 0
    stations_with_repeated_prices: int = 0
    matched_stations: int = 0
    unmatched_stations: int = 0
    ambiguous_stations: int = 0
    unmatched_places: Counter = field(default_factory=Counter)
    place_count: int = 0
    ambiguous_place_keys: int = 0

    @property
    def match_rate(self) -> float:
        return self.matched_stations / self.station_count if self.station_count else 0.0


def collapse_whitespace(value: str) -> str:
    return " ".join(value.split())


def common_place_name(official_name: str) -> str:
    """'Abbeville city' -> 'Abbeville', 'Town of Pecos city' -> 'Pecos'."""
    name = official_name.removesuffix(" (balance)")
    for suffix in _PLACE_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    for prefix in _LEGAL_PREFIXES:
        name = name.removeprefix(prefix)
    return name


def read_gazetteer(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as archive:
        [member] = [n for n in archive.namelist() if n.endswith(".txt")]
        text = archive.read(member).decode("utf-8")
    return list(csv.DictReader(io.StringIO(text), delimiter="|"))


def build_place_index(
    gazetteer_rows: list[dict],
) -> tuple[dict[tuple[str, str], Place], set[tuple[str, str]]]:
    """Return {(place_key, state): Place} plus the keys dropped as ambiguous.

    Consolidated city-county governments ("Nashville-Davidson metropolitan government") and the
    entries in _COMMON_NAMES also register an alias, used only when no place has that name.
    Remaining duplicates resolve to the incorporated place, then to the largest of a co-located
    group; anything else is ambiguous and left out.
    """
    primary: dict[tuple[str, str], list[Place]] = defaultdict(list)
    aliases: dict[tuple[str, str], list[Place]] = defaultdict(list)

    for row in gazetteer_rows:
        state = row["USPS"].strip()
        if state not in US_STATES:
            continue
        lsad = row["LSAD"].strip()
        name = common_place_name(row["NAME"].strip())
        place = Place(
            name=name,
            state=state,
            latitude=float(row["INTPTLAT"]),
            longitude=float(row["INTPTLONG"]),
            land_area=int(row["ALAND"]),
            incorporated=lsad != _CDP_LSAD,
        )
        primary[(place_key(name), state)].append(place)
        alias = _COMMON_NAMES.get((name, state))
        if alias is None and lsad in _CONSOLIDATED_LSADS:
            alias = name.replace("/", "-").replace(",", "-").split("-")[0].strip()
        if alias and alias != name:
            aliases[(place_key(alias), state)].append(place)

    index: dict[tuple[str, str], Place] = {}
    ambiguous: set[tuple[str, str]] = set()
    for key in sorted(primary.keys() | aliases.keys()):
        candidates = primary.get(key) or aliases[key]
        if len(candidates) > 1:
            candidates = [place for place in candidates if place.incorporated]
        if len(candidates) == 1:
            index[key] = candidates[0]
        elif candidates and _co_located(candidates):
            index[key] = max(candidates, key=lambda place: place.land_area)
        else:
            ambiguous.add(key)
    return index, ambiguous


def _co_located(places: list[Place]) -> bool:
    return all(
        haversine_miles(a.latitude, a.longitude, b.latitude, b.longitude) <= CO_LOCATED_PLACE_MILES
        for i, a in enumerate(places)
        for b in places[i + 1 :]
    )


def _parse_price(value: str) -> float | None:
    try:
        price = float(value)
    except ValueError:
        return None
    if not math.isfinite(price) or not MIN_VALID_PRICE <= price <= MAX_VALID_PRICE:
        return None
    return price


def _most_common_first_seen(values: list[str]) -> str:
    counts = Counter(values)
    best = max(counts.values())
    return next(value for value in values if counts[value] == best)


def prepare(
    fuel_csv: Path, gazetteer_zip: Path
) -> tuple[list[dict], list[dict], PreparationReport]:
    report = PreparationReport()

    with fuel_csv.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header != FUEL_CSV_COLUMNS:
            raise ValueError(f"Unexpected fuel CSV columns: {header}")
        rows = [tuple(row) for row in reader]
    report.rows_read = len(rows)

    unique_rows = list(dict.fromkeys(rows))
    report.exact_duplicates_removed = len(rows) - len(unique_rows)

    groups: dict[tuple, list[tuple[str, float]]] = defaultdict(list)
    display: dict[tuple, tuple[str, str]] = {}
    for opis_id, name, address, city, state, _rack_id, raw_price in unique_rows:
        state = state.strip().upper()
        if state not in US_STATES:
            report.non_us_rows_removed += 1
            report.non_us_states[state] += 1
            continue
        price = _parse_price(raw_price.strip())
        if price is None:
            report.invalid_price_rows_removed += 1
            continue
        address, city = collapse_whitespace(address), collapse_whitespace(city)
        identity = (int(opis_id), address.upper(), city.upper(), state)
        groups[identity].append((collapse_whitespace(name), price))
        display.setdefault(identity, (address, city))

    place_index, ambiguous_keys = build_place_index(read_gazetteer(gazetteer_zip))
    report.ambiguous_place_keys = len(ambiguous_keys)

    stations = []
    for identity in sorted(groups):
        opis_id, _, _, state = identity
        address, city = display[identity]
        observations = groups[identity]
        names = [name for name, _ in observations]
        prices = [price for _, price in observations]
        report.station_count += 1
        report.stations_with_name_variants += len(set(names)) > 1
        report.stations_with_repeated_prices += len(prices) > 1

        key = (place_key(city), state)
        place = place_index.get(key)
        if place is None:
            if key in ambiguous_keys:
                report.ambiguous_stations += 1
            else:
                report.unmatched_stations += 1
                report.unmatched_places[f"{city}, {state}"] += 1
            continue

        report.matched_stations += 1
        stations.append(
            {
                "opis_id": opis_id,
                "name": _most_common_first_seen(names),
                "address": address,
                "city": city,
                "state": state,
                "latitude": place.latitude,
                "longitude": place.longitude,
                "coordinate_precision": "city",
                "matched_place": place.name,
                "price": round(statistics.median(prices), PRICE_DECIMALS),
                "price_min": min(prices),
                "price_max": max(prices),
                "price_observations": len(prices),
            }
        )

    places = [
        {
            "key": key,
            "state": state,
            "name": place.name,
            "latitude": place.latitude,
            "longitude": place.longitude,
        }
        for (key, state), place in sorted(place_index.items(), key=lambda item: item[0][::-1])
    ]
    report.place_count = len(places)
    return stations, places, report


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
