import math

import numpy as np

EARTH_RADIUS_MILES = 3958.7613
MILES_PER_DEGREE = EARTH_RADIUS_MILES * math.pi / 180
_PROJECTION_CHUNK = 256


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def cumulative_miles(longitudes: np.ndarray, latitudes: np.ndarray) -> np.ndarray:
    """Great-circle distance from the first vertex to every vertex of a polyline."""
    phi = np.radians(latitudes)
    dphi = np.diff(phi)
    dlmb = np.radians(np.diff(longitudes))
    a = np.sin(dphi / 2) ** 2 + np.cos(phi[:-1]) * np.cos(phi[1:]) * np.sin(dlmb / 2) ** 2
    steps = 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
    return np.concatenate([[0.0], np.cumsum(steps)])


def thin_polyline(cumulative: np.ndarray, spacing_miles: float) -> np.ndarray:
    """Indices of vertices roughly `spacing_miles` apart, always keeping both ends."""
    steps = np.flatnonzero(np.diff(np.floor(cumulative / spacing_miles)) > 0) + 1
    return np.unique(np.concatenate([[0], steps, [len(cumulative) - 1]]))


def project_onto_polyline(
    longitudes: np.ndarray,
    latitudes: np.ndarray,
    cumulative: np.ndarray,
    point_longitudes: np.ndarray,
    point_latitudes: np.ndarray,
    max_distance_miles: float = math.inf,
) -> tuple[np.ndarray, np.ndarray]:
    """Distance (miles) from each point to the polyline and the polyline mile of the closest
    position on it.

    Each point is compared with segments in a local equirectangular frame centred on that
    point, which is accurate to well under 1% at corridor distances. With `max_distance_miles`
    set, only segments whose bounding box (widened by that distance) overlaps a chunk of nearby
    points are compared; points with no such segment get an infinite distance and NaN mile.
    """
    distances = np.full(len(point_latitudes), math.inf)
    miles = np.full(len(point_latitudes), math.nan)
    seg_lon, seg_lat = longitudes[:-1], latitudes[:-1]
    seg_dlon, seg_dlat = np.diff(longitudes), np.diff(latitudes)
    seg_start, seg_length = cumulative[:-1], np.diff(cumulative)
    seg_min_lon, seg_max_lon = (
        np.minimum(seg_lon, longitudes[1:]),
        np.maximum(seg_lon, longitudes[1:]),
    )
    seg_min_lat, seg_max_lat = (
        np.minimum(seg_lat, latitudes[1:]),
        np.maximum(seg_lat, latitudes[1:]),
    )

    lat_margin = max_distance_miles / MILES_PER_DEGREE
    widest_lat = min(np.abs(np.concatenate([latitudes, point_latitudes])).max(), 89.0)
    lon_margin = lat_margin / math.cos(math.radians(widest_lat))

    order = np.argsort(point_longitudes, kind="stable")
    for begin in range(0, len(order), _PROJECTION_CHUNK):
        chunk = order[begin : begin + _PROJECTION_CHUNK]
        segments = np.flatnonzero(
            (seg_max_lon >= point_longitudes[chunk].min() - lon_margin)
            & (seg_min_lon <= point_longitudes[chunk].max() + lon_margin)
            & (seg_max_lat >= point_latitudes[chunk].min() - lat_margin)
            & (seg_min_lat <= point_latitudes[chunk].max() + lat_margin)
        )
        if not len(segments):
            continue

        lat = point_latitudes[chunk, None]
        lon = point_longitudes[chunk, None]
        x_scale = np.cos(np.radians(lat)) * MILES_PER_DEGREE
        ax = (seg_lon[segments] - lon) * x_scale
        ay = (seg_lat[segments] - lat) * MILES_PER_DEGREE
        dx = seg_dlon[segments] * x_scale
        dy = seg_dlat[segments] * MILES_PER_DEGREE
        length_sq = dx * dx + dy * dy
        with np.errstate(invalid="ignore", divide="ignore"):
            t = np.where(length_sq > 0, -(ax * dx + ay * dy) / length_sq, 0.0)
        t = np.clip(t, 0.0, 1.0)
        offset = np.hypot(ax + t * dx, ay + t * dy)

        nearest = np.argmin(offset, axis=1)
        rows = np.arange(len(chunk))
        best = segments[nearest]
        distances[chunk] = offset[rows, nearest]
        miles[chunk] = seg_start[best] + t[rows, nearest] * seg_length[best]
    return distances, miles
