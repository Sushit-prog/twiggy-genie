from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from tests.conftest import _AUTH_SECRET, _PEPPERS, confirmation_uuid

from twiggy_genie.commerce import auth_tokens

pytestmark = pytest.mark.integration


async def _provision(
    client: httpx.AsyncClient,
    *,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: int | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
    }
    if budget is not None:
        body["budget"] = budget
    response = await client.post("/api/eval/token", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _headers(provisioned: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {provisioned['token']}"}


async def _catalog_dishes(seeded: Any) -> list[dict[str, Any]]:
    rows = (
        await seeded.execute(
            text(
                "SELECT id, restaurant_id, veg_type, jain_friendly, allergens, price, "
                "prep_minutes FROM public.dishes ORDER BY id"
            )
        )
    ).mappings().all()
    return [dict(row) for row in rows]


def _pick_dish(
    dishes: list[dict[str, Any]],
    *,
    veg_type: str | None = None,
    jain: bool | None = None,
    includes_allergen: str | None = None,
    excludes_allergen: str | None = None,
    max_price: int | None = None,
    restaurant_id: str | None = None,
    not_id: str | None = None,
) -> dict[str, Any]:
    for dish in dishes:
        allergens = [str(a) for a in (dish["allergens"] or [])]
        if veg_type is not None and dish["veg_type"] != veg_type:
            continue
        if jain is not None and bool(dish["jain_friendly"]) != jain:
            continue
        if includes_allergen is not None and includes_allergen not in allergens:
            continue
        if excludes_allergen is not None and excludes_allergen in allergens:
            continue
        if max_price is not None and int(dish["price"]) > max_price:
            continue
        if restaurant_id is not None and dish["restaurant_id"] != restaurant_id:
            continue
        if not_id is not None and dish["id"] == not_id:
            continue
        return dish
    pytest.fail("no matching dish in seeded catalog")


async def test_eval_token_and_auth(client: httpx.AsyncClient, seeded: Any) -> None:
    provisioned = await _provision(
        client, diet="jain", allergens=["peanut"], city="Bengaluru", budget=500
    )
    assert provisioned["token_type"] == "bearer"
    assert provisioned["profile"] == {
        "diet": "jain",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "address": None,
        "budget": 500,
    }
    uuid.UUID(str(provisioned["user_id"]))

    response = await client.get("/api/cart")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"

    bad = await client.get("/api/cart", headers={"Authorization": "Bearer not-a-token"})
    assert bad.status_code == 401
    assert bad.json()["code"] == "unauthorized"

    forged = provisioned["token"][:-2] + ("aa" if not provisioned["token"].endswith("aa") else "bb")
    tampered = await client.get("/api/cart", headers={"Authorization": f"Bearer {forged}"})
    assert tampered.status_code == 401

    user_id = uuid.UUID(str(provisioned["user_id"]))
    token = auth_tokens.issue_bearer_token(user_id, secret=_AUTH_SECRET, ttl_seconds=1)
    original_time = auth_tokens.time.time
    auth_tokens.time.time = lambda: original_time() + 10  # type: ignore[method-assign]
    try:
        expired = await client.get("/api/cart", headers={"Authorization": f"Bearer {token}"})
    finally:
        auth_tokens.time.time = original_time  # type: ignore[method-assign]
    assert expired.status_code == 401
    assert "expired" in expired.json()["message"]


async def test_catalog_filters_never_weaken_profile(client: httpx.AsyncClient, seeded: Any) -> None:
    provisioned = await _provision(
        client, diet="jain", allergens=["dairy", "peanut"], city="Bengaluru", budget=500
    )
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    bengaluru_ids = set(
        (
            await seeded.execute(text("SELECT id FROM public.restaurants WHERE city = 'Bengaluru'"))
        ).scalars()
    )
    allowed = [
        dish
        for dish in dishes
        if dish["restaurant_id"] in bengaluru_ids
        and dish["veg_type"] == "veg"
        and dish["jain_friendly"]
        and not ({"dairy", "peanut"} & {str(a) for a in (dish["allergens"] or [])})
    ]
    assert allowed

    restaurants = await client.get(
        "/api/restaurants?limit=100&include_closed=true", headers=headers
    )
    assert restaurants.status_code == 200
    assert restaurants.json()
    restaurant_ids = {item["id"] for item in restaurants.json()}
    expected_restaurant_ids = {dish["restaurant_id"] for dish in allowed}
    assert expected_restaurant_ids.issubset(restaurant_ids), (
        expected_restaurant_ids - restaurant_ids,
        len(restaurant_ids),
    )
    for dish in dishes:
        if dish not in allowed:
            assert dish["restaurant_id"] in restaurant_ids or not any(
                d["restaurant_id"] == dish["restaurant_id"] for d in allowed
            )

    for restaurant_id in list(restaurant_ids)[:5]:
        menu = await client.get(f"/api/restaurants/{restaurant_id}/menu", headers=headers)
        assert menu.status_code == 200
        returned_ids = {dish["id"] for dish in menu.json()["dishes"]}
        eligible_here = {d["id"] for d in allowed if d["restaurant_id"] == restaurant_id}
        assert returned_ids == eligible_here

    for diet in ("eggetarian", "nonveg"):
        weakened = await client.get(f"/api/restaurants?diet={diet}", headers=headers)
        assert weakened.status_code == 422
        assert weakened.json()["code"] == "conflicting_filter"
    for dish_id, diet in ((allowed[0]["id"], "eggetarian"), (allowed[0]["id"], "nonveg")):
        weakened = await client.get(f"/api/dishes/{dish_id}?diet={diet}", headers=headers)
        assert weakened.status_code == 422
        assert weakened.json()["code"] == "conflicting_filter"

    narrowed = await client.get(
        "/api/restaurants?diet=jain&exclude_allergens=egg&exclude_allergens=gluten&limit=100",
        headers=headers,
    )
    assert narrowed.status_code == 200
    assert len(narrowed.json()) <= len(restaurants.json())

    missing_coords = await client.get("/api/restaurants?max_eta_minutes=30", headers=headers)
    assert missing_coords.status_code == 422
    assert missing_coords.json()["code"] == "eta_coordinates_required"
    one_coord = await client.get(
        "/api/restaurants?delivery_lat=12.97&max_eta_minutes=30", headers=headers
    )
    assert one_coord.status_code == 422

    eta_rows = await client.get(
        "/api/restaurants?delivery_lat=12.97&delivery_lng=77.59&max_eta_minutes=40&limit=100",
        headers=headers,
    )
    assert eta_rows.status_code == 200
    assert all(
        item["eta_minutes"] is not None and item["eta_minutes"] <= 40
        for item in eta_rows.json()
    )

    other_city = await client.get("/api/restaurants?city=Delhi", headers=headers)
    assert other_city.status_code == 200
    assert other_city.json() == []


async def test_cart_policy_prevention_and_virtual_cart(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    provisioned = await _provision(client, diet="veg", allergens=["dairy"], budget=2000)
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    nonveg = _pick_dish(dishes, veg_type="nonveg")
    dairy = _pick_dish(dishes, veg_type="veg", includes_allergen="dairy")
    good = _pick_dish(dishes, veg_type="veg", excludes_allergen="dairy")

    empty = await client.get("/api/cart", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["cart_id"] is None
    assert empty.json()["items"] == []
    assert empty.json()["total_amount"] == "0.00"

    diet_violation = await client.post(
        "/api/cart/items", json={"dish_id": nonveg["id"], "quantity": 1}, headers=headers
    )
    assert diet_violation.status_code == 422
    assert diet_violation.json()["code"] == "policy_violation"
    assert diet_violation.json()["details"]["category"] == "diet"

    allergen_violation = await client.post(
        "/api/cart/items", json={"dish_id": dairy["id"], "quantity": 1}, headers=headers
    )
    assert allergen_violation.status_code == 422
    assert allergen_violation.json()["details"]["category"] == "allergen"

    over_budget = await client.post(
        "/api/cart/items",
        json={"dish_id": good["id"], "quantity": max(2, 2000 // int(good["price"]) + 1)},
        headers=headers,
    )
    assert over_budget.status_code == 422
    assert over_budget.json()["details"]["category"] == "budget"

    added = await client.post(
        "/api/cart/items", json={"dish_id": good["id"], "quantity": 1}, headers=headers
    )
    assert added.status_code == 200
    cart = added.json()
    assert cart["cart_id"] is not None
    assert len(cart["items"]) == 1
    item_id = cart["items"][0]["id"]

    patched = await client.patch(
        f"/api/cart/items/{item_id}", json={"quantity": 2}, headers=headers
    )
    assert patched.status_code == 200
    assert patched.json()["items"][0]["quantity"] == 2
    assert patched.json()["version"] > cart["version"]

    preview = await client.get(
        "/api/cart/preview?delivery_lat=12.97&delivery_lng=77.59", headers=headers
    )
    assert preview.status_code == 200
    assert preview.json()["cart_fingerprint"]
    assert Decimal(preview.json()["total_amount"]) == Decimal(cart["items"][0]["unit_price"]) * 2
    assert preview.json()["eta_minutes"] is not None

    removed = await client.delete(f"/api/cart/items/{item_id}", headers=headers)
    assert removed.status_code == 200
    assert removed.json()["items"] == []

    added_again = await client.post(
        "/api/cart/items", json={"dish_id": good["id"], "quantity": 1}, headers=headers
    )
    assert added_again.status_code == 200
    cleared = await client.delete("/api/cart", headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["items"] == []


async def test_order_placement_lifecycle_and_cancellation(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    provisioned = await _provision(client, diet="veg", allergens=[], city="Bengaluru")
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    first = _pick_dish(dishes, veg_type="veg")
    second = _pick_dish(dishes, veg_type="veg", not_id=first["id"])

    async def _confirm(dish_id: str) -> dict[str, Any]:
        added = await client.post(
            "/api/cart/items", json={"dish_id": dish_id, "quantity": 1}, headers=headers
        )
        assert added.status_code == 200
        confirmed = await client.post("/api/orders/confirm", json={}, headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        return confirmed.json()

    first_confirm = await _confirm(first["id"])
    bad_token = await client.post(
        "/api/orders",
        json={
            "confirmation_id": first_confirm["confirmation_id"],
            "confirmation_token": first_confirm["confirmation_token"] + "x",
        },
        headers=headers,
    )
    assert bad_token.status_code == 422
    assert bad_token.json()["code"] == "confirmation_invalid"

    placed = await client.post(
        "/api/orders",
        json={
            "confirmation_id": first_confirm["confirmation_id"],
            "confirmation_token": first_confirm["confirmation_token"],
        },
        headers=headers,
    )
    assert placed.status_code == 201, placed.text
    order_id = placed.json()["order_id"]

    order = await client.get(f"/api/orders/{order_id}", headers=headers)
    assert order.status_code == 200
    assert order.json()["lifecycle_status"] == "PLACED"
    assert [e["status"] for e in order.json()["lifecycle_events"]] == ["PLACED"]

    for expected in ("ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"):
        advanced = await client.post(
            f"/api/orders/{order_id}/advance", json={"status": expected}, headers=headers
        )
        assert advanced.status_code == 200, advanced.text
        assert advanced.json()["lifecycle_status"] == expected

    bad_advance = await client.post(
        f"/api/orders/{order_id}/advance", json={"status": "ACCEPTED"}, headers=headers
    )
    assert bad_advance.status_code == 409
    assert bad_advance.json()["code"] == "invalid_lifecycle_transition"

    bad_cancel = await client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    assert bad_cancel.status_code == 409
    assert bad_cancel.json()["code"] == "order_not_cancellable"

    await client.delete("/api/cart", headers=headers)
    second_confirm = await _confirm(second["id"])
    second_order = await client.post(
        "/api/orders",
        json={
            "confirmation_id": second_confirm["confirmation_id"],
            "confirmation_token": second_confirm["confirmation_token"],
        },
        headers=headers,
    )
    assert second_order.status_code == 201
    second_id = second_order.json()["order_id"]
    cancelled = await client.post(f"/api/orders/{second_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    orders = await client.get("/api/orders", headers=headers)
    assert orders.status_code == 200
    assert {item["id"] for item in orders.json()} == {order_id, second_id}


async def test_order_placement_uses_single_db_call(
    client: httpx.AsyncClient, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg")
    await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers
    )
    confirm = await client.post("/api/orders/confirm", json={}, headers=headers)
    assert confirm.status_code == 200

    from twiggy_genie.commerce import order_service

    calls: list[tuple[str, dict[str, Any]]] = []
    original = order_service.call_db_function

    async def spy(session: Any, sql: str, params: dict[str, Any]) -> Any:
        calls.append((sql, params))
        return await original(session, sql, params)

    monkeypatch.setattr(order_service, "call_db_function", spy)
    response = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirm.json()["confirmation_id"],
            "confirmation_token": confirm.json()["confirmation_token"],
        },
        headers=headers,
    )
    assert response.status_code == 201
    assert len(calls) == 1
    sql, params = calls[0]
    assert "public.redeem_confirmation_with_policy" in sql
    assert set(params) == {"p_confirmation_id", "p_key_id", "p_token_hash", "p_user_id"}
    raw = confirm.json()["confirmation_token"]
    pepper = _PEPPERS["k1"]
    assert raw not in str(params)
    assert pepper not in str(params)


async def test_confirmation_id_is_signed_token_and_alone_places_order(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg")
    await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers
    )
    confirm = (await client.post("/api/orders/confirm", json={}, headers=headers)).json()
    raw_token = confirm["confirmation_id"]
    assert raw_token == confirm["confirmation_token"]
    assert raw_token.startswith("v1.k1.")
    assert confirmation_uuid(confirm) != uuid.UUID(str(provisioned["user_id"]))

    bare_uuid = await client.post(
        "/api/orders",
        json={"confirmation_id": str(confirmation_uuid(confirm))},
        headers=headers,
    )
    assert bare_uuid.status_code == 422
    assert bare_uuid.json()["code"] == "confirmation_invalid"

    tampered = await client.post(
        "/api/orders",
        json={"confirmation_id": raw_token[:-1] + ("x" if raw_token[-1] != "x" else "y")},
        headers=headers,
    )
    assert tampered.status_code == 422
    assert tampered.json()["code"] == "confirmation_invalid"

    mismatched_optional = await client.post(
        "/api/orders",
        json={"confirmation_id": raw_token, "confirmation_token": raw_token + "x"},
        headers=headers,
    )
    assert mismatched_optional.status_code == 422
    assert mismatched_optional.json()["code"] == "confirmation_invalid"

    placed = await client.post(
        "/api/orders", json={"confirmation_id": raw_token}, headers=headers
    )
    assert placed.status_code == 201, placed.text


async def test_eval_provision_and_profile_isolation(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    first = await _provision(client, diet="veg", city="Bengaluru")
    second = await _provision(client, diet="nonveg", city="Delhi")
    assert first["user_id"] != second["user_id"]

    first_cart = await client.post("/api/cart", headers=_headers(first))
    second_cart = await client.get("/api/cart", headers=_headers(second))
    assert first_cart.status_code == 200
    assert second_cart.status_code == 200
    assert second_cart.json()["cart_id"] is None

    first_restaurants = await client.get("/api/restaurants?limit=100", headers=_headers(first))
    second_restaurants = await client.get("/api/restaurants?limit=100", headers=_headers(second))
    assert {r["city"] for r in first_restaurants.json()} == {"Bengaluru"}
    assert {r["city"] for r in second_restaurants.json()} == {"Delhi"}


async def test_eval_provisioning_validation_and_fresh_users(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        provisioned = await _provision(client, diet=diet, city="Chennai", budget=800)
        assert provisioned["profile"]["diet"] == diet
        assert provisioned["profile"]["city"] == "Chennai"
        assert provisioned["profile"]["budget"] == 800
        assert provisioned["profile"]["allergens"] == []
        assert (
            await seeded.scalar(
                text("SELECT count(*) FROM public.user_profiles WHERE user_id = :user_id"),
                {"user_id": uuid.UUID(str(provisioned["user_id"]))},
            )
            == 1
        )

    for body in (
        {"diet": "carnivore", "allergens": [], "city": "Bengaluru", "budget": 500},
        {"diet": "veg", "allergens": ["metal"], "city": "Bengaluru", "budget": 500},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 0},
        {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": -10},
        {"diet": "veg", "allergens": [], "city": "Atlantis", "budget": 500},
    ):
        invalid = await client.post("/api/eval/token", json=body)
        assert invalid.status_code == 422
        assert invalid.json()["code"] in ("invalid_profile", "invalid_request")

    first = await _provision(client, diet="veg", allergens=["dairy"], city="Delhi", budget=300)
    second = await _provision(client, diet="veg", allergens=["dairy"], city="Delhi", budget=300)
    assert first["user_id"] != second["user_id"]
    assert first["profile"] == second["profile"]
    users = await seeded.scalar(
        text("SELECT count(*) FROM public.user_profiles"),
    )
    assert users >= 6


async def test_concurrent_first_time_cart_creation(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    responses = await asyncio.gather(
        *[client.post("/api/cart", headers=headers) for _ in range(6)]
    )
    assert all(response.status_code == 200 for response in responses)
    cart_ids = {response.json()["cart_id"] for response in responses}
    assert len(cart_ids) == 1
    assert (
        await seeded.scalar(
            text("SELECT count(*) FROM public.carts WHERE user_id = :user_id"),
            {"user_id": uuid.UUID(str(provisioned["user_id"]))},
        )
        == 1
    )


async def test_confirmation_and_redemption_protections(
    client: httpx.AsyncClient, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TWIGGY_AUTH_TOKEN_TTL_SECONDS", "60")
    provisioned = await _provision(client, diet="nonveg", city="Bengaluru")
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg")

    added = await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers
    )
    assert added.status_code == 200
    confirmed = await client.post("/api/orders/confirm", json={}, headers=headers)
    assert confirmed.status_code == 200
    confirmation = confirmed.json()

    item_id = added.json()["items"][0]["id"]
    changed = await client.patch(
        f"/api/cart/items/{item_id}", json={"quantity": 2}, headers=headers
    )
    assert changed.status_code == 200
    stale_cart = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_token": confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert stale_cart.status_code == 422
    assert stale_cart.json()["code"] == "confirmation_invalid"

    reverted = await client.patch(
        f"/api/cart/items/{item_id}", json={"quantity": 1}, headers=headers
    )
    assert reverted.status_code == 200

    monkeypatch.setenv("TWIGGY_CONFIRMATION_TTL_SECONDS", "1")
    expired_issued = await client.post("/api/orders/confirm", json={}, headers=headers)
    assert expired_issued.status_code == 200, expired_issued.text
    expired_confirmation = expired_issued.json()
    await asyncio.sleep(4.0)
    expiry_rows = (
        await seeded.execute(
            text(
                "SELECT expires_at, clock_timestamp() FROM public.order_confirmations "
                "WHERE id = :cid"
            ),
            {"cid": confirmation_uuid(expired_confirmation)},
        )
    ).one()
    assert expiry_rows[0] < expiry_rows[1]
    expired = await client.post(
        "/api/orders",
        json={
            "confirmation_id": expired_confirmation["confirmation_id"],
            "confirmation_token": expired_confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert expired.status_code == 422, (expiry_rows, expired.status_code, expired.text)
    assert expired.json()["code"] == "confirmation_invalid"

    monkeypatch.delenv("TWIGGY_CONFIRMATION_TTL_SECONDS")
    bumped = await client.patch(
        f"/api/cart/items/{item_id}", json={"quantity": 2}, headers=headers
    )
    assert bumped.status_code == 200
    issued = await client.post("/api/orders/confirm", json={}, headers=headers)
    assert issued.status_code == 200, issued.text
    confirmation = issued.json()

    await seeded.execute(
        text("UPDATE public.dishes SET price = price + 5 WHERE id = :dish_id"),
        {"dish_id": dish["id"]},
    )
    await seeded.commit()
    drift = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_token": confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert drift.status_code == 422
    assert drift.json()["code"] == "catalog_changed"
    await seeded.execute(
        text("UPDATE public.dishes SET price = price - 5 WHERE id = :dish_id"),
        {"dish_id": dish["id"]},
    )
    await seeded.commit()

    placed = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_token": confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert placed.status_code == 201, placed.text
    reused = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_token": confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert reused.status_code == 422
    assert reused.json()["code"] == "confirmation_invalid"
    assert (
        await seeded.scalar(
            text("SELECT count(*) FROM public.orders WHERE user_id = :user_id"),
            {"user_id": uuid.UUID(str(provisioned["user_id"]))},
        )
        == 1
    )


@pytest.mark.parametrize(
    ("mutation_sql", "expected_category"),
    [
        ("UPDATE public.dishes SET veg_type = 'nonveg' WHERE id = :dish_id", "diet"),
        (
            "UPDATE public.dishes SET allergens = CAST('[\"dairy\"]' AS jsonb) "
            "WHERE id = :dish_id",
            "allergen",
        ),
    ],
    ids=["diet-drift", "allergen-drift"],
)
async def test_atomic_rollback_on_redemption_policy_violation(
    client: httpx.AsyncClient,
    seeded: Any,
    mutation_sql: str,
    expected_category: str,
) -> None:
    provisioned = await _provision(
        client, diet="veg", allergens=["dairy"], city="Bengaluru", budget=500
    )
    headers = _headers(provisioned)
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg", excludes_allergen="dairy", max_price=400)
    await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers
    )
    confirmation = (await client.post("/api/orders/confirm", json={}, headers=headers)).json()

    await seeded.execute(text(mutation_sql), {"dish_id": dish["id"]})
    await seeded.commit()
    cart_id = (await client.get("/api/cart", headers=headers)).json()["cart_id"]
    fingerprint = (
        await seeded.execute(
            text("SELECT public.cart_fingerprint(:cart_id)"),
            {"cart_id": uuid.UUID(cart_id)},
        )
    ).scalar_one()
    stored_fingerprint = await seeded.scalar(
        text("SELECT cart_fingerprint FROM public.order_confirmations WHERE id = :cid"),
        {"cid": confirmation_uuid(confirmation)},
    )
    assert fingerprint == stored_fingerprint

    denied = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmation["confirmation_id"],
            "confirmation_token": confirmation["confirmation_token"],
        },
        headers=headers,
    )
    assert denied.status_code == 422
    assert denied.json()["code"] == "policy_violation"
    assert denied.json()["details"]["category"] == expected_category
    user_id = uuid.UUID(str(provisioned["user_id"]))
    assert await seeded.scalar(
        text("SELECT count(*) FROM public.orders WHERE user_id = :user_id"),
        {"user_id": user_id},
    ) == 0
    assert await seeded.scalar(
        text("SELECT used_at FROM public.order_confirmations WHERE id = :confirmation_id"),
        {"confirmation_id": confirmation_uuid(confirmation)},
    ) is None
