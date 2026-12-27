from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from tests.test_commerce_api import _catalog_dishes, _pick_dish

from twiggy_genie.commerce.auth_tokens import verify_bearer_token
from twiggy_genie.commerce.passwords import hash_password, verify_password

pytestmark = pytest.mark.integration

_AUTH_FUNCTIONS = (
    "register_user(text, text, text, jsonb, text, text, integer)",
    "get_user_auth_by_email(text)",
)


def test_scrypt_hash_is_salted_and_verifies() -> None:
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first.startswith("scrypt$16384$8$1$")
    assert first != second
    assert verify_password("correct horse battery staple", first)
    assert not verify_password("wrong credential", first)
    assert not verify_password("correct horse battery staple", "not-a-valid-hash")


async def test_signup_login_tokens_and_user_isolation(
    client: httpx.AsyncClient, seeded: Any, app_session: Any
) -> None:
    signup_a = {
        "email": "Alice@Example.com",
        "password": "first-account-secret",
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "address": "12 Indiranagar 100 Feet Road",
        "budget": 400,
    }
    signup_b = {
        "email": "bob@example.com",
        "password": "second-account-secret",
        "diet": "jain",
        "allergens": [],
        "city": "Pune",
        "address": "  FC Road 45, Shivajinagar  ",
        "budget": None,
    }
    created_a = await client.post("/api/auth/signup", json=signup_a)
    created_b = await client.post("/api/auth/signup", json=signup_b)
    assert created_a.status_code == 201, created_a.text
    assert created_b.status_code == 201, created_b.text
    body_a = created_a.json()
    body_b = created_b.json()
    assert body_a["token_type"] == "bearer"
    assert body_a["email"] == "alice@example.com"
    assert body_a["profile"] == {
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "address": "12 Indiranagar 100 Feet Road",
        "budget": 400,
    }
    assert body_b["profile"] == {
        "diet": "jain",
        "allergens": [],
        "city": "Pune",
        "address": "FC Road 45, Shivajinagar",
        "budget": None,
    }
    user_a = uuid.UUID(body_a["user_id"])
    user_b = uuid.UUID(body_b["user_id"])
    stored_address = await app_session.scalar(
        text("SELECT address FROM public.user_profiles WHERE user_id = :user_id"),
        {"user_id": user_a},
    )
    assert stored_address == "12 Indiranagar 100 Feet Road"
    assert user_a != user_b
    assert verify_bearer_token(body_a["token"]) == user_a
    assert verify_bearer_token(body_b["token"]) == user_b
    assert body_a["token"] != body_b["token"]

    headers_a = {"Authorization": f"Bearer {body_a['token']}"}
    headers_b = {"Authorization": f"Bearer {body_b['token']}"}
    profile_a = await client.get("/api/genie/profile", headers=headers_a)
    profile_b = await client.get("/api/genie/profile", headers=headers_b)
    assert profile_a.json()["user_id"] == str(user_a)
    assert profile_a.json()["diet"] == "veg"
    assert profile_a.json()["address"] == "12 Indiranagar 100 Feet Road"
    assert profile_b.json()["user_id"] == str(user_b)
    assert profile_b.json()["diet"] == "jain"
    assert profile_b.json()["address"] == "FC Road 45, Shivajinagar"

    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg", jain=True, excludes_allergen="peanut")
    added = await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers_a
    )
    assert added.status_code == 200
    cart_b = await client.get("/api/cart", headers=headers_b)
    assert cart_b.status_code == 200
    assert cart_b.json()["items"] == []
    assert cart_b.json()["user_id"] == str(user_b)

    logged_in = await client.post(
        "/api/auth/login",
        json={"email": "  ALICE@example.com  ", "password": "first-account-secret"},
    )
    assert logged_in.status_code == 200, logged_in.text
    assert logged_in.json()["user_id"] == str(user_a)
    assert logged_in.json()["profile"]["address"] == "12 Indiranagar 100 Feet Road"
    assert verify_bearer_token(logged_in.json()["token"]) == user_a

    wrong = await client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "not-the-right-secret"},
    )
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "unauthorized"

    duplicate = await client.post("/api/auth/signup", json=signup_a)
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "email_already_registered"

    with pytest.raises(ProgrammingError, match="permission denied"):
        await app_session.execute(text("SELECT password_hash FROM public.user_credentials LIMIT 1"))
    await app_session.rollback()


async def test_auth_functions_are_hardened(app_session: Any) -> None:
    for signature in _AUTH_FUNCTIONS:
        row = (
            await app_session.execute(
                text(
                    "SELECT p.proowner::regrole::text AS owner, p.prosecdef, p.proconfig, p.proacl "
                    f"FROM pg_catalog.pg_proc p WHERE p.oid = 'public.{signature}'::regprocedure"
                )
            )
        ).mappings().one()
        assert row["owner"] == "twiggy_owner"
        assert row["prosecdef"] is True
        assert any("search_path=pg_catalog, pg_temp" in s for s in (row["proconfig"] or []))
        assert not any(entry.startswith("=") for entry in (row["proacl"] or []))
        assert await app_session.scalar(
            text(
                "SELECT pg_catalog.has_function_privilege('twiggy_app', "
                f"'public.{signature}'::regprocedure, 'EXECUTE')"
            )
        )
    assert not await app_session.scalar(
        text("SELECT has_table_privilege('twiggy_app', 'public.user_credentials', 'SELECT')")
    )
    assert not any(
        entry.startswith("=")
        for entry in (
            await app_session.scalar(
                text(
                    "SELECT relacl FROM pg_catalog.pg_class "
                    "WHERE oid = 'public.user_credentials'::regclass"
                )
            )
            or []
        )
    )


async def test_signup_rejects_invalid_input(client: httpx.AsyncClient) -> None:
    weak = await client.post(
        "/api/auth/signup",
        json={
            "email": "weak@example.com",
            "password": "short",
            "diet": "veg",
            "city": "Pune",
        },
    )
    assert weak.status_code == 422
    invalid_email = await client.post(
        "/api/auth/signup",
        json={
            "email": "not-an-email",
            "password": "strong-enough-secret",
            "diet": "veg",
            "city": "Pune",
            "address": "18 MG Road",
        },
    )
    assert invalid_email.status_code == 422
    missing_address = await client.post(
        "/api/auth/signup",
        json={
            "email": "no-address@example.com",
            "password": "strong-enough-secret",
            "diet": "veg",
            "city": "Pune",
        },
    )
    assert missing_address.status_code == 422
    blank_address = await client.post(
        "/api/auth/signup",
        json={
            "email": "blank-address@example.com",
            "password": "strong-enough-secret",
            "diet": "veg",
            "city": "Pune",
            "address": "   ",
        },
    )
    assert blank_address.status_code == 422
