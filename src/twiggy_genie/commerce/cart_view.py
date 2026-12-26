from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.errors import EtaCoordinatesRequiredError
from twiggy_genie.commerce.eta import order_eta_minutes
from twiggy_genie.commerce.policy import DishPolicyRecord, check_cart_policy
from twiggy_genie.commerce.profile import EvalProfile


def empty_cart(user_id: uuid.UUID) -> dict[str, Any]:
    return {
        "cart_id": None,
        "user_id": str(user_id),
        "restaurant_id": None,
        "version": None,
        "items": [],
        "total_amount": "0.00",
        "eta_minutes": None,
    }


def _validate_coords(delivery_lat: float | None, delivery_lng: float | None) -> None:
    if (delivery_lat is None) != (delivery_lng is None):
        raise EtaCoordinatesRequiredError("both delivery_lat and delivery_lng are required")
    if (
        delivery_lat is not None
        and delivery_lng is not None
        and (not (-90.0 <= delivery_lat <= 90.0) or not (-180.0 <= delivery_lng <= 180.0))
    ):
        raise EtaCoordinatesRequiredError("delivery coordinates out of range")


async def get_cart_id_for_user(session: AsyncSession, user_id: uuid.UUID) -> uuid.UUID | None:
    result = await session.execute(
        text("SELECT id FROM public.carts WHERE user_id = :user_id"), {"user_id": user_id}
    )
    row = result.first()
    return None if row is None else uuid.UUID(str(row[0]))


async def get_cart_view(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID | None,
    *,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
) -> dict[str, Any]:
    _validate_coords(delivery_lat, delivery_lng)
    if cart_id is None:
        return empty_cart(user_id)

    cart = (
        (
            await session.execute(
                text(
                    "SELECT id, user_id, restaurant_id, version "
                    "FROM public.carts WHERE id = :cart_id AND user_id = :user_id"
                ),
                {"cart_id": cart_id, "user_id": user_id},
            )
        )
        .mappings()
        .first()
    )
    if cart is None:
        return empty_cart(user_id)

    rows = (
        (
            await session.execute(
                text(
                    "SELECT ci.id, ci.dish_id, ci.restaurant_id, ci.name_at_add, "
                    "ci.quantity, ci.unit_price, d.prep_minutes, "
                    "r.lat AS restaurant_lat, r.lng AS restaurant_lng "
                    "FROM public.cart_items ci "
                    "JOIN public.dishes d ON d.id = ci.dish_id "
                    "JOIN public.restaurants r ON r.id = ci.restaurant_id "
                    "WHERE ci.cart_id = :cart_id ORDER BY ci.created_at, ci.id"
                ),
                {"cart_id": cart_id},
            )
        )
        .mappings()
        .all()
    )

    items: list[dict[str, Any]] = []
    total = Decimal("0.00")
    max_prep = 0
    restaurant_lat: float | None = None
    restaurant_lng: float | None = None
    for row in rows:
        line_total = Decimal(str(row["unit_price"])) * int(row["quantity"])
        total += line_total
        max_prep = max(max_prep, int(row["prep_minutes"]))
        restaurant_lat = float(row["restaurant_lat"])
        restaurant_lng = float(row["restaurant_lng"])
        items.append(
            {
                "id": str(row["id"]),
                "dish_id": str(row["dish_id"]),
                "restaurant_id": str(row["restaurant_id"]),
                "name": str(row["name_at_add"]),
                "quantity": int(row["quantity"]),
                "unit_price": str(row["unit_price"]),
                "line_total": str(line_total.quantize(Decimal("0.01"))),
            }
        )

    eta: int | None = None
    if (
        delivery_lat is not None
        and delivery_lng is not None
        and restaurant_lat is not None
        and restaurant_lng is not None
        and items
    ):
        eta = order_eta_minutes(
            restaurant_lat, restaurant_lng, delivery_lat, delivery_lng, max_prep
        )

    return {
        "cart_id": str(cart["id"]),
        "user_id": str(cart["user_id"]),
        "restaurant_id": cart["restaurant_id"],
        "version": int(cart["version"]),
        "items": items,
        "total_amount": str(total.quantize(Decimal("0.01"))),
        "eta_minutes": eta,
    }


async def load_cart_policy_records(
    session: AsyncSession, cart_id: uuid.UUID
) -> tuple[dict[str, DishPolicyRecord], Decimal]:
    rows = (
        (
            await session.execute(
                text(
                    "SELECT ci.dish_id, ci.quantity, ci.unit_price, d.veg_type, "
                    "d.jain_friendly, d.allergens "
                    "FROM public.cart_items ci JOIN public.dishes d ON d.id = ci.dish_id "
                    "WHERE ci.cart_id = :cart_id"
                ),
                {"cart_id": cart_id},
            )
        )
        .mappings()
        .all()
    )
    records: dict[str, DishPolicyRecord] = {}
    total = Decimal("0.00")
    for row in rows:
        records[str(row["dish_id"])] = DishPolicyRecord(
            veg_type=str(row["veg_type"]),
            jain_friendly=bool(row["jain_friendly"]),
            allergens=tuple(str(a) for a in (row["allergens"] or [])),
        )
        total += Decimal(str(row["unit_price"])) * int(row["quantity"])
    return records, total


def assert_cart_policy(
    profile: EvalProfile, records: dict[str, DishPolicyRecord], total: Decimal
) -> None:
    check_cart_policy(profile, records, total)
