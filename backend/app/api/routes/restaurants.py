"""Public (optional-auth) restaurant discovery and menu routes."""

import math
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_clock, get_optional_current_user
from app.db.models import User
from app.db.session import get_db
from app.schemas.commerce import MenuResponse, RestaurantListResponse, RestaurantSummaryResponse
from app.services.catalog import get_restaurant_detail, get_restaurant_menu, search_restaurants

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


def _reject_user_id_override(request: Request) -> None:
    if "user_id" in request.query_params:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Supplying 'user_id' as a query parameter is not permitted.",
        )


def _validate_optional_coords(lat: float | None, lng: float | None) -> None:
    if (lat is None) != (lng is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Both 'lat' and 'lng' must be provided together, or neither.",
        )
    if lat is not None and not math.isfinite(lat):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="'lat' must be a finite number.",
        )
    if lng is not None and not math.isfinite(lng):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="'lng' must be a finite number.",
        )


@router.get("", response_model=RestaurantListResponse)
def list_restaurants(
    request: Request,
    city: str | None = Query(default=None, min_length=1, max_length=64),
    cuisine: str | None = Query(default=None, min_length=1, max_length=64),
    veg_only: bool = Query(default=False),
    max_price_band: int | None = Query(default=None, ge=1, le=4),
    max_avg_price: float | None = Query(default=None, gt=0),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, gt=0),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lng: float | None = Query(default=None, ge=-180.0, le=180.0),
    query: str | None = Query(default=None, max_length=120),
    include_closed: bool = Query(default=False),
    current_user: User | None = Depends(get_optional_current_user),
    at_time: datetime = Depends(get_clock),
    db: Session = Depends(get_db),
) -> RestaurantListResponse:
    """Search and filter restaurants (publicly browsable; optional Bearer token enriches ETA)."""
    _reject_user_id_override(request)
    _validate_optional_coords(lat, lng)
    if max_avg_price is not None and not math.isfinite(max_avg_price):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="'max_avg_price' must be a finite positive number.",
        )

    items = search_restaurants(
        db,
        at_time=at_time,
        profile=current_user.profile if current_user is not None else None,
        city=city,
        cuisine=cuisine,
        veg_only=veg_only,
        max_price_band=max_price_band,
        max_avg_price=max_avg_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        lat=lat,
        lng=lng,
        query=query,
        include_closed=include_closed,
    )
    return RestaurantListResponse(items=items, total=len(items))


@router.get("/{restaurant_id}", response_model=RestaurantSummaryResponse)
def get_restaurant(
    restaurant_id: str,
    request: Request,
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lng: float | None = Query(default=None, ge=-180.0, le=180.0),
    current_user: User | None = Depends(get_optional_current_user),
    at_time: datetime = Depends(get_clock),
    db: Session = Depends(get_db),
) -> RestaurantSummaryResponse:
    """Return details for a single restaurant, or 404 if not found."""
    _reject_user_id_override(request)
    _validate_optional_coords(lat, lng)

    detail = get_restaurant_detail(
        db,
        restaurant_id=restaurant_id,
        at_time=at_time,
        profile=current_user.profile if current_user is not None else None,
        lat=lat,
        lng=lng,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Restaurant '{restaurant_id}' not found.",
        )
    return detail


@router.get("/{restaurant_id}/menu", response_model=MenuResponse)
def list_restaurant_menu(
    restaurant_id: str,
    request: Request,
    veg_type: Literal["veg", "egg", "nonveg"] | None = Query(default=None),
    jain_only: bool = Query(default=False),
    max_price: int | None = Query(default=None, gt=0),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    exclude_allergens: list[str] | None = Query(default=None),
    compatible_only: bool = Query(default=False),
    current_user: User | None = Depends(get_optional_current_user),
    at_time: datetime = Depends(get_clock),
    db: Session = Depends(get_db),
) -> MenuResponse:
    """Return a restaurant's menu with explicit filters and optional profile compatibility."""
    _reject_user_id_override(request)

    if compatible_only and current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is required when compatible_only=true.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    menu = get_restaurant_menu(
        db,
        restaurant_id=restaurant_id,
        at_time=at_time,
        profile=current_user.profile if current_user is not None else None,
        veg_type=veg_type,
        jain_only=jain_only,
        max_price=max_price,
        max_spice=max_spice,
        min_rating=min_rating,
        exclude_allergens=exclude_allergens,
        compatible_only=compatible_only,
    )
    if menu is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Restaurant '{restaurant_id}' not found.",
        )
    return menu
