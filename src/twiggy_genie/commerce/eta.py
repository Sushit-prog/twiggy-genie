"""ETA estimates use Haversine straight-line distance, not actual road distance."""

from __future__ import annotations

import math
from collections.abc import Iterable

URBAN_SPEED_KMH = 20.0
DISPATCH_OVERHEAD_MINUTES = 5
MIN_TRAVEL_MINUTES = 5
EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line great-circle distance in km (approximation, not road distance)."""
    if not (
        -90.0 <= lat1 <= 90.0
        and -90.0 <= lat2 <= 90.0
        and -180.0 <= lng1 <= 180.0
        and -180.0 <= lng2 <= 180.0
    ):
        raise ValueError("coordinates out of range")
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def travel_minutes(distance_km: float) -> int:
    if distance_km < 0:
        raise ValueError("distance must be non-negative")
    ride = math.ceil((distance_km / URBAN_SPEED_KMH) * 60)
    return max(MIN_TRAVEL_MINUTES, ride + DISPATCH_OVERHEAD_MINUTES)


def order_eta_minutes(
    restaurant_lat: float,
    restaurant_lng: float,
    delivery_lat: float,
    delivery_lng: float,
    prep_minutes: int,
) -> int:
    distance = haversine_km(restaurant_lat, restaurant_lng, delivery_lat, delivery_lng)
    return int(prep_minutes) + travel_minutes(distance)


def best_achievable_eta_minutes(
    restaurant_lat: float,
    restaurant_lng: float,
    delivery_lat: float,
    delivery_lng: float,
    prep_minutes_values: Iterable[int],
) -> int | None:
    preps = [int(value) for value in prep_minutes_values]
    if not preps:
        return None
    distance = haversine_km(restaurant_lat, restaurant_lng, delivery_lat, delivery_lng)
    return min(preps) + travel_minutes(distance)
