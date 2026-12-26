from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.services.confirmation_tokens import (
    ConfirmationKeyProvider,
    IssuedToken,
    issue_token,
)
from twiggy_genie.services.errors import call_db_function


@dataclass(frozen=True)
class PreviewLine:
    dish_id: str
    name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class OrderPreview:
    cart_id: uuid.UUID
    user_id: uuid.UUID
    restaurant_id: str
    cart_version: int
    currency: str
    total_amount: Decimal
    cart_fingerprint: str
    items: tuple[PreviewLine, ...]


@dataclass(frozen=True)
class IssuedConfirmation:
    confirmation_id: uuid.UUID
    raw_token: str
    key_id: str
    expires_at: datetime


async def preview_cart(
    session: AsyncSession, user_id: uuid.UUID, cart_id: uuid.UUID
) -> OrderPreview:
    result = await call_db_function(
        session,
        "SELECT public.cart_preview(:p_user_id, :p_cart_id)",
        {"p_user_id": user_id, "p_cart_id": cart_id},
    )
    payload = result.scalar_one()
    return OrderPreview(
        cart_id=uuid.UUID(str(payload["cart_id"])),
        user_id=uuid.UUID(str(payload["user_id"])),
        restaurant_id=str(payload["restaurant_id"]),
        cart_version=int(payload["cart_version"]),
        currency=str(payload["currency"]),
        total_amount=Decimal(str(payload["total_amount"])),
        cart_fingerprint=str(payload["cart_fingerprint"]),
        items=tuple(
            PreviewLine(
                dish_id=str(item["dish_id"]),
                name=str(item["name"]),
                quantity=int(item["quantity"]),
                unit_price=Decimal(str(item["unit_price"])),
                line_total=Decimal(str(item["line_total"])),
            )
            for item in payload["items"]
        ),
    )


async def issue_confirmation(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID,
    *,
    provider: ConfirmationKeyProvider | None = None,
    ttl_seconds: int | None = None,
) -> IssuedConfirmation:
    confirmation_id = uuid.uuid4()
    token: IssuedToken = issue_token(confirmation_id, provider=provider, ttl_seconds=ttl_seconds)
    await call_db_function(
        session,
        "SELECT public.issue_confirmation("
        ":p_confirmation_id, :p_user_id, :p_cart_id, "
        ":p_token_hash, :p_key_id, :p_expires_at)",
        {
            "p_confirmation_id": confirmation_id,
            "p_user_id": user_id,
            "p_cart_id": cart_id,
            "p_token_hash": token.token_hash,
            "p_key_id": token.key_id,
            "p_expires_at": token.expires_at,
        },
    )
    return IssuedConfirmation(
        confirmation_id=confirmation_id,
        raw_token=token.raw_token,
        key_id=token.key_id,
        expires_at=token.expires_at,
    )
