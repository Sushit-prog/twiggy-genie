from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tests.conftest import _AUTH_SECRET, _PEPPERS
from tests.test_commerce_api import _catalog_dishes, _headers, _pick_dish, _provision

from twiggy_genie.commerce import auth_tokens

pytestmark = pytest.mark.integration

_API_FUNCTIONS = (
    "provision_eval_user(text, jsonb, text, integer)",
    "advance_order_lifecycle(uuid, uuid, text)",
    "cancel_order_before_preparing(uuid, uuid, timestamptz)",
    "redeem_confirmation_with_policy(uuid, varchar, varchar, uuid)",
)
_TRIGGER_FUNCTIONS = ("tg_orders_lifecycle_init()", "tg_user_profiles_immutable()")
_REQUIRED_SELECT_TABLES = (
    "restaurants",
    "dishes",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "order_lifecycle_events",
    "users",
    "user_profiles",
)
_NO_DML_TABLES = (
    "restaurants",
    "dishes",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "order_confirmations",
    "order_lifecycle_events",
    "users",
    "user_profiles",
    "evaluation_intents",
)


def _assert_no_leaks(body: str) -> None:
    forbidden = [
        _AUTH_SECRET,
        *_PEPPERS.values(),
        "change-me",
        "P2:",
        "password",
        "pg_catalog",
        "secret",
        "psycopg",
        "asyncpg",
    ]
    for token in forbidden:
        assert token not in body


async def test_runtime_role_has_least_privilege_table_access(app_session: Any) -> None:
    assert await app_session.scalar(text("SELECT current_user")) == "twiggy_app"
    assert not await app_session.scalar(
        text("SELECT pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER')")
    )

    for table in _REQUIRED_SELECT_TABLES:
        assert await app_session.scalar(
            text("SELECT pg_catalog.has_table_privilege('twiggy_app', :table, 'SELECT')"),
            {"table": f"public.{table}"},
        )
    for column in (
        "id",
        "user_id",
        "cart_id",
        "restaurant_id",
        "cart_version",
        "cart_fingerprint",
        "total_amount",
        "currency",
        "key_id",
        "expires_at",
        "used_at",
        "revoked_at",
        "created_at",
    ):
        assert await app_session.scalar(
            text(
                "SELECT pg_catalog.has_column_privilege("
                "'twiggy_app', 'public.order_confirmations', :column, 'SELECT')"
            ),
            {"column": column},
        )
    assert not await app_session.scalar(
        text(
            "SELECT pg_catalog.has_column_privilege("
            "'twiggy_app', 'public.order_confirmations', 'token_hash', 'SELECT')"
        )
    )
    for table in _NO_DML_TABLES:
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            assert not await app_session.scalar(
                text(
                    "SELECT pg_catalog.has_table_privilege('twiggy_app', :table, :privilege)"
                ),
                {"table": f"public.{table}", "privilege": privilege},
            )


async def test_security_definer_functions_are_hardened(app_session: Any) -> None:
    for signature in _API_FUNCTIONS + _TRIGGER_FUNCTIONS:
        row = (
            await app_session.execute(
                text(
                    "SELECT p.proowner::regrole::text AS owner, "
                    "p.prosecdef, p.proconfig, p.proacl "
                    "FROM pg_catalog.pg_proc p "
                    f"WHERE p.oid = 'public.{signature}'::regprocedure"
                )
            )
        ).mappings().one()
        assert row["owner"] == "twiggy_owner"
        assert row["prosecdef"] is True
        assert row["proconfig"] is not None
        assert any("search_path=pg_catalog, pg_temp" in setting for setting in row["proconfig"])
        acl = row["proacl"] or []
        assert not any(entry.startswith("=") for entry in acl)

    for signature in _API_FUNCTIONS:
        assert await app_session.scalar(
            text(
                "SELECT pg_catalog.has_function_privilege('twiggy_app', "
                f"'public.{signature}'::regprocedure, 'EXECUTE')"
            )
        )
    for signature in _TRIGGER_FUNCTIONS:
        assert not await app_session.scalar(
            text(
                "SELECT pg_catalog.has_function_privilege('twiggy_app', "
                f"'public.{signature}'::regprocedure, 'EXECUTE')"
            )
        )


async def test_api_errors_are_sanitized_and_never_expose_secrets(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    unauthorized = await client.get("/api/cart")
    assert unauthorized.status_code == 401
    _assert_no_leaks(unauthorized.text)

    malformed = await client.get("/api/cart", headers={"Authorization": "Bearer not-a-token"})
    assert malformed.status_code == 401
    _assert_no_leaks(malformed.text)

    provisioned = await _provision(client, diet="veg", allergens=["dairy"])
    headers = _headers(provisioned)
    original_time = auth_tokens.time.time
    auth_tokens.time.time = lambda: original_time() + 10  # type: ignore[method-assign]
    try:
        expired = await client.get("/api/cart", headers=headers)
    finally:
        auth_tokens.time.time = original_time  # type: ignore[method-assign]
    assert expired.status_code == 401
    _assert_no_leaks(expired.text)

    missing = await client.get("/api/dishes/does-not-exist", headers=headers)
    assert missing.status_code == 404
    _assert_no_leaks(missing.text)

    invalid_body = await client.post(
        "/api/eval/token",
        json={"diet": "carnivore", "allergens": [], "city": "Bengaluru", "unexpected": 1},
    )
    assert invalid_body.status_code == 422
    assert invalid_body.json()["code"] == "invalid_request"
    _assert_no_leaks(invalid_body.text)

    weakening = await client.get("/api/restaurants?diet=nonveg", headers=headers)
    assert weakening.status_code == 422
    assert weakening.json()["code"] == "conflicting_filter"
    _assert_no_leaks(weakening.text)

    dishes = await _catalog_dishes(seeded)
    forbidden = _pick_dish(dishes, veg_type="nonveg", excludes_allergen="dairy")
    if forbidden is not None:
        add_forbidden = await client.post(
            "/api/cart/items",
            json={"dish_id": forbidden["id"], "quantity": 1},
            headers=headers,
        )
        assert add_forbidden.status_code == 422
        assert add_forbidden.json()["code"] == "policy_violation"
        assert add_forbidden.json()["details"]["category"] == "diet"
        _assert_no_leaks(add_forbidden.text)


async def test_confirmation_redemption_is_user_bound_and_secret_free(
    client: httpx.AsyncClient, seeded: Any
) -> None:
    first = await _provision(client, diet="veg")
    second = await _provision(client, diet="veg")
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg")

    added = await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=_headers(first)
    )
    assert added.status_code == 200
    confirm = await client.post("/api/orders/confirm", json={}, headers=_headers(first))
    assert confirm.status_code == 200
    body = confirm.json()
    raw_token = body["confirmation_token"]
    assert body["confirmation_id"] == raw_token

    wrong_user = await client.post(
        "/api/orders",
        json={"confirmation_id": body["confirmation_id"]},
        headers=_headers(second),
    )
    assert wrong_user.status_code == 422
    assert wrong_user.json()["code"] == "confirmation_invalid"
    _assert_no_leaks(wrong_user.text)

    wrong_confirmation = await client.post(
        "/api/orders",
        json={"confirmation_id": str(uuid.uuid4())},
        headers=_headers(first),
    )
    assert wrong_confirmation.status_code == 422
    assert wrong_confirmation.json()["code"] == "confirmation_invalid"
    _assert_no_leaks(wrong_confirmation.text)

    mismatched = await client.post(
        "/api/orders",
        json={"confirmation_id": raw_token, "confirmation_token": str(uuid.uuid4())},
        headers=_headers(first),
    )
    assert mismatched.status_code == 422
    assert mismatched.json()["code"] == "confirmation_invalid"
    _assert_no_leaks(mismatched.text)


async def test_runtime_role_cannot_bypass_functions_or_committee_writes(app_session: Any) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        await app_session.execute(
            text("INSERT INTO public.users (id) VALUES (gen_random_uuid())")
        )
    await app_session.rollback()
    with pytest.raises(DBAPIError, match="permission denied"):
        await app_session.execute(
            text(
                "INSERT INTO public.order_lifecycle_events "
                "(id, order_id, user_id, step, status) "
                "VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 1, 'PLACED')"
            )
        )
    await app_session.rollback()
    for signature in _TRIGGER_FUNCTIONS:
        assert not await app_session.scalar(
            text(
                "SELECT pg_catalog.has_function_privilege('twiggy_app', "
                f"'public.{signature}'::regprocedure, 'EXECUTE')"
            )
        )
    triggers = set(
        (
            await app_session.execute(
                text(
                    "SELECT c.relname, t.tgname FROM pg_catalog.pg_trigger t "
                    "JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
                    "WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal"
                )
            )
        ).all()
    )
    assert ("orders", "trg_orders_lifecycle_init") in triggers
    assert ("user_profiles", "trg_user_profiles_immutable") in triggers
