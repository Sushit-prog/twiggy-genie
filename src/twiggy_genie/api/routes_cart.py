from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from twiggy_genie.api.deps import get_current_profile, get_session, get_session_factory
from twiggy_genie.api.schemas import (
    AddCartItemRequest,
    CartItemResponse,
    CartPreviewResponse,
    CartResponse,
    ConfirmOrderRequest,
    ConfirmOrderResponse,
    PreviewLineResponse,
    UpdateCartItemRequest,
)
from twiggy_genie.commerce import cart_service
from twiggy_genie.commerce.cart_view import get_cart_id_for_user, get_cart_view
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.services.errors import CartOwnershipError

router = APIRouter(prefix="/api", tags=["cart"])


async def _require_cart_id(session: AsyncSession, user_id: uuid.UUID) -> uuid.UUID:
    cart_id = await get_cart_id_for_user(session, user_id)
    if cart_id is None:
        raise CartOwnershipError("P2: cart not found or not owned by user")
    return cart_id


async def _cart_response(
    session: AsyncSession,
    user_id: uuid.UUID,
    cart_id: uuid.UUID | None,
    *,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
) -> CartResponse:
    view = await get_cart_view(
        session, user_id, cart_id, delivery_lat=delivery_lat, delivery_lng=delivery_lng
    )
    return CartResponse(
        cart_id=uuid.UUID(view["cart_id"]) if view["cart_id"] is not None else None,
        user_id=uuid.UUID(view["user_id"]),
        restaurant_id=view["restaurant_id"],
        version=view["version"],
        items=[CartItemResponse(**item) for item in view["items"]],
        total_amount=view["total_amount"],
        eta_minutes=view["eta_minutes"],
    )


def _preview_response(
    preview: Any,
    *,
    eta_minutes: int | None = None,
) -> CartPreviewResponse:
    return CartPreviewResponse(
        cart_id=preview.cart_id,
        user_id=preview.user_id,
        restaurant_id=preview.restaurant_id,
        cart_version=preview.cart_version,
        currency=preview.currency,
        total_amount=preview.total_amount,
        cart_fingerprint=preview.cart_fingerprint,
        items=[PreviewLineResponse(**item.__dict__) for item in preview.items],
        eta_minutes=eta_minutes,
    )


@router.get("/cart", response_model=CartResponse)
async def read_cart(
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await get_cart_id_for_user(session, profile.user_id)
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.post("/cart", response_model=CartResponse)
async def create_cart(
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await cart_service.create_or_get_cart(session, profile.user_id, factory)
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.post("/cart/items", response_model=CartResponse)
async def add_cart_item(
    payload: AddCartItemRequest,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await get_cart_id_for_user(session, profile.user_id)
    if cart_id is None:
        cart_id = await cart_service.create_or_get_cart(session, profile.user_id, factory)
    await cart_service.add_item_checked(
        session, profile, cart_id, payload.dish_id, payload.quantity
    )
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.patch("/cart/items/{item_id}", response_model=CartResponse)
async def update_cart_item(
    item_id: uuid.UUID,
    payload: UpdateCartItemRequest,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await _require_cart_id(session, profile.user_id)
    await cart_service.update_item_checked(session, profile, cart_id, item_id, payload.quantity)
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.delete("/cart/items/{item_id}", response_model=CartResponse)
async def delete_cart_item(
    item_id: uuid.UUID,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await _require_cart_id(session, profile.user_id)
    await cart_service.remove_item(session, profile.user_id, cart_id, item_id)
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.delete("/cart", response_model=CartResponse)
async def delete_cart(
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartResponse:
    cart_id = await _require_cart_id(session, profile.user_id)
    await cart_service.clear_cart(session, profile.user_id, cart_id)
    return await _cart_response(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )


@router.get("/cart/preview", response_model=CartPreviewResponse)
async def cart_preview(
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> CartPreviewResponse:
    cart_id = await _require_cart_id(session, profile.user_id)
    preview = await cart_service.preview_cart(session, profile.user_id, cart_id)
    view = await get_cart_view(
        session,
        profile.user_id,
        cart_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    return _preview_response(preview, eta_minutes=view["eta_minutes"])


@router.post("/orders/confirm", response_model=ConfirmOrderResponse)
async def confirm_order(
    _payload: ConfirmOrderRequest,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> ConfirmOrderResponse:
    cart_id = await _require_cart_id(session, profile.user_id)
    preview = await cart_service.preview_cart(session, profile.user_id, cart_id)
    issued = await cart_service.issue_confirmation_checked(session, profile, cart_id)
    return ConfirmOrderResponse(
        confirmation_id=issued.confirmation_id,
        confirmation_token=issued.raw_token,
        expires_at=issued.expires_at,
        cart_version=preview.cart_version,
        total_amount=preview.total_amount,
        currency=preview.currency,
    )
