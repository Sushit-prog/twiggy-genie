from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.services.errors import call_db_function

LIFECYCLE_ORDER = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)


async def advance_order_lifecycle(
    session: AsyncSession,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    target_status: str,
) -> dict[str, Any]:
    result = await call_db_function(
        session,
        "SELECT public.advance_order_lifecycle(:p_user_id, :p_order_id, :p_target_status)",
        {
            "p_user_id": user_id,
            "p_order_id": order_id,
            "p_target_status": target_status,
        },
    )
    return dict(result.scalar_one())


async def cancel_order_before_preparing(
    session: AsyncSession,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
) -> dict[str, Any]:
    result = await call_db_function(
        session,
        "SELECT public.cancel_order_before_preparing(:p_user_id, :p_order_id, :p_cancelled_at)",
        {"p_user_id": user_id, "p_order_id": order_id, "p_cancelled_at": None},
    )
    return dict(result.scalar_one())


async def list_lifecycle_events(
    session: AsyncSession, user_id: uuid.UUID, order_id: uuid.UUID
) -> list[dict[str, Any]]:
    result = await session.execute(
        text(
            "SELECT step, status, created_at FROM public.order_lifecycle_events "
            "WHERE order_id = :order_id AND user_id = :user_id ORDER BY step"
        ),
        {"order_id": order_id, "user_id": user_id},
    )
    return [
        {
            "step": int(row["step"]),
            "status": str(row["status"]),
            "created_at": row["created_at"],
        }
        for row in result.mappings().all()
    ]
