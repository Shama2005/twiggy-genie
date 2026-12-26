"""FastAPI application entry point (Phase 1 foundation + Phase 2A auth & profiles)."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.routes import agent, auth, cart, eval as eval_routes, orders, profile, restaurants
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.base import Base
from app.db.models import (  # noqa: F401 - register ORM models
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusEvent,
    Profile,
    Restaurant,
    User,
)
from app.db.session import engine, get_db

settings = get_settings()
configure_logging(settings.log_level)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Ensure schema tables exist on startup without altering existing seeded rows."""
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title=f"{settings.app_name} API",
    version="0.2.0",
    description="Twiggy Commerce API, MCP Server, and Genie Agent backend.",
    lifespan=lifespan,
)

# Strict single-origin CORS so the configured browser frontend can send
# credentials (HttpOnly web_session cookie) and required headers without wildcards.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.resolved_frontend_origin()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Approval-Action"],
)

app.include_router(auth.router)
app.include_router(profile.router)
app.include_router(eval_routes.router)
app.include_router(restaurants.router)
app.include_router(cart.router)
app.include_router(orders.router)
app.include_router(agent.router)


@app.get("/health", tags=["system"])
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    """Basic liveness and dataset-readiness check."""
    restaurant_count = db.scalar(select(func.count(Restaurant.id))) or 0
    dish_count = db.scalar(select(func.count(Dish.id))) or 0
    return {
        "status": "ok",
        "service": settings.app_name,
        "phase": 1,
        "restaurants": restaurant_count,
        "dishes": dish_count,
    }
