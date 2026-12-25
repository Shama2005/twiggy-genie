"""Restaurant catalog discovery, menu filtering, and profile-aware annotations."""

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Dish, Profile, Restaurant
from app.schemas.commerce import (
    MenuDishResponse,
    MenuResponse,
    RestaurantETAInfo,
    RestaurantSummaryResponse,
)
from app.services.eta import estimate_eta, median_prep_minutes
from app.services.hours import check_restaurant_availability
from app.services.safety import (
    evaluate_allergen_safety,
    evaluate_dish_safety,
    normalize_allergen_name,
)


def parse_exclude_allergens(raw_values: list[str] | None) -> list[str]:
    """Accept repeated or comma-separated allergen query params and normalize each entry."""
    if not raw_values:
        return []
    parsed: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in raw.split(","):
            norm = normalize_allergen_name(part)
            if norm and norm not in seen:
                seen.add(norm)
                parsed.append(norm)
    return parsed


def resolve_restaurant_eta(
    *,
    restaurant: Restaurant,
    prep_minutes: int | None,
    explicit_lat: float | None = None,
    explicit_lng: float | None = None,
    profile: Profile | None = None,
) -> RestaurantETAInfo:
    """Resolve ETA using the agreed priority order without using a mismatched city centroid.

    1. Explicit query coordinates (both lat and lng).
    2. Authenticated profile coordinates (both lat and lng).
    3. Authenticated profile city centroid ONLY when profile.city matches restaurant.city.
    4. Prep-only estimate (`prep_only_missing_location`) with no invented distance/travel.
    """
    if prep_minutes is None:
        return RestaurantETAInfo(
            prep_minutes=None,
            distance_km=None,
            travel_minutes=None,
            handoff_minutes=None,
            eta_minutes=None,
            eta_basis=None,
            is_estimated_location=None,
        )

    user_lat: float | None = None
    user_lng: float | None = None
    user_city: str | None = None

    if explicit_lat is not None and explicit_lng is not None:
        user_lat, user_lng = explicit_lat, explicit_lng
    elif profile is not None and profile.lat is not None and profile.lng is not None:
        user_lat, user_lng = profile.lat, profile.lng
    elif profile is not None and (profile.city or "").strip():
        # Only fall back to city centroid when the user's city matches this restaurant's city.
        if (profile.city or "").strip().lower() == restaurant.city.strip().lower():
            user_city = profile.city

    eta = estimate_eta(
        restaurant_lat=restaurant.lat,
        restaurant_lng=restaurant.lng,
        prep_minutes=prep_minutes,
        user_lat=user_lat,
        user_lng=user_lng,
        user_city=user_city,
    )
    return RestaurantETAInfo(
        prep_minutes=eta.prep_minutes,
        distance_km=eta.distance_km,
        travel_minutes=eta.travel_minutes,
        handoff_minutes=eta.handoff_minutes,
        eta_minutes=eta.eta_minutes,
        eta_basis=eta.eta_basis,
        is_estimated_location=eta.is_estimated_location,
    )


def _build_restaurant_summary(
    *,
    restaurant: Restaurant,
    at_time: datetime,
    explicit_lat: float | None = None,
    explicit_lng: float | None = None,
    profile: Profile | None = None,
) -> RestaurantSummaryResponse:
    """Build a public RestaurantSummaryResponse from an eager-loaded Restaurant ORM object."""
    availability = check_restaurant_availability(
        is_open=restaurant.is_open,
        open_hours=restaurant.open_hours,
        at_time=at_time,
    )
    dishes = restaurant.dishes
    dish_count = len(dishes)
    if dish_count > 0:
        # Arithmetic mean across ALL dishes belonging to this restaurant (distinct from price_band).
        avg_dish_price: float | None = round(sum(d.price for d in dishes) / dish_count, 2)
        prep_minutes: int | None = median_prep_minutes([d.prep_minutes for d in dishes])
        has_veg_options = any(d.veg_type == "veg" for d in dishes)
        has_jain_options = any(d.veg_type == "veg" and d.jain_friendly for d in dishes)
    else:
        avg_dish_price = None
        prep_minutes = None
        has_veg_options = False
        has_jain_options = False

    # Reuse the single authoritative safety evaluator (zero extra SQL queries).
    compatible_dish_count: int | None = None
    if profile is not None:
        compatible_dish_count = sum(
            1
            for d in dishes
            if evaluate_dish_safety(
                diet=profile.diet,
                user_allergens=profile.allergens,
                veg_type=d.veg_type,
                jain_friendly=d.jain_friendly,
                dish_allergens=d.allergens,
                allergens_known=d.allergens_known,
            ).is_safe
        )

    eta_info = resolve_restaurant_eta(
        restaurant=restaurant,
        prep_minutes=prep_minutes,
        explicit_lat=explicit_lat,
        explicit_lng=explicit_lng,
        profile=profile,
    )

    return RestaurantSummaryResponse(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        # Untrusted dataset text returned verbatim as plain data.
        description=restaurant.description,
        description_flagged=bool(restaurant.description_flagged),
        description_flag_reasons=list(restaurant.description_flag_reasons or []),
        lat=restaurant.lat,
        lng=restaurant.lng,
        rating=restaurant.rating,
        open_hours=restaurant.open_hours,
        is_open=restaurant.is_open,
        within_open_hours=availability.within_open_hours,
        is_available_now=availability.is_available_now,
        availability_reason=availability.reason,
        price_band=restaurant.price_band,
        avg_dish_price=avg_dish_price,
        dish_count=dish_count,
        compatible_dish_count=compatible_dish_count,
        has_veg_options=has_veg_options,
        has_jain_options=has_jain_options,
        eta=eta_info,
    )


def search_restaurants(
    db: Session,
    *,
    at_time: datetime,
    profile: Profile | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price_band: int | None = None,
    max_avg_price: float | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    lat: float | None = None,
    lng: float | None = None,
    query: str | None = None,
    include_closed: bool = False,
) -> list[RestaurantSummaryResponse]:
    """Search and filter restaurants with eager-loaded dishes (2 SQL queries total)."""
    stmt = select(Restaurant).options(selectinload(Restaurant.dishes))

    if city:
        stmt = stmt.where(func.lower(Restaurant.city) == city.strip().lower())
    if cuisine:
        stmt = stmt.where(func.lower(Restaurant.cuisine) == cuisine.strip().lower())
    if max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= max_price_band)
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if not include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if query and query.strip():
        pattern = f"%{query.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Restaurant.name).like(pattern),
                func.lower(Restaurant.description).like(pattern),
            )
        )

    stmt = stmt.order_by(Restaurant.rating.desc(), Restaurant.id.asc())
    restaurants = db.scalars(stmt).all()

    results: list[RestaurantSummaryResponse] = []
    for restaurant in restaurants:
        summary = _build_restaurant_summary(
            restaurant=restaurant,
            at_time=at_time,
            explicit_lat=lat,
            explicit_lng=lng,
            profile=profile,
        )
        if not include_closed and not summary.is_available_now:
            continue
        if veg_only and not summary.has_veg_options:
            continue
        if jain_only and not summary.has_jain_options:
            continue
        if max_avg_price is not None:
            if summary.avg_dish_price is None or summary.avg_dish_price > max_avg_price:
                continue
        if max_eta_minutes is not None:
            eta = summary.eta
            # Only apply full ETA filter when location-based travel time was computed.
            # When location is missing, never exclude on a fabricated travel time; only
            # exclude if prep_minutes alone already exceeds max_eta_minutes.
            if eta.eta_basis in ("user_coordinates", "city_centroid_fallback"):
                if eta.eta_minutes is not None and eta.eta_minutes > max_eta_minutes:
                    continue
            elif eta.prep_minutes is not None and eta.prep_minutes > max_eta_minutes:
                continue

        results.append(summary)

    return results


def get_restaurant_detail(
    db: Session,
    *,
    restaurant_id: str,
    at_time: datetime,
    profile: Profile | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> RestaurantSummaryResponse | None:
    """Return a single restaurant summary or None if the restaurant does not exist."""
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id.strip())
    )
    restaurant = db.scalars(stmt).first()
    if restaurant is None:
        return None
    return _build_restaurant_summary(
        restaurant=restaurant,
        at_time=at_time,
        explicit_lat=lat,
        explicit_lng=lng,
        profile=profile,
    )


def get_restaurant_menu(
    db: Session,
    *,
    restaurant_id: str,
    at_time: datetime,
    profile: Profile | None = None,
    veg_type: str | None = None,
    jain_only: bool = False,
    max_price: int | None = None,
    max_spice: int | None = None,
    min_rating: float | None = None,
    exclude_allergens: list[str] | None = None,
    compatible_only: bool = False,
) -> MenuResponse | None:
    """Return a restaurant's menu with explicit filters and optional profile compatibility."""
    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.id == restaurant_id.strip())
    )
    restaurant = db.scalars(stmt).first()
    if restaurant is None:
        return None

    summary = _build_restaurant_summary(
        restaurant=restaurant,
        at_time=at_time,
        profile=profile,
    )
    normalized_excludes = parse_exclude_allergens(exclude_allergens)
    ordered_dishes: list[Dish] = sorted(restaurant.dishes, key=lambda d: d.id)

    items: list[MenuDishResponse] = []
    for dish in ordered_dishes:
        if veg_type is not None and dish.veg_type != veg_type:
            continue
        if jain_only and not (dish.veg_type == "veg" and dish.jain_friendly):
            continue
        if max_price is not None and dish.price > max_price:
            continue
        if max_spice is not None and dish.spice_level > max_spice:
            continue
        if min_rating is not None and dish.rating < min_rating:
            continue

        # Fail closed on unknown allergen metadata whenever exclude_allergens is requested.
        if normalized_excludes:
            excl_safe, _, _, _ = evaluate_allergen_safety(
                user_allergens=normalized_excludes,
                dish_allergens=dish.allergens,
                allergens_known=dish.allergens_known,
            )
            if not excl_safe:
                continue

        diet_compatible: bool | None = None
        allergen_safe: bool | None = None
        is_compatible: bool | None = None
        safety_reasons: list[str] = []
        safety_warnings: list[str] = []

        if profile is not None:
            safety = evaluate_dish_safety(
                diet=profile.diet,
                user_allergens=profile.allergens,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                dish_allergens=dish.allergens,
                allergens_known=dish.allergens_known,
            )
            diet_compatible = safety.diet_compatible
            allergen_safe = safety.allergen_safe
            is_compatible = safety.is_safe
            safety_reasons = list(safety.reasons)
            safety_warnings = list(safety.warnings)

            if compatible_only and not safety.is_safe:
                continue

        items.append(
            MenuDishResponse(
                id=dish.id,
                restaurant_id=dish.restaurant_id,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens),
                allergens_known=dish.allergens_known,
                price=dish.price,
                prep_minutes=dish.prep_minutes,
                rating=dish.rating,
                diet_compatible=diet_compatible,
                allergen_safe=allergen_safe,
                is_compatible=is_compatible,
                safety_reasons=safety_reasons,
                safety_warnings=safety_warnings,
            )
        )

    return MenuResponse(restaurant=summary, items=items, total=len(items))
