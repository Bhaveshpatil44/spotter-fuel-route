import logging
from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import render
from django.urls import reverse
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView, exception_handler

from .geocoding import GeocodingUnavailable, LocationNotFound, LocationOutsideUSA
from .optimizer import NoFeasiblePlan
from .planning import SameLocation, plan_trip
from .routing import NoRouteFound, RoutingTimeout, RoutingUnavailable
from .serializers import TripQuerySerializer

logger = logging.getLogger(__name__)

# Checked in order, so subclasses come before their base classes.
PLANNING_ERRORS = [
    (SameLocation, status.HTTP_400_BAD_REQUEST, "same_location"),
    (LocationOutsideUSA, status.HTTP_422_UNPROCESSABLE_ENTITY, "location_outside_usa"),
    (LocationNotFound, status.HTTP_422_UNPROCESSABLE_ENTITY, "location_not_found"),
    (NoRouteFound, status.HTTP_422_UNPROCESSABLE_ENTITY, "no_route"),
    (NoFeasiblePlan, status.HTTP_422_UNPROCESSABLE_ENTITY, "no_feasible_fuel_plan"),
    (RoutingTimeout, status.HTTP_504_GATEWAY_TIMEOUT, "routing_provider_timeout"),
    (RoutingUnavailable, status.HTTP_502_BAD_GATEWAY, "routing_provider_error"),
    (GeocodingUnavailable, status.HTTP_502_BAD_GATEWAY, "geocoding_provider_error"),
]
PLANNING_EXCEPTIONS = tuple(error for error, _, _ in PLANNING_ERRORS)


def describe_planning_error(error: Exception) -> tuple[int, dict]:
    for error_type, http_status, code in PLANNING_ERRORS:
        if isinstance(error, error_type):
            details = {}
            if isinstance(error, NoFeasiblePlan):
                details = {
                    "gap_start_mile": round(error.gap_start_mile, 1),
                    "gap_end_mile": round(error.gap_end_mile, 1),
                }
            return http_status, {"code": code, "message": str(error), "details": details}
    raise error


def api_exception_handler(error, context):
    if isinstance(error, PLANNING_EXCEPTIONS):
        http_status, body = describe_planning_error(error)
        return Response({"error": body}, status=http_status)

    response = exception_handler(error, context)
    if response is None:
        logger.exception("Unhandled error while planning a trip", exc_info=error)
        body = {"code": "internal_error", "message": "Unexpected server error.", "details": {}}
        return Response({"error": body}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    if isinstance(error, exceptions.ValidationError):
        body = {"code": "invalid_request", "message": "Invalid query parameters."}
        body["details"] = response.data
    else:
        body = {"code": error.default_code, "message": str(error.detail), "details": {}}
    response.data = {"error": body}
    return response


def map_url(start: str, finish: str) -> str:
    return f"{reverse('fuel-route-map')}?{urlencode({'start': start, 'finish': finish})}"


class FuelRouteView(APIView):
    def get(self, request):
        query = TripQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        start, finish = query.validated_data["start"], query.validated_data["finish"]

        result = plan_trip(start, finish)
        payload = result.payload
        payload["route"]["map_url"] = map_url(start, finish)
        return Response({**payload, "meta": result.meta})


def fuel_route_map(request):
    """The map page. It is a static shell: the browser calls the JSON API itself."""
    tile_layer = {
        "url": settings.MAP_TILE_URL,
        "attribution": settings.MAP_TILE_ATTRIBUTION,
        "max_zoom": settings.MAP_TILE_MAX_ZOOM,
    }
    context = {"api_url": reverse("fuel-route"), "tile_layer": tile_layer}
    return render(request, "fuel_route/map.html", context)
