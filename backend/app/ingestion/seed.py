"""CLI entry point to initialize tables and idempotently seed the challenge dataset.

Usage (from backend/):
    python -m app.ingestion.seed
"""

import logging

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.base import Base
from app.db.models import Dish, Restaurant  # noqa: F401 - registers ORM models on Base.metadata
from app.db.session import SessionLocal, engine
from app.ingestion.loader import ingest_dataset

logger = logging.getLogger(__name__)


def main() -> None:
    """Create schema tables if missing and ingest the validated dataset."""
    settings = get_settings()
    configure_logging(settings.log_level)

    dataset_dir = settings.resolved_dataset_dir()
    logger.info("Initializing schema on %s", settings.database_url.split("@")[-1])
    Base.metadata.create_all(bind=engine)

    with SessionLocal() as session:
        report = ingest_dataset(session, dataset_dir)

    logger.info(
        "Seed complete | restaurants: +%d / ~%d (total=%d) | dishes: +%d / ~%d (total=%d)",
        report.restaurants_inserted,
        report.restaurants_updated,
        report.total_restaurants_in_db,
        report.dishes_inserted,
        report.dishes_updated,
        report.total_dishes_in_db,
    )
    logger.info("Closed restaurants (%d): %s", len(report.closed_restaurant_ids), list(report.closed_restaurant_ids))
    logger.info(
        "Flagged untrusted descriptions (%d): %s",
        len(report.flagged_restaurant_ids),
        list(report.flagged_restaurant_ids),
    )
    if report.unknown_allergen_dish_ids:
        logger.warning(
            "Dishes with missing/unknown allergen info (%d): %s",
            len(report.unknown_allergen_dish_ids),
            list(report.unknown_allergen_dish_ids[:20]),
        )


if __name__ == "__main__":
    main()
