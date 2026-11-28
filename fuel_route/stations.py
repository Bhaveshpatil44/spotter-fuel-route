import csv
import hashlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np
from django.conf import settings

from .geometry import cumulative_miles, project_onto_polyline, thin_polyline
from .routing import Route

ROUTE_SAMPLE_SPACING_MILES = 0.5
DESTINATION_TOLERANCE_MILES = 0.01


@dataclass(frozen=True)
class Station:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    latitude: float
    longitude: float
    coordinate_precision: str
    price: float


@dataclass(frozen=True)
class RouteStation:
    station: Station
    route_mile: float
    distance_from_route_miles: float


class StationCatalogue:
    def __init__(self, stations: list[Station], version: str = ""):
        self.stations = stations
        self.version = version
        self.latitudes = np.array([s.latitude for s in stations], dtype=float)
        self.longitudes = np.array([s.longitude for s in stations], dtype=float)

    @classmethod
    def from_csv(cls, path: Path) -> "StationCatalogue":
        version = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        with path.open(encoding="utf-8", newline="") as handle:
            stations = [
                Station(
                    opis_id=int(row["opis_id"]),
                    name=row["name"],
                    address=row["address"],
                    city=row["city"],
                    state=row["state"],
                    latitude=float(row["latitude"]),
                    longitude=float(row["longitude"]),
                    coordinate_precision=row["coordinate_precision"],
                    price=float(row["price"]),
                )
                for row in csv.DictReader(handle)
            ]
        return cls(stations, version)

    def along_route(self, route: Route, corridor_miles: float) -> list[RouteStation]:
        """Stations within `corridor_miles` of the route, ordered by route mile.

        Route miles are scaled so the destination sits at the provider's driving distance.
        Stations whose closest route point is the destination are dropped: fuel bought there
        cannot be used on this trip.
        """
        coordinates = np.asarray(route.coordinates, dtype=float)
        longitudes, latitudes = coordinates[:, 0], coordinates[:, 1]
        cumulative = cumulative_miles(longitudes, latitudes)
        if cumulative[-1] == 0 or not self.stations:
            return []

        keep = thin_polyline(cumulative, ROUTE_SAMPLE_SPACING_MILES)
        distances, miles = project_onto_polyline(
            longitudes[keep],
            latitudes[keep],
            cumulative[keep],
            self.longitudes,
            self.latitudes,
            max_distance_miles=corridor_miles,
        )
        miles *= route.distance_miles / cumulative[-1]

        inside = (distances <= corridor_miles) & (
            miles < route.distance_miles - DESTINATION_TOLERANCE_MILES
        )
        found = [
            RouteStation(self.stations[index], float(miles[index]), float(distances[index]))
            for index in np.flatnonzero(inside)
        ]
        found.sort(key=lambda s: (s.route_mile, s.station.price, s.station.opis_id))
        return found


@cache
def load_catalogue() -> StationCatalogue:
    return StationCatalogue.from_csv(settings.DATA_DIR / "stations.csv")
