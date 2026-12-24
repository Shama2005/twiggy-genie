"""Phase 2B Checkpoint 4 tests: cart CRUD, safety, preview, rollback, and concurrency."""

import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_clock
from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from app.db.base import Base
from app.db.models import Cart, CartItem, Dish, Profile, Restaurant, User
from app.db.session import build_engine, get_db
from app.ingestion.loader import ingest_dataset
from app.main import app
from app.services.cart import (
    CartConflictError,
    CartValidationError,
    add_item_to_cart,
    get_or_create_active_cart,
)

IST = ZoneInfo("Asia/Kolkata")
DAYTIME_IST = datetime(2026, 12, 23, 19, 0, tzinfo=IST)
LATE_NIGHT_IST = datetime(2026, 12, 24, 1, 0, tzinfo=IST)
EARLY_MORNING_IST = datetime(2026, 12, 23, 6, 0, tzinfo=IST)


@pytest.fixture()
def cart_env(tmp_path: Path) -> Generator[tuple[TestClient, Session, dict[str, datetime]], None, None]:
    db_file = tmp_path / "test_cart_api.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    session = TestingSessionLocal()
    ingest_dataset(session, get_settings().resolved_dataset_dir())

    clock = {"now": DAYTIME_IST}

    def _override_db() -> Generator[Session, None, None]:
        yield session

    def _override_clock() -> datetime:
        return clock["now"]

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_clock] = _override_clock
    client = TestClient(app)
    try:
        yield client, session, clock
    finally:
        app.dependency_overrides.clear()
        session.close()
        engine.dispose()


@pytest.fixture()
def file_db_factory(tmp_path: Path) -> Generator[tuple[sessionmaker[Session], str], None, None]:
    """File-backed SQLite DB with separate Session per thread for real concurrency tests."""
    db_file = tmp_path / "test_cart_concurrency.db"
    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    with SessionFactory() as seed_session:
        user = User(
            email="concurrent@test.local",
            password_hash="hashed",
            profile=Profile(name="Concurrent User", city="Bengaluru", diet="nonveg", allergens=[]),
        )
        r1 = Restaurant(
            id="R001", name="Rest 1", city="Bengaluru", cuisine="South Indian", description="d",
            lat=12.97, lng=77.59, rating=4.5, open_hours="10:00-23:00", is_open=True, price_band=2,
        )
        r2 = Restaurant(
            id="R002", name="Rest 2", city="Bengaluru", cuisine="North Indian", description="d",
            lat=12.98, lng=77.60, rating=4.3, open_hours="10:00-23:00", is_open=True, price_band=2,
        )
        d1 = Dish(
            id="D0001", restaurant_id="R001", name="Dosa", veg_type="veg", jain_friendly=True,
            spice_level=2, allergens=[], allergens_known=True, price=150, prep_minutes=15, rating=4.4,
        )
        d2 = Dish(
            id="D0002", restaurant_id="R001", name="Idli", veg_type="veg", jain_friendly=True,
            spice_level=1, allergens=[], allergens_known=True, price=100, prep_minutes=10, rating=4.2,
        )
        d3 = Dish(
            id="D0003", restaurant_id="R002", name="Paneer", veg_type="veg", jain_friendly=False,
            spice_level=2, allergens=["dairy"], allergens_known=True, price=220, prep_minutes=20, rating=4.5,
        )
        seed_session.add_all([user, r1, r2, d1, d2, d3])
        seed_session.commit()
        user_id = user.id

    try:
        yield SessionFactory, user_id
    finally:
        engine.dispose()


def _eval_headers(
    client: TestClient,
    *,
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float = 500,
) -> tuple[dict[str, str], str]:
    resp = client.post(
        "/api/eval/token",
        json={
            "diet": diet,
            "allergens": allergens if allergens is not None else [],
            "city": city,
            "budget": budget,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return {"Authorization": f"Bearer {body['token']}"}, body["user_id"]


def _find_dish(
    session: Session,
    *,
    restaurant_id: str | None = None,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    has_allergen: str | None = None,
    is_open: bool = True,
) -> Dish:
    for dish in session.scalars(select(Dish)).all():
        if restaurant_id and dish.restaurant_id != restaurant_id:
            continue
        if dish.restaurant.is_open != is_open:
            continue
        if veg_type and dish.veg_type != veg_type:
            continue
        if jain_friendly is not None and dish.jain_friendly != jain_friendly:
            continue
        if has_allergen and has_allergen not in dish.allergens:
            continue
        return dish
    raise AssertionError("No matching dish found in dataset")


# --- Auth & query-param security ---


def test_all_six_cart_endpoints_require_auth_and_reject_user_id(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = cart_env
    headers, uid = _eval_headers(client)
    expired = create_access_token(uid, expires_delta=timedelta(seconds=-10))
    bad_headers = {"Authorization": f"Bearer {expired}"}

    calls = [
        ("GET", "/api/cart", None),
        ("POST", "/api/cart/items", {"dish_id": "D0001", "quantity": 1}),
        ("PATCH", "/api/cart/items/D0001", {"quantity": 2}),
        ("DELETE", "/api/cart/items/D0001", None),
        ("DELETE", "/api/cart", None),
        ("POST", "/api/cart/preview", None),
    ]
    for method, path, payload in calls:
        assert client.request(method, path, json=payload).status_code == 401
        assert client.request(method, path, headers=bad_headers, json=payload).status_code == 401
        assert (
            client.request(method, path, params={"user_id": "other"}, headers=headers, json=payload).status_code
            == 422
        )


# --- Cart CRUD, versioning, and no-op rules ---


def test_cart_crud_versioning_and_noop_semantics(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = cart_env
    headers, _ = _eval_headers(client, diet="nonveg")

    # GET lazily creates empty active cart (version=1) with UTC-aware timestamps.
    c0 = client.get("/api/cart", headers=headers)
    assert c0.status_code == 200
    body0 = c0.json()
    assert body0["status"] == "ACTIVE"
    assert body0["restaurant_id"] is None
    assert body0["version"] == 1
    assert body0["items"] == []
    assert body0["created_at"].endswith(("Z", "+00:00"))
    assert body0["updated_at"].endswith(("Z", "+00:00"))

    # Repeated GET is read-only (version stays 1).
    assert client.get("/api/cart", headers=headers).json()["version"] == 1

    # Add D0001 qty=2 -> version 2.
    c1 = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 2})
    assert c1.status_code == 200
    assert c1.json()["version"] == 2
    assert c1.json()["restaurant_id"] == "R001"
    assert c1.json()["items"][0]["quantity"] == 2

    # Duplicate add accumulates quantity (2 + 3 = 5) -> version 3.
    c2 = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 3})
    assert c2.status_code == 200
    assert c2.json()["version"] == 3
    assert len(c2.json()["items"]) == 1
    assert c2.json()["items"][0]["quantity"] == 5

    # Exceeding 50 via duplicate add returns 422 and leaves qty=5, version=3.
    too_many = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 46})
    assert too_many.status_code == 422
    check = client.get("/api/cart", headers=headers).json()
    assert check["version"] == 3
    assert check["items"][0]["quantity"] == 5

    # No-op PATCH (5 -> 5) leaves version unchanged at 3.
    noop_patch = client.patch("/api/cart/items/D0001", headers=headers, json={"quantity": 5})
    assert noop_patch.status_code == 200
    assert noop_patch.json()["version"] == 3

    # Real PATCH (5 -> 4) bumps version to 4.
    c3 = client.patch("/api/cart/items/D0001", headers=headers, json={"quantity": 4})
    assert c3.status_code == 200
    assert c3.json()["version"] == 4
    assert c3.json()["items"][0]["quantity"] == 4

    # Add second dish D0002 -> version 5.
    c4 = client.post("/api/cart/items", headers=headers, json={"dish_id": "D0002", "quantity": 1})
    assert c4.status_code == 200
    assert c4.json()["version"] == 5
    assert len(c4.json()["items"]) == 2

    # Missing dish & missing cart item -> 404 (version unchanged).
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D9999", "quantity": 1}).status_code == 404
    assert client.patch("/api/cart/items/D9999", headers=headers, json={"quantity": 2}).status_code == 404
    assert client.delete("/api/cart/items/D9999", headers=headers).status_code == 404
    assert client.get("/api/cart", headers=headers).json()["version"] == 5

    # Delete D0001 -> version 6, restaurant_id still R001.
    c5 = client.delete("/api/cart/items/D0001", headers=headers)
    assert c5.status_code == 200
    assert c5.json()["version"] == 6
    assert c5.json()["restaurant_id"] == "R001"

    # Delete last item D0002 -> version 7, restaurant_id reset to None.
    c6 = client.delete("/api/cart/items/D0002", headers=headers)
    assert c6.status_code == 200
    assert c6.json()["version"] == 7
    assert c6.json()["restaurant_id"] is None
    assert c6.json()["items"] == []

    # Clearing an already-empty cart is a no-op (version stays 7).
    noop_clear = client.delete("/api/cart", headers=headers)
    assert noop_clear.status_code == 200
    assert noop_clear.json()["version"] == 7

    # Add then clear non-empty cart -> bumps version.
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1})
    cleared = client.delete("/api/cart", headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["items"] == []
    assert cleared.json()["restaurant_id"] is None
    assert cleared.json()["version"] == 9

    # Boolean / invalid quantities and extra fields rejected.
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": True}).status_code == 422
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 0}).status_code == 422
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001", "quantity": 1, "price": 1}).status_code == 422
    assert client.patch("/api/cart/items/D0001", headers=headers, json={"quantity": False}).status_code == 422

    # First-item add failure leaves zero Cart rows for a brand-new user.
    fresh_headers, fresh_uid = _eval_headers(client, diet="veg")
    nonveg_dish = _find_dish(session, veg_type="nonveg", is_open=True)
    assert client.post("/api/cart/items", headers=fresh_headers, json={"dish_id": nonveg_dish.id, "quantity": 1}).status_code == 409
    assert session.scalars(select(Cart).where(Cart.user_id == fresh_uid)).all() == []


# --- Safety, availability, overnight hours, single-restaurant, PATCH rules ---


def test_single_restaurant_safety_and_availability_enforcement(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, clock = cart_env

    # Different restaurant conflict.
    h_nonveg, _ = _eval_headers(client, diet="nonveg")
    assert client.post("/api/cart/items", headers=h_nonveg, json={"dish_id": "D0001", "quantity": 1}).status_code == 200
    other_rest_dish = _find_dish(session, restaurant_id="R002", is_open=True)
    assert client.post("/api/cart/items", headers=h_nonveg, json={"dish_id": other_rest_dish.id, "quantity": 1}).status_code == 409

    # Closed restaurant (is_open=False, R013).
    closed_dish = _find_dish(session, restaurant_id="R013", is_open=False)
    h_closed, _ = _eval_headers(client, diet="nonveg")
    assert client.post("/api/cart/items", headers=h_closed, json={"dish_id": closed_dish.id, "quantity": 1}).status_code == 409

    # Outside opening hours (06:00 IST) -> blocked.
    clock["now"] = EARLY_MORNING_IST
    assert client.post("/api/cart/items", headers=h_closed, json={"dish_id": "D0001", "quantity": 1}).status_code == 409

    # Overnight restaurant (R010, 18:00-02:00) open at 01:00 IST -> allowed.
    clock["now"] = LATE_NIGHT_IST
    overnight_dish = _find_dish(session, restaurant_id="R010", is_open=True)
    assert client.post("/api/cart/items", headers=h_closed, json={"dish_id": overnight_dish.id, "quantity": 1}).status_code == 200
    clock["now"] = DAYTIME_IST

    # Diet violation.
    h_jain, _ = _eval_headers(client, diet="jain")
    non_jain = _find_dish(session, restaurant_id="R001", veg_type="veg", jain_friendly=False)
    assert client.post("/api/cart/items", headers=h_jain, json={"dish_id": non_jain.id, "quantity": 1}).status_code == 409

    # Allergen match.
    dairy_dish = _find_dish(session, has_allergen="dairy", is_open=True)
    h_dairy, _ = _eval_headers(client, diet="nonveg", allergens=["dairy"])
    assert client.post("/api/cart/items", headers=h_dairy, json={"dish_id": dairy_dish.id, "quantity": 1}).status_code == 409

    # Unknown allergen info fails closed when user has declared allergens.
    session.add(
        Dish(
            id="D9950", restaurant_id="R001", name="Mystery Dish", veg_type="veg", jain_friendly=True,
            spice_level=1, allergens=[], allergens_known=False, price=200, prep_minutes=12, rating=4.0,
        )
    )
    session.commit()
    h_peanut, _ = _eval_headers(client, diet="veg", allergens=["peanut"])
    assert client.post("/api/cart/items", headers=h_peanut, json={"dish_id": "D9950", "quantity": 1}).status_code == 409


def test_patch_reduction_allowed_increase_revalidated_and_delete_always_allowed(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, clock = cart_env
    headers, _ = _eval_headers(client, diet="nonveg", allergens=[])

    dairy_dish = _find_dish(session, has_allergen="dairy", is_open=True)
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": dairy_dish.id, "quantity": 3}).status_code == 200

    # Restaurant closes via clock -> increase blocked (409), reduction allowed (200).
    clock["now"] = EARLY_MORNING_IST
    assert client.patch(f"/api/cart/items/{dairy_dish.id}", headers=headers, json={"quantity": 4}).status_code == 409
    reduced = client.patch(f"/api/cart/items/{dairy_dish.id}", headers=headers, json={"quantity": 2})
    assert reduced.status_code == 200
    assert reduced.json()["items"][0]["quantity"] == 2

    # Back to daytime, but user now declares 'dairy' allergen -> increase blocked (409), reduction & delete allowed.
    clock["now"] = DAYTIME_IST
    client.patch("/api/profile", headers=headers, json={"allergens": ["dairy"]})
    assert client.patch(f"/api/cart/items/{dairy_dish.id}", headers=headers, json={"quantity": 3}).status_code == 409
    reduced2 = client.patch(f"/api/cart/items/{dairy_dish.id}", headers=headers, json={"quantity": 1})
    assert reduced2.status_code == 200
    assert reduced2.json()["items"][0]["quantity"] == 1
    assert client.delete(f"/api/cart/items/{dairy_dish.id}", headers=headers).status_code == 200


def test_cross_user_cart_isolation(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = cart_env
    h_alice, _ = _eval_headers(client, diet="nonveg")
    h_bob, _ = _eval_headers(client, diet="nonveg")

    client.post("/api/cart/items", headers=h_alice, json={"dish_id": "D0001", "quantity": 2})
    client.post("/api/cart/items", headers=h_bob, json={"dish_id": "D0002", "quantity": 1})

    # Bob cannot modify or delete Alice's D0001.
    assert client.patch("/api/cart/items/D0001", headers=h_bob, json={"quantity": 5}).status_code == 404
    assert client.delete("/api/cart/items/D0001", headers=h_bob).status_code == 404

    alice_cart = client.get("/api/cart", headers=h_alice).json()
    bob_cart = client.get("/api/cart", headers=h_bob).json()
    assert alice_cart["id"] != bob_cart["id"]
    assert [i["dish_id"] for i in alice_cart["items"]] == ["D0001"]
    assert [i["dish_id"] for i in bob_cart["items"]] == ["D0002"]


# --- Preview (read-only, live price, ETA, revalidation, threshold) ---


def test_empty_preview_is_read_only_and_creates_no_cart(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = cart_env
    headers, uid = _eval_headers(client)

    resp = client.post("/api/cart/preview", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["cart_id"] is None
    assert body["cart_version"] is None
    assert body["restaurant_id"] is None
    assert body["items"] == []
    assert body["subtotal"] == 0
    assert body["total"] == 0
    assert body["eta_minutes"] is None
    assert body["eta_basis"] is None
    assert body["requires_extra_confirmation"] is False
    assert body["validation_errors"] == ["Cart is empty."]
    assert "delivery_fee" not in body
    assert session.scalars(select(Cart).where(Cart.user_id == uid)).all() == []


def test_preview_live_price_max_prep_eta_threshold_and_revalidation(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = cart_env

    # Custom high-value restaurant to test exact ₹2,000 vs ₹2,001 boundary.
    rest = Restaurant(
        id="R950", name="Preview Kitchen", city="Bengaluru", cuisine="North Indian",
        description="Fresh.", lat=12.96801, lng=77.58710, rating=4.5,
        open_hours="10:00-23:00", is_open=True, price_band=3,
    )
    fast_dish = Dish(
        id="D9501", restaurant_id="R950", name="Fast Dish", veg_type="veg", jain_friendly=True,
        spice_level=1, allergens=[], allergens_known=True, price=1000, prep_minutes=10, rating=4.5,
    )
    slow_dish = Dish(
        id="D9502", restaurant_id="R950", name="Slow Dish", veg_type="veg", jain_friendly=False,
        spice_level=2, allergens=["dairy"], allergens_known=True, price=1000, prep_minutes=28, rating=4.5,
    )
    session.add_all([rest, fast_dish, slow_dish])
    session.commit()

    headers, _ = _eval_headers(client, diet="nonveg", allergens=[], city="Bengaluru", budget=500)
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D9501", "quantity": 1})
    client.post("/api/cart/items", headers=headers, json={"dish_id": "D9502", "quantity": 1})
    version_before = client.get("/api/cart", headers=headers).json()["version"]

    # Exactly ₹2,000 -> requires_extra_confirmation MUST be False.
    p1 = client.post("/api/cart/preview", headers=headers).json()
    assert p1["subtotal"] == p1["total"] == 2000
    assert p1["requires_extra_confirmation"] is False
    assert p1["validation_errors"] == []
    # Uses matching-city centroid fallback (Bengaluru) & max_prep_minutes=28 (NOT median=19!).
    assert p1["eta_basis"] == "city_centroid_fallback"
    assert p1["eta_minutes"] == 28 + 0 + 5  # restaurant sits right on centroid
    # Warns about default_budget (500).
    assert any("default budget" in w for w in p1["warnings"])
    # Preview never bumps cart version.
    assert client.get("/api/cart", headers=headers).json()["version"] == version_before

    # Live price change: D9501 increases ₹1000 -> ₹1001 -> total ₹2,001 -> requires_extra_confirmation True!
    fast_dish.price = 1001
    session.commit()
    p2 = client.post("/api/cart/preview", headers=headers).json()
    assert p2["subtotal"] == p2["total"] == 2001
    assert p2["requires_extra_confirmation"] is True
    assert any("additional confirmation" in w for w in p2["warnings"])

    # Profile coords switch ETA basis to user_coordinates.
    client.patch("/api/profile", headers=headers, json={"lat": 12.96801, "lng": 77.58710})
    p_coords = client.post("/api/cart/preview", headers=headers).json()
    assert p_coords["eta_basis"] == "user_coordinates"

    # Profile changes (diet -> jain, allergen -> dairy) & restaurant closes -> preview catches all!
    client.patch("/api/profile", headers=headers, json={"diet": "jain", "allergens": ["dairy"]})
    rest.is_open = False
    session.commit()
    p3 = client.post("/api/cart/preview", headers=headers).json()
    assert len(p3["validation_errors"]) >= 3
    assert any("unavailable" in e for e in p3["validation_errors"])
    assert any("Jain" in e for e in p3["validation_errors"])
    assert any("dairy" in e for e in p3["validation_errors"])


def test_high_value_threshold_setting_validation() -> None:
    s = Settings(high_value_budget_threshold_inr=2500)
    assert s.high_value_budget_threshold_inr == 2500
    assert Settings().high_value_budget_threshold_inr == 2000
    with pytest.raises(ValueError):
        Settings(high_value_budget_threshold_inr=0)


def test_rollback_leaves_session_usable_and_creates_no_orphan_cart(
    cart_env: tuple[TestClient, Session, dict[str, datetime]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, session, _ = cart_env
    user = User(email="rollback@test.local", password_hash="hashed", profile=Profile(name="R", diet="nonveg"))
    session.add(user)
    session.commit()
    uid = user.id

    def _boom() -> None:
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(session, "commit", _boom)
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        add_item_to_cart(session, user_id=uid, dish_id="D0001", quantity=2, at_time=DAYTIME_IST)

    # Restore commit and verify session is clean & zero orphan carts exist.
    monkeypatch.undo()
    assert session.scalars(select(Cart).where(Cart.user_id == uid)).all() == []
    assert session.scalars(select(CartItem)).all() == []


# --- Real file-backed SQLite multi-threaded concurrency tests ---


def test_concurrent_add_to_existing_item_sums_atomically(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory

    with SessionFactory() as s:
        initial = add_item_to_cart(s, user_id=user_id, dish_id="D0001", quantity=2, at_time=DAYTIME_IST)
        assert initial.version == 1

    barrier = threading.Barrier(2)

    def _worker() -> int:
        with SessionFactory() as s:
            barrier.wait()
            cart = add_item_to_cart(s, user_id=user_id, dish_id="D0001", quantity=1, at_time=DAYTIME_IST)
            return cart.items[0].quantity

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _worker(), range(2)))

    assert sorted(results) == [3, 4]
    with SessionFactory() as check:
        carts = check.scalars(select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")).all()
        assert len(carts) == 1
        assert carts[0].version == 3
        assert len(carts[0].items) == 1
        assert carts[0].items[0].quantity == 4


def test_concurrent_add_different_dishes_same_restaurant_preserves_both_and_version(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory

    with SessionFactory() as s:
        c = get_or_create_active_cart(s, user_id=user_id)
        assert c.version == 1

    barrier = threading.Barrier(2)

    def _worker(dish_id: str) -> None:
        with SessionFactory() as s:
            barrier.wait()
            add_item_to_cart(s, user_id=user_id, dish_id=dish_id, quantity=1, at_time=DAYTIME_IST)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_worker, "D0001"), pool.submit(_worker, "D0002")]
        for f in futures:
            f.result()

    with SessionFactory() as check:
        cart = check.scalars(select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")).one()
        assert cart.restaurant_id == "R001"
        assert cart.version == 3
        assert sorted(i.dish_id for i in cart.items) == ["D0001", "D0002"]


def test_concurrent_add_different_restaurants_preserves_single_restaurant_invariant(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory

    with SessionFactory() as s:
        get_or_create_active_cart(s, user_id=user_id)

    barrier = threading.Barrier(2)

    def _worker(dish_id: str) -> str:
        with SessionFactory() as s:
            barrier.wait()
            try:
                add_item_to_cart(s, user_id=user_id, dish_id=dish_id, quantity=1, at_time=DAYTIME_IST)
                return "ok"
            except CartConflictError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_worker, ["D0001", "D0003"]))

    assert sorted(outcomes) == ["conflict", "ok"]
    with SessionFactory() as check:
        cart = check.scalars(select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")).one()
        assert cart.version == 2
        assert len(cart.items) == 1
        assert cart.restaurant_id == cart.items[0].dish.restaurant_id


def test_concurrent_cart_creation_creates_exactly_one_active_cart(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory
    barrier = threading.Barrier(2)

    def _worker() -> str:
        with SessionFactory() as s:
            barrier.wait()
            return get_or_create_active_cart(s, user_id=user_id).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: _worker(), range(2)))

    assert ids[0] == ids[1]
    with SessionFactory() as check:
        count = check.scalar(
            select(func.count(Cart.id)).where(Cart.user_id == user_id, Cart.status == "ACTIVE")
        )
        assert count == 1


def test_concurrent_first_item_additions_create_one_cart_and_preserve_items(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory
    barrier = threading.Barrier(2)

    def _worker(dish_id: str) -> str:
        with SessionFactory() as s:
            barrier.wait()
            return add_item_to_cart(s, user_id=user_id, dish_id=dish_id, quantity=2, at_time=DAYTIME_IST).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        cart_ids = list(pool.map(_worker, ["D0001", "D0002"]))

    assert cart_ids[0] == cart_ids[1]
    with SessionFactory() as check:
        carts = check.scalars(select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")).all()
        assert len(carts) == 1
        assert carts[0].version == 2  # First add creates cart at v1; second increments to v2.
        assert sorted((i.dish_id, i.quantity) for i in carts[0].items) == [("D0001", 2), ("D0002", 2)]


def test_concurrent_quantity_cap_enforced_atomically(
    file_db_factory: tuple[sessionmaker[Session], str]
) -> None:
    SessionFactory, user_id = file_db_factory

    with SessionFactory() as s:
        add_item_to_cart(s, user_id=user_id, dish_id="D0001", quantity=45, at_time=DAYTIME_IST)

    barrier = threading.Barrier(2)

    def _worker() -> str:
        with SessionFactory() as s:
            barrier.wait()
            try:
                add_item_to_cart(s, user_id=user_id, dish_id="D0001", quantity=4, at_time=DAYTIME_IST)
                return "ok"
            except CartValidationError:
                return "limit"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: _worker(), range(2)))

    assert sorted(outcomes) == ["limit", "ok"]
    with SessionFactory() as check:
        cart = check.scalars(select(Cart).where(Cart.user_id == user_id, Cart.status == "ACTIVE")).one()
        assert cart.version == 2
        assert cart.items[0].quantity == 49


def test_delete_cart_three_scenarios_and_sql_audit(
    cart_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = cart_env

    # Scenario 1: No active cart -> 404 Not Found and zero rows created.
    h_none, uid_none = _eval_headers(client)
    resp_missing = client.delete("/api/cart", headers=h_none)
    assert resp_missing.status_code == 404
    assert session.scalar(select(func.count(Cart.id)).where(Cart.user_id == uid_none)) == 0

    # Scenario 2: Existing empty cart -> 200 OK, version unchanged.
    empty_cart = client.get("/api/cart", headers=h_none).json()
    assert empty_cart["version"] == 1
    resp_empty = client.delete("/api/cart", headers=h_none)
    assert resp_empty.status_code == 200
    assert resp_empty.json()["version"] == 1
    assert resp_empty.json()["items"] == []
    assert resp_empty.json()["restaurant_id"] is None

    # Scenario 3: Existing non-empty cart -> cleared, restaurant_id reset, version bumped.
    client.post("/api/cart/items", headers=h_none, json={"dish_id": "D0001", "quantity": 2})
    resp_cleared = client.delete("/api/cart", headers=h_none)
    assert resp_cleared.status_code == 200
    assert resp_cleared.json()["items"] == []
    assert resp_cleared.json()["restaurant_id"] is None
    assert resp_cleared.json()["version"] == 3

    # SQL statement audit: verify BEGIN IMMEDIATE precedes SELECT on mutation, and preview is SELECT-only.
    recorded: list[str] = []
    bind = session.get_bind()

    def _capture(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        recorded.append(statement.strip().upper())

    event.listen(bind, "before_cursor_execute", _capture)
    try:
        recorded.clear()
        client.post("/api/cart/items", headers=h_none, json={"dish_id": "D0001", "quantity": 1})
        begin_idx = next(i for i, s in enumerate(recorded) if s.startswith("BEGIN IMMEDIATE"))
        first_post_begin_select = next(
            i for i, s in enumerate(recorded) if i > begin_idx and s.startswith("SELECT")
        )
        assert begin_idx < first_post_begin_select

        recorded.clear()
        preview = client.post("/api/cart/preview", headers=h_none)
        assert preview.status_code == 200
        assert recorded, "Expected SELECT queries during preview"
        assert all(s.startswith("SELECT") for s in recorded), f"Non-SELECT SQL in preview: {recorded}"
    finally:
        event.remove(bind, "before_cursor_execute", _capture)
