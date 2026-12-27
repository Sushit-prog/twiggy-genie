from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.passwords import hash_password
from twiggy_genie.services.errors import call_db_function


async def register_user(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    diet: str,
    allergens: Sequence[str],
    city: str,
    address: str,
    budget: int | None,
) -> dict[str, Any]:
    password_hash = hash_password(password)
    result = await call_db_function(
        session,
        "SELECT public.register_user("
        ":p_email, :p_password_hash, :p_diet, CAST(:p_allergens AS jsonb), "
        ":p_city, :p_address, :p_budget)",
        {
            "p_email": email.strip().lower(),
            "p_password_hash": password_hash,
            "p_diet": diet,
            "p_allergens": json.dumps(list(allergens)),
            "p_city": city,
            "p_address": address.strip(),
            "p_budget": budget,
        },
    )
    return dict(result.scalar_one())


async def get_user_auth_by_email(
    session: AsyncSession, email: str
) -> dict[str, Any] | None:
    result = await call_db_function(
        session,
        "SELECT public.get_user_auth_by_email(:p_email)",
        {"p_email": email.strip().lower()},
    )
    value = result.scalar_one()
    return None if value is None else dict(value)
