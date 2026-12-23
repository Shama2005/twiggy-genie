"""Unit tests for Phase 2B Checkpoint 1 pure helpers: hours, ETA, and safety."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services.eta import (
    CITY_CENTROIDS,
    estimate_eta,
    estimate_travel_minutes,
    haversine_km,
    max_prep_minutes,
    median_prep_minutes,
    resolve_city_centroid,
)
from app.services.hours import check_restaurant_availability, is_within_open_hours, parse_open_hours
from app.services.safety import (
    evaluate_allergen_safety,
    evaluate_diet_compatibility,
    evaluate_dish_safety,
    normalize_allergen_name,
)

IST = ZoneInfo("Asia/Kolkata")


# --- Opening hours tests ---


def test_normal_open_hours_boundaries() -> None:
    # 10:00-23:00 IST: [open, close)
    assert is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 9, 59, tzinfo=IST)) is False
    assert is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 10, 0, tzinfo=IST)) is True
    assert is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 15, 30, tzinfo=IST)) is True
    assert is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 22, 59, tzinfo=IST)) is True
    assert is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 23, 0, tzinfo=IST)) is False


def test_overnight_open_hours_wraparound() -> None:
    # 18:00-02:00 IST crosses midnight
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 23, 17, 59, tzinfo=IST)) is False
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 23, 18, 0, tzinfo=IST)) is True
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 23, 23, 45, tzinfo=IST)) is True
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 24, 0, 0, tzinfo=IST)) is True
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 24, 1, 59, tzinfo=IST)) is True
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 24, 2, 0, tzinfo=IST)) is False
    assert is_within_open_hours("18:00-02:00", at_time=datetime(2026, 12, 24, 12, 0, tzinfo=IST)) is False


def test_full_day_open_hours_is_open_all_day() -> None:
    assert is_within_open_hours("00:00-00:00", at_time=datetime(2026, 12, 23, 3, 15, tzinfo=IST)) is True
    assert is_within_open_hours("00:00-00:00", at_time=datetime(2026, 12, 23, 0, 0, tzinfo=IST)) is True


@pytest.mark.parametrize("equal_hours", ["10:00-10:00", "12:00-12:00", "23:30-23:30"])
def test_non_midnight_equal_open_hours_rejected(equal_hours: str) -> None:
    with pytest.raises(ValueError, match="ambiguous"):
        parse_open_hours(equal_hours)


def test_utc_timestamp_is_converted_to_ist() -> None:
    # 04:30 UTC == 10:00 IST (opening boundary)
    utc_open = datetime(2026, 12, 23, 4, 30, tzinfo=timezone.utc)
    utc_before = datetime(2026, 12, 23, 4, 29, tzinfo=timezone.utc)

    assert is_within_open_hours("10:00-23:00", at_time=utc_before) is False
    result = check_restaurant_availability(is_open=True, open_hours="10:00-23:00", at_time=utc_open)
    assert result.is_available_now is True
    assert result.checked_at_ist.utcoffset().total_seconds() == 5.5 * 3600
    assert result.checked_at_ist.hour == 10
    assert result.checked_at_ist.minute == 0


def test_is_open_false_always_overrides_schedule() -> None:
    midday = datetime(2026, 12, 23, 13, 0, tzinfo=IST)
    res = check_restaurant_availability(is_open=False, open_hours="10:00-23:00", at_time=midday)
    assert res.is_open_flag is False
    assert res.within_open_hours is True
    assert res.is_available_now is False
    assert res.reason == "restaurant_marked_closed"


def test_is_open_true_outside_hours_reports_closed() -> None:
    early = datetime(2026, 12, 23, 6, 0, tzinfo=IST)
    res = check_restaurant_availability(is_open=True, open_hours="10:00-23:00", at_time=early)
    assert res.is_open_flag is True
    assert res.within_open_hours is False
    assert res.is_available_now is False
    assert res.reason == "outside_open_hours"


@pytest.mark.parametrize(
    "bad_hours",
    ["", "10:00", "25:00-23:00", "10:60-23:00", "10:00 - 23:00", "open"],
)
def test_invalid_open_hours_rejected(bad_hours: str) -> None:
    with pytest.raises(ValueError):
        parse_open_hours(bad_hours)


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        is_within_open_hours("10:00-23:00", at_time=datetime(2026, 12, 23, 12, 0))


# --- ETA tests ---


def test_haversine_distance_known_values() -> None:
    # Zero distance
    assert haversine_km(12.9716, 77.5946, 12.9716, 77.5946) == pytest.approx(0.0, abs=1e-6)
    # ~1 degree of latitude is ~111.19 km
    assert haversine_km(12.0, 77.0, 13.0, 77.0) == pytest.approx(111.195, abs=0.1)


def test_travel_time_rounds_up_conservatively() -> None:
    assert estimate_travel_minutes(0.0) == 0
    # 5 km at 20 km/h = 15 min
    assert estimate_travel_minutes(5.0, speed_kmh=20.0) == 15
    # 5.1 km at 20 km/h = 15.3 min -> ceil 16 min
    assert estimate_travel_minutes(5.1, speed_kmh=20.0) == 16


def test_prep_time_aggregations() -> None:
    assert median_prep_minutes([10, 15, 20]) == 15
    # median([10, 15, 20, 30]) = 17.5 -> ceil 18
    assert median_prep_minutes([10, 15, 20, 30]) == 18
    assert max_prep_minutes([10, 25, 15]) == 25

    with pytest.raises(ValueError):
        median_prep_minutes([])
    with pytest.raises(ValueError):
        max_prep_minutes([10, 0])


def test_eta_with_user_coordinates() -> None:
    res = estimate_eta(
        restaurant_lat=12.9716,
        restaurant_lng=77.5946,
        prep_minutes=20,
        user_lat=12.9716,
        user_lng=77.5946,
    )
    assert res.eta_basis == "user_coordinates"
    assert res.is_estimated_location is False
    assert res.distance_km == 0.0
    assert res.travel_minutes == 0
    assert res.handoff_minutes == 5
    assert res.eta_minutes == 25  # prep 20 + travel 0 + handoff 5


def test_eta_missing_user_coords_uses_city_centroid_fallback() -> None:
    assert resolve_city_centroid("  Bengaluru ") == CITY_CENTROIDS["bengaluru"]
    res = estimate_eta(
        restaurant_lat=13.04221,
        restaurant_lng=77.61355,
        prep_minutes=15,
        user_city="Bengaluru",
    )
    assert res.eta_basis == "city_centroid_fallback"
    assert res.is_estimated_location is True
    assert res.distance_km is not None and res.distance_km > 0
    assert res.travel_minutes is not None and res.travel_minutes > 0
    assert res.handoff_minutes == 5
    assert res.eta_minutes == res.prep_minutes + res.travel_minutes + res.handoff_minutes


def test_eta_unknown_city_and_no_coords_does_not_invent_distance() -> None:
    res = estimate_eta(
        restaurant_lat=13.04221,
        restaurant_lng=77.61355,
        prep_minutes=18,
        user_city="UnknownCity",
    )
    assert res.eta_basis == "prep_only_missing_location"
    assert res.is_estimated_location is True
    assert res.distance_km is None
    assert res.travel_minutes is None
    assert res.handoff_minutes == 0
    assert res.eta_minutes == 18


def test_eta_rejects_partial_coordinates() -> None:
    with pytest.raises(ValueError, match="together"):
        estimate_eta(
            restaurant_lat=12.97,
            restaurant_lng=77.59,
            prep_minutes=15,
            user_lat=12.98,
            user_lng=None,
        )


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
def test_eta_rejects_nan_and_infinite_values(bad_val: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        haversine_km(bad_val, 77.59, 12.97, 77.59)
    with pytest.raises(ValueError, match="finite"):
        haversine_km(12.97, bad_val, 12.97, 77.59)
    with pytest.raises(ValueError, match="finite"):
        estimate_travel_minutes(bad_val)
    with pytest.raises(ValueError, match="finite"):
        estimate_travel_minutes(5.0, speed_kmh=bad_val)
    with pytest.raises(ValueError, match="finite"):
        estimate_eta(
            restaurant_lat=12.97,
            restaurant_lng=77.59,
            prep_minutes=15,
            speed_kmh=bad_val,
        )


@pytest.mark.parametrize(
    ("lat", "lng"),
    [(90.1, 77.0), (-90.1, 77.0), (12.0, 180.1), (12.0, -180.1)],
)
def test_eta_rejects_out_of_range_coordinates(lat: float, lng: float) -> None:
    with pytest.raises(ValueError, match="out of range"):
        haversine_km(lat, lng, 12.97, 77.59)


def test_eta_rejects_invalid_speed_distance_prep_and_handoff() -> None:
    with pytest.raises(ValueError, match="negative"):
        estimate_travel_minutes(-1.0)
    with pytest.raises(ValueError, match="positive"):
        estimate_travel_minutes(5.0, speed_kmh=0.0)
    with pytest.raises(ValueError, match="positive"):
        estimate_travel_minutes(5.0, speed_kmh=-15.0)
    with pytest.raises(ValueError, match="positive"):
        estimate_eta(restaurant_lat=12.97, restaurant_lng=77.59, prep_minutes=0)
    with pytest.raises(ValueError, match="positive"):
        estimate_eta(restaurant_lat=12.97, restaurant_lng=77.59, prep_minutes=-5)
    with pytest.raises(ValueError, match="negative"):
        estimate_eta(
            restaurant_lat=12.97,
            restaurant_lng=77.59,
            prep_minutes=15,
            handoff_buffer_minutes=-1,
        )


@pytest.mark.parametrize("flag", [True, False])
def test_eta_rejects_boolean_numeric_inputs(flag: bool) -> None:
    with pytest.raises(ValueError, match="real number"):
        haversine_km(flag, 77.59, 12.97, 77.59)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="real number"):
        estimate_travel_minutes(flag)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="real number"):
        estimate_travel_minutes(5.0, speed_kmh=flag)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="integer"):
        median_prep_minutes([10, flag])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="integer"):
        max_prep_minutes([flag])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="integer"):
        estimate_eta(restaurant_lat=12.97, restaurant_lng=77.59, prep_minutes=flag)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="integer"):
        estimate_eta(
            restaurant_lat=12.97,
            restaurant_lng=77.59,
            prep_minutes=15,
            handoff_buffer_minutes=flag,  # type: ignore[arg-type]
        )


# --- Safety tests ---


@pytest.mark.parametrize(
    ("diet", "veg_type", "jain_friendly", "expected"),
    [
        ("veg", "veg", False, True),
        ("veg", "veg", True, True),
        ("veg", "egg", False, False),
        ("veg", "nonveg", False, False),
        ("jain", "veg", True, True),
        ("jain", "veg", False, False),
        ("jain", "egg", False, False),
        ("jain", "nonveg", True, False),  # Defense in depth even if data were inconsistent
        ("eggetarian", "veg", False, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "nonveg", False, False),
        ("nonveg", "veg", False, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "nonveg", False, True),
    ],
)
def test_diet_compatibility_matrix(
    diet: str, veg_type: str, jain_friendly: bool, expected: bool
) -> None:
    ok, reason = evaluate_diet_compatibility(
        diet=diet,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
    )
    assert ok is expected
    assert (reason is None) is expected


def test_diet_compatibility_fails_closed_for_unknown_veg_type() -> None:
    ok, reason = evaluate_diet_compatibility(diet="nonveg", veg_type="mystery", jain_friendly=False)
    assert ok is False
    assert reason is not None and "unrecognized" in reason


def test_allergen_safety_blocks_matches_and_normalizes_case() -> None:
    safe, matched, reason, warning = evaluate_allergen_safety(
        user_allergens=["Peanut", "  SHELLFISH "],
        dish_allergens=["shellfish", "dairy"],
        allergens_known=True,
    )
    assert safe is False
    assert matched == ("shellfish",)
    assert reason is not None and "shellfish" in reason
    assert warning is None


def test_unknown_allergens_fail_closed_when_user_has_declared_allergens() -> None:
    safe, matched, reason, warning = evaluate_allergen_safety(
        user_allergens=["peanut"],
        dish_allergens=[],
        allergens_known=False,
    )
    assert safe is False
    assert matched == ()
    assert reason is not None and "missing or uncertain" in reason
    assert warning is None

    # When user declared NO allergens, warn instead of blocking.
    safe_none, _, reason_none, warning_none = evaluate_allergen_safety(
        user_allergens=[],
        dish_allergens=None,
        allergens_known=False,
    )
    assert safe_none is True
    assert reason_none is None
    assert warning_none is not None


def test_evaluate_dish_safety_combines_both_checks() -> None:
    res = evaluate_dish_safety(
        diet="jain",
        user_allergens=["dairy"],
        veg_type="nonveg",
        jain_friendly=False,
        dish_allergens=["dairy", "soy"],
        allergens_known=True,
    )
    assert res.is_safe is False
    assert res.diet_compatible is False
    assert res.allergen_safe is False
    assert res.matched_allergens == ("dairy",)
    assert len(res.reasons) == 2

    safe_res = evaluate_dish_safety(
        diet="jain",
        user_allergens=["peanut"],
        veg_type="veg",
        jain_friendly=True,
        dish_allergens=["dairy"],
        allergens_known=True,
    )
    assert safe_res.is_safe is True
    assert safe_res.reasons == ()
    assert safe_res.warnings == ()


@pytest.mark.parametrize(
    "variant",
    ["tree nut", "tree-nut", "tree_nut", "  Tree   Nut  ", "TREE--NUT"],
)
def test_allergen_spelling_normalization(variant: str) -> None:
    assert normalize_allergen_name(variant) == "tree_nut"
    safe, matched, reason, warning = evaluate_allergen_safety(
        user_allergens=[variant],
        dish_allergens=["tree_nut"],
        allergens_known=True,
    )
    assert safe is False
    assert matched == ("tree_nut",)
    assert reason is not None and "tree_nut" in reason
    assert warning is None


def test_unknown_allergen_values_handled_safely() -> None:
    # Unknown declared user allergen fails closed instead of being silently ignored.
    safe_u, matched_u, reason_u, warn_u = evaluate_allergen_safety(
        user_allergens=["sesame"],
        dish_allergens=["dairy"],
        allergens_known=True,
    )
    assert safe_u is False
    assert matched_u == ()
    assert reason_u is not None and "sesame" in reason_u
    assert warn_u is None

    # Unknown dish allergen fails closed when user has declared any known allergen.
    safe_d, matched_d, reason_d, warn_d = evaluate_allergen_safety(
        user_allergens=["peanut"],
        dish_allergens=["mustard"],
        allergens_known=True,
    )
    assert safe_d is False
    assert matched_d == ()
    assert reason_d is not None and "mustard" in reason_d
    assert warn_d is None

    # Unknown dish allergen warns (does not block) when user has zero declared allergens.
    safe_none, matched_none, reason_none, warn_none = evaluate_allergen_safety(
        user_allergens=[],
        dish_allergens=["mustard"],
        allergens_known=True,
    )
    assert safe_none is True
    assert matched_none == ()
    assert reason_none is None
    assert warn_none is not None and "mustard" in warn_none
