import numpy as np
from rest_framework import serializers

from .geocoding import Location
from .geometry import cumulative_miles, thin_polyline
from .optimizer import FuelPlan, Purchase
from .routing import Route
from .stations import RouteStation

RESPONSE_GEOMETRY_SPACING_MILES = 0.5
COORDINATE_DECIMALS = 5


class TripQuerySerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200)
    finish = serializers.CharField(max_length=200)

    def validate(self, attrs):
        unknown = sorted(set(self.initial_data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError(
                {name: ["Unknown query parameter."] for name in unknown}
            )
        return attrs


def trip_payload(
    start: Location,
    finish: Location,
    route: Route,
    stations: list[RouteStation],
    fuel: FuelPlan,
    *,
    tank_gallons: float,
    mpg: float,
    corridor_miles: float,
) -> dict:
    stops = [
        _stop(sequence, purchase, stations[purchase.index])
        for sequence, purchase in enumerate(fuel.purchases, start=1)
    ]
    return {
        "trip": {
            "start": _location(start),
            "finish": _location(finish),
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 1),
        },
        "route": {
            "provider": "osrm",
            "geometry": {"type": "LineString", "coordinates": _response_geometry(route)},
        },
        "fuel_stops": stops,
        "summary": {
            "distance_miles": round(route.distance_miles, 1),
            "fuel_consumed_gallons": round(fuel.consumed_gallons, 2),
            "initial_fuel_gallons": round(fuel.start_gallons, 2),
            "fuel_purchased_gallons": round(fuel.purchased_gallons, 2),
            "arrival_fuel_gallons": round(fuel.arrival_gallons, 2),
            "stops": len(stops),
            "stations_in_corridor": len(stations),
            "en_route_fuel_cost": round(fuel.total_cost, 2),
            "initial_fuel_cost_included": False,
            "currency": "USD",
        },
        "assumptions": {
            "max_range_miles": tank_gallons * mpg,
            "mpg": mpg,
            "tank_gallons": tank_gallons,
            "initial_fuel": (
                f"Departs with a full {tank_gallons:g}-gallon tank. The cost of that initial "
                "fuel is not included in en_route_fuel_cost, which covers purchases made "
                "along the route only."
            ),
            "arrival_reserve": "None. The plan buys only what is needed to reach the finish.",
            "optimisation": (
                "Strictly minimises en-route fuel cost; small top-ups at cheap stations are "
                "kept because they lower the total."
            ),
            "station_locations": (
                "Approximate, city-level coordinates (US Census Gazetteer), not exact truck "
                "stop positions. Fuel is never bought at the origin itself."
            ),
            "corridor_miles": corridor_miles,
            "detours": "Distance from the route is reported but not added to fuel consumption.",
            "prices": (
                "Retail price per gallon from the supplied CSV; repeated observations are "
                "summarised by their median. There is no price date, so prices are not "
                "verified current prices."
            ),
        },
    }


def _stop(sequence: int, purchase: Purchase, found: RouteStation) -> dict:
    station = found.station
    return {
        "sequence": sequence,
        "opis_id": station.opis_id,
        "name": station.name,
        "address": station.address,
        "city": station.city,
        "state": station.state,
        "latitude": station.latitude,
        "longitude": station.longitude,
        "coordinate_precision": station.coordinate_precision,
        "route_mile": round(purchase.mile, 1),
        "distance_from_route_miles": round(found.distance_from_route_miles, 1),
        "price_per_gallon": purchase.price,
        "arrival_fuel_gallons": round(purchase.arrival_gallons, 2),
        "gallons": round(purchase.gallons, 2),
        "cost": round(purchase.cost, 2),
    }


def _location(location: Location) -> dict:
    return {
        "query": location.query,
        "name": location.name,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "source": location.source,
    }


def _response_geometry(route: Route) -> list[list[float]]:
    coordinates = np.asarray(route.coordinates, dtype=float)
    cumulative = cumulative_miles(coordinates[:, 0], coordinates[:, 1])
    keep = thin_polyline(cumulative, RESPONSE_GEOMETRY_SPACING_MILES)
    return np.round(coordinates[keep], COORDINATE_DECIMALS).tolist()
