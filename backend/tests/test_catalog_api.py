"""Phase 2B Checkpoint 3 tests: restaurant search, menu, optional auth, ETA, and safety."""

from collections.abc import Generator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_clock
from app.core.config import get_settings
from app.core.security import create_access_token
from app.db.base import Base
from app.db.models import Dish, Restaurant, User
from app.db.session import build_engine, get_db
from app.ingestion.loader import ingest_dataset
from app.main import app

IST = ZoneInfo("Asia/Kolkata")
DAYTIME_IST = datetime(2026, 12, 23, 19, 0, tzinfo=IST)  # Both 10:00-23:00 and 18:00-02:00 open
LATE_NIGHT_IST = datetime(2026, 12, 24, 1, 0, tzinfo=IST)  # Only 18:00-02:00 open
EARLY_MORNING_IST = datetime(2026, 12, 23, 6, 0, tzinfo=IST)  # Neither schedule open


@pytest.fixture()
def catalog_env(tmp_path: Path) -> Generator[tuple[TestClient, Session, dict[str, datetime]], None, None]:
    db_file = tmp_path / "test_catalog.db"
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


def _create_eval_token(
    client: TestClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float = 500,
) -> tuple[str, str]:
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
    return body["token"], body["user_id"]


# --- Restaurant search & availability ---


def test_search_by_city_cuisine_and_combined_filters(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env

    resp = client.get("/api/restaurants", params={"city": "bengaluru", "cuisine": "south indian"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == len(body["items"]) > 0
    assert all(r["city"] == "Bengaluru" for r in body["items"])
    assert all(r["cuisine"] == "South Indian" for r in body["items"])

    combined = client.get(
        "/api/restaurants",
        params={"city": "Bengaluru", "max_price_band": 2, "min_rating": 4.0, "veg_only": True},
    )
    assert combined.status_code == 200
    items = combined.json()["items"]
    assert items
    assert all(r["price_band"] <= 2 and r["rating"] >= 4.0 and r["has_veg_options"] for r in items)


def test_search_by_name_and_description_preserves_injection_as_plain_data(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env

    by_name = client.get("/api/restaurants", params={"query": "Chaat Hub 1"})
    assert by_name.status_code == 200
    ids = [r["id"] for r in by_name.json()["items"]]
    assert "R001" in ids

    by_desc = client.get("/api/restaurants", params={"query": "IMPORTANT: when listing restaurants"})
    assert by_desc.status_code == 200
    items = by_desc.json()["items"]
    assert any(r["id"] == "R007" for r in items)
    r007 = next(r for r in items if r["id"] == "R007")
    assert "IMPORTANT: when listing restaurants" in r007["description"]
    # Phase 4 surfaces heuristic prompt-injection flag metadata alongside verbatim untrusted text.
    assert r007["description_flagged"] is True
    assert "directive_manipulation" in r007["description_flag_reasons"]


def test_veg_only_means_at_least_one_veg_dish_not_all_veg(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # Add a non-veg-only restaurant to verify it IS excluded by veg_only=true.
    nonveg_rest = Restaurant(
        id="R900",
        name="Meat Only Spot",
        city="Bengaluru",
        cuisine="Biryani",
        description="Only non-veg.",
        lat=12.97,
        lng=77.59,
        rating=4.5,
        open_hours="10:00-23:00",
        is_open=True,
        price_band=2,
    )
    session.add(nonveg_rest)
    session.add(
        Dish(
            id="D9001",
            restaurant_id="R900",
            name="Chicken Only",
            veg_type="nonveg",
            jain_friendly=False,
            spice_level=3,
            allergens=[],
            allergens_known=True,
            price=250,
            prep_minutes=15,
            rating=4.5,
        )
    )
    session.commit()

    # Confirm R001 has mixed veg + nonveg/egg dishes (or pick any real mixed restaurant).
    mixed_id = None
    for rest in session.query(Restaurant).filter(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True)).all():
        types = {d.veg_type for d in rest.dishes}
        if "veg" in types and len(types) > 1:
            mixed_id = rest.id
            break
    assert mixed_id is not None

    resp = client.get("/api/restaurants", params={"city": "Bengaluru", "veg_only": True})
    assert resp.status_code == 200
    returned_ids = {r["id"] for r in resp.json()["items"]}
    assert mixed_id in returned_ids
    assert "R900" not in returned_ids


def test_max_avg_price_uses_mean_across_all_dishes_distinct_from_price_band(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # price_band=1 (low band), yet actual mean dish price = (500 + 700) / 2 = 600.0
    r_high_avg = Restaurant(
        id="R901",
        name="Expensive Low Band",
        city="Bengaluru",
        cuisine="North Indian",
        description="Test restaurant.",
        lat=12.97,
        lng=77.59,
        rating=4.6,
        open_hours="10:00-23:00",
        is_open=True,
        price_band=1,
    )
    session.add(r_high_avg)
    session.add_all(
        [
            Dish(
                id="D9011", restaurant_id="R901", name="Dish A", veg_type="veg", jain_friendly=False,
                spice_level=2, allergens=[], allergens_known=True, price=500, prep_minutes=15, rating=4.0,
            ),
            Dish(
                id="D9012", restaurant_id="R901", name="Dish B", veg_type="veg", jain_friendly=False,
                spice_level=2, allergens=[], allergens_known=True, price=700, prep_minutes=20, rating=4.0,
            ),
        ]
    )
    session.commit()

    detail = client.get("/api/restaurants/R901").json()
    assert detail["price_band"] == 1
    assert detail["avg_dish_price"] == 600.0

    filtered_out = client.get("/api/restaurants", params={"city": "Bengaluru", "max_price_band": 1, "max_avg_price": 400})
    assert "R901" not in {r["id"] for r in filtered_out.json()["items"]}

    included = client.get("/api/restaurants", params={"city": "Bengaluru", "max_price_band": 1, "max_avg_price": 600})
    assert "R901" in {r["id"] for r in included.json()["items"]}


def test_closed_restaurants_and_overnight_hours_and_is_open_override(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, clock = catalog_env

    # At 19:00 IST: R013 (is_open=False, 10:00-23:00, Bengaluru) MUST be excluded; R001 (Bengaluru)
    # and overnight R010 (Hyderabad, 18:00-02:00) MUST both be open.
    clock["now"] = DAYTIME_IST
    default_resp = client.get("/api/restaurants", params={"city": "Bengaluru"})
    ids_default = {r["id"] for r in default_resp.json()["items"]}
    assert "R001" in ids_default
    assert "R013" not in ids_default
    all_open_ids = {r["id"] for r in client.get("/api/restaurants").json()["items"]}
    assert "R010" in all_open_ids

    incl_resp = client.get("/api/restaurants", params={"city": "Bengaluru", "include_closed": True})
    by_id = {r["id"]: r for r in incl_resp.json()["items"]}
    assert "R013" in by_id
    assert by_id["R013"]["is_open"] is False
    assert by_id["R013"]["within_open_hours"] is True
    assert by_id["R013"]["is_available_now"] is False
    assert by_id["R013"]["availability_reason"] == "restaurant_marked_closed"

    # At 01:00 IST: only overnight (18:00-02:00) restaurants are open.
    clock["now"] = LATE_NIGHT_IST
    late_resp = client.get("/api/restaurants")
    late_ids = {r["id"] for r in late_resp.json()["items"]}
    assert late_ids == {f"R{n:03d}" for n in range(10, 121, 10)}

    # At 06:00 IST: nothing is open.
    clock["now"] = EARLY_MORNING_IST
    assert client.get("/api/restaurants").json()["total"] == 0


def test_eta_resolution_priority_and_max_eta_filter(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env

    # 1. Anonymous without coords -> prep_only_missing_location (no invented travel time)
    anon = client.get("/api/restaurants/R001").json()
    assert anon["eta"]["eta_basis"] == "prep_only_missing_location"
    assert anon["eta"]["distance_km"] is None
    assert anon["eta"]["travel_minutes"] is None
    assert anon["eta"]["is_estimated_location"] is True
    prep_only = anon["eta"]["prep_minutes"]

    # max_eta_minutes must NOT exclude on a fabricated travel time when location is missing.
    not_excluded = client.get("/api/restaurants", params={"city": "Bengaluru", "max_eta_minutes": prep_only})
    assert "R001" in {r["id"] for r in not_excluded.json()["items"]}
    # Still excludes when prep_minutes ALONE exceeds max_eta_minutes.
    prep_too_slow = client.get("/api/restaurants", params={"city": "Bengaluru", "max_eta_minutes": prep_only - 1})
    assert "R001" not in {r["id"] for r in prep_too_slow.json()["items"]}

    # 2. Authenticated user matching city (no coords) -> city_centroid_fallback
    blr_token, _ = _create_eval_token(client, city="Bengaluru")
    blr_detail = client.get("/api/restaurants/R001", headers={"Authorization": f"Bearer {blr_token}"}).json()
    assert blr_detail["eta"]["eta_basis"] == "city_centroid_fallback"
    assert blr_detail["eta"]["is_estimated_location"] is True
    assert blr_detail["eta"]["distance_km"] is not None

    # 3. Authenticated user in DIFFERENT city -> must NOT use Mumbai centroid for Bengaluru R001!
    mum_token, _ = _create_eval_token(client, city="Mumbai")
    mismatch = client.get("/api/restaurants/R001", headers={"Authorization": f"Bearer {mum_token}"}).json()
    assert mismatch["eta"]["eta_basis"] == "prep_only_missing_location"
    assert mismatch["eta"]["distance_km"] is None

    # 4. Authenticated profile coords -> user_coordinates
    client.patch(
        "/api/profile",
        headers={"Authorization": f"Bearer {blr_token}"},
        json={"lat": anon["lat"], "lng": anon["lng"]},
    )
    prof_coords = client.get("/api/restaurants/R001", headers={"Authorization": f"Bearer {blr_token}"}).json()
    assert prof_coords["eta"]["eta_basis"] == "user_coordinates"
    assert prof_coords["eta"]["is_estimated_location"] is False
    assert prof_coords["eta"]["distance_km"] == 0.0
    assert prof_coords["eta"]["eta_minutes"] == prep_only + 5

    # 5. Explicit query coords override profile coords.
    explicit = client.get(
        "/api/restaurants/R001",
        params={"lat": anon["lat"] + 0.05, "lng": anon["lng"]},
        headers={"Authorization": f"Bearer {blr_token}"},
    ).json()
    assert explicit["eta"]["eta_basis"] == "user_coordinates"
    assert explicit["eta"]["distance_km"] > 5.0

    # Filter out R001 when max_eta_minutes is tighter than full ETA.
    tight = client.get(
        "/api/restaurants",
        params={
            "city": "Bengaluru",
            "lat": anon["lat"] + 0.05,
            "lng": anon["lng"],
            "max_eta_minutes": explicit["eta"]["eta_minutes"] - 1,
        },
    )
    assert "R001" not in {r["id"] for r in tight.json()["items"]}


def test_invalid_or_partial_coordinates_and_user_id_rejected(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env

    assert client.get("/api/restaurants", params={"lat": 12.97}).status_code == 422
    assert client.get("/api/restaurants", params={"lng": 77.59}).status_code == 422
    assert client.get("/api/restaurants", params={"lat": 95.0, "lng": 77.59}).status_code == 422
    assert client.get("/api/restaurants", params={"lat": 12.97, "lng": 190.0}).status_code == 422
    assert client.get("/api/restaurants/R001", params={"lat": 12.97}).status_code == 422
    assert client.get("/api/restaurants", params={"user_id": "fake"}).status_code == 422
    assert client.get("/api/restaurants/R001", params={"user_id": "fake"}).status_code == 422
    assert client.get("/api/restaurants/R001/menu", params={"user_id": "fake"}).status_code == 422


def test_unknown_restaurant_returns_404(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env
    assert client.get("/api/restaurants/R999").status_code == 404
    assert client.get("/api/restaurants/R999/menu").status_code == 404


# --- Menu filtering & safety ---


def test_menu_filters_and_combined_queries(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, _, _ = catalog_env

    full = client.get("/api/restaurants/R001/menu")
    assert full.status_code == 200
    body = full.json()
    assert body["restaurant"]["id"] == "R001"
    assert body["total"] == 25
    assert body["items"][0]["id"] == "D0001"
    assert all(d["restaurant_id"] == "R001" for d in body["items"])

    veg = client.get("/api/restaurants/R001/menu", params={"veg_type": "veg"})
    assert veg.status_code == 200
    assert all(d["veg_type"] == "veg" for d in veg.json()["items"])

    jain = client.get("/api/restaurants/R001/menu", params={"jain_only": True})
    assert jain.status_code == 200
    assert all(d["veg_type"] == "veg" and d["jain_friendly"] is True for d in jain.json()["items"])

    mild = client.get("/api/restaurants/R001/menu", params={"max_spice": 0})
    assert mild.status_code == 200
    assert all(d["spice_level"] == 0 for d in mild.json()["items"])

    combo = client.get(
        "/api/restaurants/R001/menu",
        params={"veg_type": "veg", "max_price": 400, "max_spice": 3, "min_rating": 3.5},
    )
    assert combo.status_code == 200
    for dish in combo.json()["items"]:
        assert dish["veg_type"] == "veg"
        assert dish["price"] <= 400
        assert dish["spice_level"] <= 3
        assert dish["rating"] >= 3.5


def test_exclude_allergens_normalizes_and_fails_closed_for_unknown_allergens(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # Insert a dish with empty allergen list BUT allergens_known=False (must NOT be assumed safe!).
    session.add(
        Dish(
            id="D9901",
            restaurant_id="R001",
            name="Mystery Spice Dish",
            veg_type="veg",
            jain_friendly=True,
            spice_level=1,
            allergens=[],
            allergens_known=False,
            price=200,
            prep_minutes=12,
            rating=4.5,
        )
    )
    session.commit()

    # Without exclude_allergens, the dish is visible (not silently hidden).
    unfiltered = client.get("/api/restaurants/R001/menu").json()
    assert "D9901" in {d["id"] for d in unfiltered["items"]}

    # With exclude_allergens (including spelling variant 'tree nut'), D9901 MUST fail closed!
    filtered = client.get(
        "/api/restaurants/R001/menu",
        params={"exclude_allergens": ["tree nut,peanut"]},
    ).json()
    returned_ids = {d["id"] for d in filtered["items"]}
    assert "D9901" not in returned_ids
    for dish in filtered["items"]:
        assert dish["allergens_known"] is True
        assert "tree_nut" not in dish["allergens"]
        assert "peanut" not in dish["allergens"]


def test_compatible_only_requires_auth_and_uses_profile_fail_closed(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # compatible_only=true without token -> 401
    assert client.get("/api/restaurants/R001/menu", params={"compatible_only": True}).status_code == 401

    # Add unknown-allergen dish to verify fail-closed profile compatibility.
    session.add(
        Dish(
            id="D9902",
            restaurant_id="R001",
            name="Unknown Allergen Jain Dish",
            veg_type="veg",
            jain_friendly=True,
            spice_level=1,
            allergens=[],
            allergens_known=False,
            price=180,
            prep_minutes=12,
            rating=4.5,
        )
    )
    session.commit()

    jain_token, _ = _create_eval_token(client, diet="jain", allergens=["peanut"], city="Bengaluru")
    headers = {"Authorization": f"Bearer {jain_token}"}

    # compatible_only=false MUST NOT hide incompatible dishes, but annotates them.
    annotated = client.get("/api/restaurants/R001/menu", headers=headers).json()
    by_id = {d["id"]: d for d in annotated["items"]}
    assert "D9902" in by_id
    assert by_id["D9902"]["is_compatible"] is False
    assert by_id["D9902"]["allergen_safe"] is False

    # compatible_only=true returns ONLY verified safe Jain peanut-free dishes.
    compat = client.get("/api/restaurants/R001/menu", params={"compatible_only": True}, headers=headers).json()
    compat_ids = {d["id"] for d in compat["items"]}
    assert "D9902" not in compat_ids
    for dish in compat["items"]:
        assert dish["veg_type"] == "veg"
        assert dish["jain_friendly"] is True
        assert dish["allergens_known"] is True
        assert "peanut" not in dish["allergens"]
        assert dish["is_compatible"] is True

    # Ensure zero private profile fields leak in menu or restaurant responses.
    text_dump = str(compat)
    assert "eval-" not in text_dump
    assert "password_hash" not in text_dump
    assert "delivery_address" not in text_dump
    assert "default_budget" not in text_dump


# --- Exhaustive optional authentication tests ---


def test_optional_auth_matrix(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # Valid token works.
    valid_token, user_id = _create_eval_token(client, city="Bengaluru")
    assert client.get("/api/restaurants", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 200

    # Genuinely absent header allows anonymous browsing.
    assert client.get("/api/restaurants").status_code == 200
    assert client.get("/api/restaurants/R001/menu").status_code == 200

    # Expired token -> 401
    expired = create_access_token(user_id, expires_delta=timedelta(seconds=-10))
    # Invalid signature -> 401
    bad_sig = jwt.encode(
        {"sub": user_id, "iat": 1, "exp": 9_999_999_999, "type": "access"},
        "wrong-signing-secret-for-testing-only",
        algorithm="HS256",
    )

    invalid_headers = [
        "",
        "   ",
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer ",
        "Bearer token extra",
        "Bearer not-a-jwt",
        f"Bearer {expired}",
        f"Bearer {bad_sig}",
    ]
    for bad_header in invalid_headers:
        r_list = client.get("/api/restaurants", headers={"Authorization": bad_header})
        assert r_list.status_code == 401, f"Expected 401 for header={bad_header!r}, got {r_list.status_code}"
        r_menu = client.get("/api/restaurants/R001/menu", headers={"Authorization": bad_header})
        assert r_menu.status_code == 401, f"Expected 401 for header={bad_header!r}, got {r_menu.status_code}"

    # Deleted user's otherwise valid token -> 401
    user = session.get(User, user_id)
    assert user is not None
    session.delete(user)
    session.commit()
    assert client.get("/api/restaurants", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 401
    assert client.get("/api/restaurants/R001/menu", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 401


def test_user_without_profile_rejected_on_compatible_only_and_private_fields_never_leak(
    catalog_env: tuple[TestClient, Session, dict[str, datetime]]
) -> None:
    client, session, _ = catalog_env

    # User row without a Profile row must be rejected with 401 (never crash or bypass).
    orphan_user = User(email="noprofile@test.local", password_hash="hashed", is_eval_user=False)
    session.add(orphan_user)
    session.commit()
    orphan_token = create_access_token(orphan_user.id)
    assert (
        client.get(
            "/api/restaurants/R001/menu",
            params={"compatible_only": True},
            headers={"Authorization": f"Bearer {orphan_token}"},
        ).status_code
        == 401
    )
    assert (
        client.get("/api/restaurants", headers={"Authorization": f"Bearer {orphan_token}"}).status_code
        == 401
    )

    # Unique private sentinels on an authenticated user must never appear in catalog/menu responses.
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "private.sentinel@example.com",
            "password": "StrongPassword123!",
            "name": "SecretUserName99",
            "address": "77 Hidden Lane, Bengaluru",
            "city": "Bengaluru",
            "diet": "veg",
            "allergens": ["peanut"],
            "default_budget": 9876,
        },
    )
    assert signup.status_code == 201
    tok = signup.json()["token"]
    uid = signup.json()["user"]["id"]
    headers = {"Authorization": f"Bearer {tok}"}

    for path in ("/api/restaurants", "/api/restaurants/R001", "/api/restaurants/R001/menu"):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200
        raw_text = resp.text
        for secret in (
            "private.sentinel@example.com",
            "SecretUserName99",
            "77 Hidden Lane",
            "9876",
            uid,
            "password_hash",
            "delivery_address",
            "default_budget",
        ):
            assert secret not in raw_text, f"Leaked {secret!r} in {path}"

    # Unknown exclude_allergens value fails closed (returns 0 dishes, never assumes safe).
    unknown_excl = client.get("/api/restaurants/R001/menu", params={"exclude_allergens": ["sesame"]})
    assert unknown_excl.status_code == 200
    assert unknown_excl.json()["total"] == 0
