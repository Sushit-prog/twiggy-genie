from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.services.confirmation_tokens import (
    ConfirmationKeyProvider,
    get_key_provider,
    parse_token,
)
from twiggy_genie.services.errors import call_db_function


async def redeem_confirmation(
    session: AsyncSession,
    raw_token: str,
    user_id: uuid.UUID,
    *,
    provider: ConfirmationKeyProvider | None = None,
) -> uuid.UUID:
    active_provider = get_key_provider(provider)
    parsed = parse_token(raw_token, active_provider)
    result = await call_db_function(
        session,
        "SELECT public.redeem_confirmation("
        ":p_confirmation_id, :p_key_id, :p_token_hash, :p_user_id)",
        {
            "p_confirmation_id": parsed.confirmation_id,
            "p_key_id": parsed.key_id,
            "p_token_hash": parsed.token_hash,
            "p_user_id": user_id,
        },
    )
    return uuid.UUID(str(result.scalar_one()))


async def cancel_order(
    session: AsyncSession,
    user_id: uuid.UUID,
    order_id: uuid.UUID,
    *,
    cancelled_at: datetime | None = None,
) -> None:
    await call_db_function(
        session,
        "SELECT public.cancel_order(:p_user_id, :p_order_id, :p_cancelled_at)",
        {
            "p_user_id": user_id,
            "p_order_id": order_id,
            "p_cancelled_at": cancelled_at,
        },
    )


async def get_order(
    session: AsyncSession, user_id: uuid.UUID, order_id: uuid.UUID
) -> dict[str, Any]:
    result = await call_db_function(
        session,
        "SELECT public.get_order(:p_user_id, :p_order_id)",
        {"p_user_id": user_id, "p_order_id": order_id},
    )
    return dict(result.scalar_one())
