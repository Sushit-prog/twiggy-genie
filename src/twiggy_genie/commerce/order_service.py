from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.lifecycle_service import list_lifecycle_events
from twiggy_genie.services.confirmation_tokens import ParsedToken
from twiggy_genie.services.errors import call_db_function


async def provision_eval_user(
    session: AsyncSession,
    diet: str,
    allergens: Sequence[str],
    city: str,
    budget: int | None,
) -> dict[str, Any]:
    result = await call_db_function(
        session,
        "SELECT public.provision_eval_user("
        ":p_diet, CAST(:p_allergens AS jsonb), :p_city, :p_budget)",
        {
            "p_diet": diet,
            "p_allergens": json.dumps(list(allergens)),
            "p_city": city,
            "p_budget": budget,
        },
    )
    return dict(result.scalar_one())


async def redeem_confirmation_with_policy(
    session: AsyncSession, parsed: ParsedToken, user_id: uuid.UUID
) -> uuid.UUID:
    """Single atomic database call enforcing final policy then P2 redemption."""
    result = await call_db_function(
        session,
        "SELECT public.redeem_confirmation_with_policy("
        ":p_confirmation_id, :p_key_id, :p_token_hash, :p_user_id)",
        {
            "p_confirmation_id": parsed.confirmation_id,
            "p_key_id": parsed.key_id,
            "p_token_hash": parsed.token_hash,
            "p_user_id": user_id,
        },
    )
    return uuid.UUID(str(result.scalar_one()))


async def get_order(
    session: AsyncSession, user_id: uuid.UUID, order_id: uuid.UUID
) -> dict[str, Any]:
    result = await call_db_function(
        session,
        "SELECT public.get_order(:p_user_id, :p_order_id)",
        {"p_user_id": user_id, "p_order_id": order_id},
    )
    order = dict(result.scalar_one())
    events = await list_lifecycle_events(session, user_id, order_id)
    order["lifecycle_status"] = events[-1]["status"] if events else None
    order["lifecycle_events"] = events
    return order


async def list_orders(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                text(
                    "SELECT o.id, o.user_id, o.restaurant_id, o.confirmation_id, o.status, "
                    "o.total_amount, o.currency, o.created_at, o.confirmed_at, o.cancelled_at "
                    "FROM public.orders o WHERE o.user_id = :user_id ORDER BY o.created_at, o.id"
                ),
                {"user_id": user_id},
            )
        )
        .mappings()
        .all()
    )
    orders: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        events = await list_lifecycle_events(session, user_id, uuid.UUID(str(item["id"])))
        item["lifecycle_status"] = events[-1]["status"] if events else None
        item["lifecycle_events"] = events
        orders.append(item)
    return orders
