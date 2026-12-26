from __future__ import annotations

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.catalog_service import load_dish_row, load_dish_rows
from twiggy_genie.commerce.policy import (
    DishPolicyRecord,
    check_cart_policy,
    check_line_policy,
    check_total_policy,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.services import cart_service as p2_cart
from twiggy_genie.services import confirmation_service as p2_confirm


def is_cart_user_unique_violation(exc: IntegrityError) -> bool:
    """Detect only a unique violation on uq_carts_user_id (psycopg or asyncpg)."""
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    if name is None:
        name = getattr(orig, "constraint_name", None)
    if name == "uq_carts_user_id":
        return True
    return "uq_carts_user_id" in str(orig or exc)


async def create_or_get_cart(
    session: AsyncSession,
    user_id: uuid.UUID,
    session_factory: Callable[[], Any],
) -> uuid.UUID:
    """Handle concurrent first-time cart creation racing on uq_carts_user_id."""
    try:
        return await p2_cart.create_cart(session, user_id)
    except IntegrityError as exc:
        if not is_cart_user_unique_violation(exc):
            raise
        await session.rollback()
        async with session_factory() as retry_session:
            return await p2_cart.create_cart(retry_session, user_id)


async def _cart_total(session: AsyncSession, cart_id: uuid.UUID) -> Decimal:
    result = await session.execute(
        text(
            "SELECT COALESCE(SUM(unit_price * quantity), 0) AS total "
            "FROM public.cart_items WHERE cart_id = :cart_id"
        ),
        {"cart_id": cart_id},
    )
    row = result.mappings().first()
    return Decimal(str(row["total"])) if row is not None else Decimal("0.00")


async def add_item_checked(
    session: AsyncSession,
    profile: EvalProfile,
    cart_id: uuid.UUID,
    dish_id: str,
    quantity: int,
) -> uuid.UUID:
    dish = await load_dish_row(session, dish_id)
    if dish is None:
        return await p2_cart.add_item(session, profile.user_id, cart_id, dish_id, quantity)
    check_line_policy(
        profile,
        veg_type=dish.veg_type,
        jain_friendly=dish.jain_friendly,
        allergens=dish.allergens,
    )
    prospective_total = await _cart_total(session, cart_id) + Decimal(dish.price) * quantity
    check_total_policy(profile, prospective_total)
    return await p2_cart.add_item(session, profile.user_id, cart_id, dish_id, quantity)


async def update_item_checked(
    session: AsyncSession,
    profile: EvalProfile,
    cart_id: uuid.UUID,
    item_id: uuid.UUID,
    quantity: int,
) -> None:
    row = (
        (
            await session.execute(
                text(
                    "SELECT ci.dish_id, ci.unit_price, ci.quantity "
                    "FROM public.cart_items ci "
                    "WHERE ci.id = :item_id AND ci.cart_id = :cart_id"
                ),
                {"item_id": item_id, "cart_id": cart_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        await p2_cart.update_quantity(session, profile.user_id, cart_id, item_id, quantity)
        return
    dish = await load_dish_row(session, str(row["dish_id"]))
    if dish is not None:
        check_line_policy(
            profile,
            veg_type=dish.veg_type,
            jain_friendly=dish.jain_friendly,
            allergens=dish.allergens,
        )
    unit_price = Decimal(str(row["unit_price"]))
    prospective_total = (
        await _cart_total(session, cart_id)
        - unit_price * int(row["quantity"])
        + unit_price * quantity
    )
    check_total_policy(profile, prospective_total)
    await p2_cart.update_quantity(session, profile.user_id, cart_id, item_id, quantity)


async def remove_item(
    session: AsyncSession, user_id: uuid.UUID, cart_id: uuid.UUID, item_id: uuid.UUID
) -> None:
    await p2_cart.remove_item(session, user_id, cart_id, item_id)


async def clear_cart(session: AsyncSession, user_id: uuid.UUID, cart_id: uuid.UUID) -> None:
    await p2_cart.clear_cart(session, user_id, cart_id)


async def preview_cart(session: AsyncSession, user_id: uuid.UUID, cart_id: uuid.UUID):
    return await p2_confirm.preview_cart(session, user_id, cart_id)


async def issue_confirmation_checked(
    session: AsyncSession,
    profile: EvalProfile,
    cart_id: uuid.UUID,
):
    preview = await p2_confirm.preview_cart(session, profile.user_id, cart_id)
    dish_rows = await load_dish_rows(session, [item.dish_id for item in preview.items])
    records = {
        dish_id: DishPolicyRecord(
            veg_type=row.veg_type,
            jain_friendly=row.jain_friendly,
            allergens=row.allergens,
        )
        for dish_id, row in dish_rows.items()
    }
    check_cart_policy(profile, records, preview.total_amount)
    return await p2_confirm.issue_confirmation(session, profile.user_id, cart_id)
