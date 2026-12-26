from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.api.deps import get_current_profile, get_current_user_id, get_session
from twiggy_genie.api.schemas import (
    AdvanceLifecycleRequest,
    LifecycleEventResponse,
    OrderItemResponse,
    OrderResponse,
    PlaceOrderRequest,
    PlaceOrderResponse,
)
from twiggy_genie.commerce.errors import LifecycleTransitionError
from twiggy_genie.commerce.lifecycle_service import (
    LIFECYCLE_ORDER,
    advance_order_lifecycle,
    cancel_order_before_preparing,
)
from twiggy_genie.commerce.order_service import (
    get_order,
    list_orders,
    redeem_confirmation_with_policy,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.services.confirmation_tokens import get_key_provider, parse_token
from twiggy_genie.services.errors import ConfirmationInvalidError

router = APIRouter(prefix="/api/orders", tags=["orders"])


def _order_response(payload: dict[str, Any]) -> OrderResponse:
    return OrderResponse(
        id=uuid.UUID(str(payload["id"])),
        user_id=uuid.UUID(str(payload["user_id"])),
        restaurant_id=str(payload["restaurant_id"]),
        confirmation_id=(
            uuid.UUID(str(payload["confirmation_id"]))
            if payload.get("confirmation_id") is not None
            else None
        ),
        status=str(payload["status"]),
        total_amount=str(payload["total_amount"]),
        currency=str(payload["currency"]),
        created_at=payload["created_at"],
        confirmed_at=payload["confirmed_at"],
        cancelled_at=payload.get("cancelled_at"),
        items=[OrderItemResponse(**item) for item in (payload.get("items") or [])],
        lifecycle_status=payload.get("lifecycle_status"),
        lifecycle_events=[
            LifecycleEventResponse(**event) for event in (payload.get("lifecycle_events") or [])
        ],
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=PlaceOrderResponse)
async def place_order(
    payload: PlaceOrderRequest,
    session: AsyncSession = Depends(get_session),
    user_id: uuid.UUID = Depends(get_current_user_id),
) -> PlaceOrderResponse:
    parsed = parse_token(payload.confirmation_token, get_key_provider())
    if parsed.confirmation_id != payload.confirmation_id:
        raise ConfirmationInvalidError("P2: invalid confirmation token")
    order_id = await redeem_confirmation_with_policy(session, parsed, user_id)
    return PlaceOrderResponse(order_id=order_id)


@router.get("", response_model=list[OrderResponse])
async def read_orders(
    session: AsyncSession = Depends(get_session),
    user_id: uuid.UUID = Depends(get_current_user_id),
) -> list[OrderResponse]:
    orders = await list_orders(session, user_id)
    return [_order_response(order) for order in orders]


@router.get("/{order_id}", response_model=OrderResponse)
async def read_order(
    order_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user_id: uuid.UUID = Depends(get_current_user_id),
) -> OrderResponse:
    order = await get_order(session, user_id, order_id)
    return _order_response(order)


@router.post("/{order_id}/advance", response_model=OrderResponse)
async def advance_order(
    order_id: uuid.UUID,
    payload: AdvanceLifecycleRequest,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> OrderResponse:
    if payload.status not in LIFECYCLE_ORDER[1:]:
        raise LifecycleTransitionError("Invalid lifecycle target status")
    order = await advance_order_lifecycle(session, profile.user_id, order_id, payload.status)
    return _order_response(order)


@router.post("/{order_id}/cancel", response_model=OrderResponse)
async def cancel_order(
    order_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> OrderResponse:
    order = await cancel_order_before_preparing(session, profile.user_id, order_id)
    return _order_response(order)
