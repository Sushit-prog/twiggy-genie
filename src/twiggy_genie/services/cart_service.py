from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.services.errors import call_db_function


async def create_cart(session: AsyncSession, user_id: uuid.UUID) -> uuid.UUID:
    result = await call_db_function(
        session,
        "SELECT public.create_cart(:p_user_id)",
        {"p_user_id": user_id},
    )
    return uuid.UUID(str(result.scalar_one()))


async def add_item(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID,
    dish_id: str,
    quantity: int,
) -> uuid.UUID:
    result = await call_db_function(
        session,
        "SELECT public.add_cart_item(:p_user_id, :p_cart_id, :p_dish_id, :p_quantity)",
        {
            "p_user_id": user_id,
            "p_cart_id": cart_id,
            "p_dish_id": dish_id,
            "p_quantity": quantity,
        },
    )
    return uuid.UUID(str(result.scalar_one()))


async def update_quantity(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID,
    item_id: uuid.UUID,
    quantity: int,
) -> None:
    await call_db_function(
        session,
        "SELECT public.update_cart_item_quantity("
        ":p_user_id, :p_cart_id, :p_cart_item_id, :p_quantity)",
        {
            "p_user_id": user_id,
            "p_cart_id": cart_id,
            "p_cart_item_id": item_id,
            "p_quantity": quantity,
        },
    )


async def remove_item(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID,
    item_id: uuid.UUID,
) -> None:
    await call_db_function(
        session,
        "SELECT public.remove_cart_item(:p_user_id, :p_cart_id, :p_cart_item_id)",
        {
            "p_user_id": user_id,
            "p_cart_id": cart_id,
            "p_cart_item_id": item_id,
        },
    )


async def clear_cart(session: AsyncSession, user_id: uuid.UUID, cart_id: uuid.UUID) -> None:
    await call_db_function(
        session,
        "SELECT public.clear_cart(:p_user_id, :p_cart_id)",
        {"p_user_id": user_id, "p_cart_id": cart_id},
    )
