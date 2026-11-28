from django.urls import path
from django.views.generic import RedirectView

from .views import FuelRouteView, fuel_route_map

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="fuel-route-map"), name="home"),
    path("api/v1/fuel-route/", FuelRouteView.as_view(), name="fuel-route"),
    path("fuel-route/map/", fuel_route_map, name="fuel-route-map"),
]
