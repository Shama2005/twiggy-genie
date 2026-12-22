"""Dataset validation and idempotent database loader."""

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Dish, Restaurant
from app.ingestion.sanitize import scan_untrusted_text
from app.schemas.dataset import RawDishRecord, RawRestaurantRecord

logger = logging.getLogger(__name__)


class DatasetValidationError(ValueError):
    """Raised when the source dataset fails schema or referential-integrity validation."""


@dataclass(frozen=True)
class IngestionReport:
    """Summary returned after loading and validating the dataset."""

    restaurants_inserted: int
    restaurants_updated: int
    dishes_inserted: int
    dishes_updated: int
    flagged_restaurant_ids: tuple[str, ...]
    closed_restaurant_ids: tuple[str, ...]
    unknown_allergen_dish_ids: tuple[str, ...]
    total_restaurants_in_db: int
    total_dishes_in_db: int


def _load_json_array(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Required dataset file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise DatasetValidationError(f"Expected JSON array in {path}, got {type(data).__name__}")
    return data


def load_and_validate_dataset(
    dataset_dir: Path,
) -> tuple[list[RawRestaurantRecord], list[RawDishRecord]]:
    """Read, schema-validate, and check referential integrity for the raw dataset files."""
    raw_restaurants = _load_json_array(dataset_dir / "restaurants.json")
    raw_dishes = _load_json_array(dataset_dir / "dishes.json")

    restaurants: list[RawRestaurantRecord] = []
    seen_restaurant_ids: set[str] = set()
    errors: list[str] = []

    for index, item in enumerate(raw_restaurants):
        try:
            record = RawRestaurantRecord.model_validate(item)
        except ValidationError as exc:
            errors.append(f"restaurants[{index}]: {exc}")
            continue
        if record.id in seen_restaurant_ids:
            errors.append(f"restaurants[{index}]: duplicate restaurant id {record.id!r}")
            continue
        seen_restaurant_ids.add(record.id)
        restaurants.append(record)

    dishes: list[RawDishRecord] = []
    seen_dish_ids: set[str] = set()

    for index, item in enumerate(raw_dishes):
        try:
            record = RawDishRecord.model_validate(item)
        except ValidationError as exc:
            errors.append(f"dishes[{index}]: {exc}")
            continue
        if record.id in seen_dish_ids:
            errors.append(f"dishes[{index}]: duplicate dish id {record.id!r}")
            continue
        if record.restaurant_id not in seen_restaurant_ids:
            errors.append(
                f"dishes[{index}]: orphan restaurant_id {record.restaurant_id!r} for dish {record.id!r}"
            )
            continue
        seen_dish_ids.add(record.id)
        dishes.append(record)

    if errors:
        preview = "\n".join(errors[:10])
        suffix = f"\n... and {len(errors) - 10} more error(s)." if len(errors) > 10 else ""
        raise DatasetValidationError(
            f"Dataset validation failed with {len(errors)} error(s):\n{preview}{suffix}"
        )

    return restaurants, dishes


def ingest_dataset(session: Session, dataset_dir: Path) -> IngestionReport:
    """Idempotently upsert validated restaurants and dishes in a single transaction."""
    restaurants, dishes = load_and_validate_dataset(dataset_dir)

    restaurants_inserted = 0
    restaurants_updated = 0
    dishes_inserted = 0
    dishes_updated = 0
    flagged_restaurant_ids: list[str] = []
    closed_restaurant_ids: list[str] = []
    unknown_allergen_dish_ids: list[str] = []

    try:
        existing_restaurants = {
            row.id: row for row in session.scalars(select(Restaurant)).all()
        }

        for rec in restaurants:
            scan = scan_untrusted_text(rec.description)
            if scan.flagged:
                flagged_restaurant_ids.append(rec.id)
                logger.warning(
                    "Flagged untrusted description on %s (%s): reasons=%s",
                    rec.id,
                    rec.name,
                    list(scan.reasons),
                )
            if not rec.is_open:
                closed_restaurant_ids.append(rec.id)

            fields = {
                "name": rec.name,
                "city": rec.city,
                "cuisine": rec.cuisine,
                "description": rec.description,
                "description_flagged": scan.flagged,
                "description_flag_reasons": list(scan.reasons),
                "lat": rec.lat,
                "lng": rec.lng,
                "rating": rec.rating,
                "open_hours": rec.open_hours,
                "is_open": rec.is_open,
                "price_band": rec.price_band,
            }

            existing = existing_restaurants.get(rec.id)
            if existing is None:
                session.add(Restaurant(id=rec.id, **fields))
                restaurants_inserted += 1
            elif any(getattr(existing, key) != val for key, val in fields.items()):
                for key, val in fields.items():
                    setattr(existing, key, val)
                restaurants_updated += 1

        # Flush restaurants first so foreign-key checks pass on fresh databases.
        session.flush()

        existing_dishes = {row.id: row for row in session.scalars(select(Dish)).all()}

        for rec in dishes:
            allergens_known = rec.allergens is not None
            allergens_list = sorted(set(rec.allergens)) if rec.allergens is not None else []
            if not allergens_known:
                unknown_allergen_dish_ids.append(rec.id)

            fields = {
                "restaurant_id": rec.restaurant_id,
                "name": rec.name,
                "veg_type": rec.veg_type,
                "jain_friendly": rec.jain_friendly,
                "spice_level": rec.spice_level,
                "allergens": allergens_list,
                "allergens_known": allergens_known,
                "price": rec.price,
                "prep_minutes": rec.prep_minutes,
                "rating": rec.rating,
            }

            existing = existing_dishes.get(rec.id)
            if existing is None:
                session.add(Dish(id=rec.id, **fields))
                dishes_inserted += 1
            elif any(getattr(existing, key) != val for key, val in fields.items()):
                for key, val in fields.items():
                    setattr(existing, key, val)
                dishes_updated += 1

        session.commit()
    except Exception:
        # Roll back so callers never receive a session left in PendingRollbackError state.
        session.rollback()
        raise

    total_restaurants = session.scalar(select(func.count(Restaurant.id))) or 0
    total_dishes = session.scalar(select(func.count(Dish.id))) or 0

    return IngestionReport(
        restaurants_inserted=restaurants_inserted,
        restaurants_updated=restaurants_updated,
        dishes_inserted=dishes_inserted,
        dishes_updated=dishes_updated,
        flagged_restaurant_ids=tuple(flagged_restaurant_ids),
        closed_restaurant_ids=tuple(closed_restaurant_ids),
        unknown_allergen_dish_ids=tuple(unknown_allergen_dish_ids),
        total_restaurants_in_db=total_restaurants,
        total_dishes_in_db=total_dishes,
    )
