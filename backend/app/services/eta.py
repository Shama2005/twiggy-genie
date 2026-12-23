"""Transparent delivery ETA estimation (Haversine travel + prep + handoff).

NOTE ON ASSUMPTIONS (not provided by the challenge dataset):
- Assumed urban delivery speed: 20.0 km/h.
- Assumed pickup/handoff buffer: 5 minutes.
- City centroid coordinates below are averages computed from the 20 dataset
  restaurants per city in `data/raw/restaurants.json`, used only as an
  approximate fallback when a user's exact lat/lng are missing.
"""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

EARTH_RADIUS_KM = 6371.0088
DEFAULT_URBAN_SPEED_KMH = 20.0
DEFAULT_HANDOFF_BUFFER_MINUTES = 5

ETABasis = Literal[
    "user_coordinates",
    "city_centroid_fallback",
    "prep_only_missing_location",
]

# Computed centroids from data/raw/restaurants.json (20 restaurants per city).
CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "bengaluru": (12.96801, 77.58710),
    "chennai": (13.06893, 80.27467),
    "delhi": (28.62248, 77.21457),
    "hyderabad": (17.38923, 78.48036),
    "mumbai": (19.05897, 72.87822),
    "pune": (18.51159, 73.87447),
}


@dataclass(frozen=True)
class ETAResult:
    """Breakdown of an estimated delivery time for transparent API & MCP responses."""

    prep_minutes: int
    distance_km: float | None
    travel_minutes: int | None
    handoff_minutes: int
    eta_minutes: int
    eta_basis: ETABasis
    is_estimated_location: bool


def _require_finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a real number, got {type(value).__name__}: {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number, got {value!r}")
    return float(value)


def _require_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer, got {type(value).__name__}: {value!r}")
    return value


def _validate_coords(lat: float, lng: float, label: str) -> None:
    lat_val = _require_finite_number(lat, f"{label} latitude")
    lng_val = _require_finite_number(lng, f"{label} longitude")
    if not (-90.0 <= lat_val <= 90.0):
        raise ValueError(f"{label} latitude out of range [-90, 90]: {lat}")
    if not (-180.0 <= lng_val <= 180.0):
        raise ValueError(f"{label} longitude out of range [-180, 180]: {lng}")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    _validate_coords(lat1, lng1, "origin")
    _validate_coords(lat2, lng2, "destination")

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    # Clamp to [0, 1] to guard against floating-point overshoot near antipodes.
    c = 2.0 * math.atan2(math.sqrt(min(1.0, a)), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def estimate_travel_minutes(
    distance_km: float,
    *,
    speed_kmh: float = DEFAULT_URBAN_SPEED_KMH,
) -> int:
    """Convert distance in km to integer travel minutes (rounded up conservatively)."""
    dist = _require_finite_number(distance_km, "distance_km")
    speed = _require_finite_number(speed_kmh, "speed_kmh")
    if dist < 0:
        raise ValueError(f"distance_km cannot be negative: {distance_km}")
    if speed <= 0:
        raise ValueError(f"speed_kmh must be positive: {speed_kmh}")
    if dist == 0:
        return 0
    return math.ceil((dist / speed) * 60.0)


def median_prep_minutes(prep_times: Sequence[int]) -> int:
    """Return conservative integer median preparation time across a restaurant's menu."""
    if not prep_times:
        raise ValueError("prep_times must not be empty.")
    validated = [_require_int(t, "prep_minutes") for t in prep_times]
    if any(t <= 0 for t in validated):
        raise ValueError("All prep times must be positive integers.")
    return math.ceil(statistics.median(validated))


def max_prep_minutes(prep_times: Sequence[int]) -> int:
    """Return maximum preparation time among dishes selected in a cart."""
    if not prep_times:
        raise ValueError("prep_times must not be empty.")
    validated = [_require_int(t, "prep_minutes") for t in prep_times]
    if any(t <= 0 for t in validated):
        raise ValueError("All prep times must be positive integers.")
    return max(validated)


def resolve_city_centroid(city: str | None) -> tuple[float, float] | None:
    """Look up the dataset-derived approximate centroid for a known city."""
    if not city:
        return None
    return CITY_CENTROIDS.get(city.strip().lower())


def estimate_eta(
    *,
    restaurant_lat: float,
    restaurant_lng: float,
    prep_minutes: int,
    user_lat: float | None = None,
    user_lng: float | None = None,
    user_city: str | None = None,
    speed_kmh: float = DEFAULT_URBAN_SPEED_KMH,
    handoff_buffer_minutes: int = DEFAULT_HANDOFF_BUFFER_MINUTES,
) -> ETAResult:
    """Compute delivery ETA with explicit provenance (`eta_basis`).

    - Both `user_lat` and `user_lng` provided -> `user_coordinates` (actual coords).
    - Missing user coords + known `user_city` -> `city_centroid_fallback` (approx).
    - Missing user coords + unknown/empty city -> `prep_only_missing_location`
      (no invented distance or travel estimate).
    """
    prep = _require_int(prep_minutes, "prep_minutes")
    handoff = _require_int(handoff_buffer_minutes, "handoff_buffer_minutes")
    speed = _require_finite_number(speed_kmh, "speed_kmh")
    if prep <= 0:
        raise ValueError(f"prep_minutes must be positive: {prep_minutes}")
    if handoff < 0:
        raise ValueError(f"handoff_buffer_minutes cannot be negative: {handoff_buffer_minutes}")
    if speed <= 0:
        raise ValueError(f"speed_kmh must be positive: {speed_kmh}")
    _validate_coords(restaurant_lat, restaurant_lng, "restaurant")

    if (user_lat is None) != (user_lng is None):
        raise ValueError("Both user_lat and user_lng must be provided together, or neither.")

    if user_lat is not None and user_lng is not None:
        distance = haversine_km(restaurant_lat, restaurant_lng, user_lat, user_lng)
        travel = estimate_travel_minutes(distance, speed_kmh=speed)
        return ETAResult(
            prep_minutes=prep,
            distance_km=round(distance, 2),
            travel_minutes=travel,
            handoff_minutes=handoff,
            eta_minutes=prep + travel + handoff,
            eta_basis="user_coordinates",
            is_estimated_location=False,
        )

    centroid = resolve_city_centroid(user_city)
    if centroid is not None:
        distance = haversine_km(restaurant_lat, restaurant_lng, centroid[0], centroid[1])
        travel = estimate_travel_minutes(distance, speed_kmh=speed)
        return ETAResult(
            prep_minutes=prep,
            distance_km=round(distance, 2),
            travel_minutes=travel,
            handoff_minutes=handoff,
            eta_minutes=prep + travel + handoff,
            eta_basis="city_centroid_fallback",
            is_estimated_location=True,
        )

    return ETAResult(
        prep_minutes=prep,
        distance_km=None,
        travel_minutes=None,
        handoff_minutes=0,
        eta_minutes=prep,
        eta_basis="prep_only_missing_location",
        is_estimated_location=True,
    )
