from __future__ import annotations

import re
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from twiggy_genie.models.catalog import Allergen, City, ProfileDiet


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvalTokenRequest(StrictModel):
    diet: ProfileDiet
    allergens: list[Allergen] = Field(default_factory=list)
    city: City
    budget: int | None = Field(default=None, gt=0)

    @field_validator("allergens")
    @classmethod
    def unique_allergens(cls, value: list[Allergen]) -> list[Allergen]:
        if len(set(value)) != len(value):
            raise ValueError("allergens must be unique")
        return value


class EvalProfileResponse(BaseModel):
    diet: ProfileDiet
    allergens: list[Allergen]
    city: City
    address: str | None = None
    budget: int | None


class EvalTokenResponse(BaseModel):
    token: str
    token_type: str = "bearer"
    user_id: uuid.UUID
    profile: EvalProfileResponse


_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) < 3 or len(email) > 320 or not _EMAIL_PATTERN.fullmatch(email):
        raise ValueError("invalid email address")
    return email


class SignupRequest(StrictModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    diet: ProfileDiet
    allergens: list[Allergen] = Field(default_factory=list)
    city: City
    address: str = Field(min_length=3, max_length=500)
    budget: int | None = Field(default=None, gt=0)

    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("address")
    @classmethod
    def normalized_address(cls, value: str) -> str:
        address = value.strip()
        if len(address) < 3:
            raise ValueError("invalid delivery address")
        return address

    @field_validator("allergens")
    @classmethod
    def unique_allergens(cls, value: list[Allergen]) -> list[Allergen]:
        if len(set(value)) != len(value):
            raise ValueError("allergens must be unique")
        return value


class LoginRequest(StrictModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str) -> str:
        return _normalize_email(value)


class AuthTokenResponse(BaseModel):
    token: str
    token_type: str = "bearer"
    user_id: uuid.UUID
    email: str
    profile: EvalProfileResponse


class RestaurantResponse(BaseModel):
    id: str
    name: str
    city: City
    cuisine: str
    description: str
    lat: Decimal
    lng: Decimal
    rating: Decimal
    open_hours: str
    is_open: bool
    price_band: int
    eta_minutes: int | None = None


class DishResponse(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: Decimal
    eta_minutes: int | None = None


class MenuResponse(BaseModel):
    restaurant: RestaurantResponse
    dishes: list[DishResponse]


class CartItemResponse(BaseModel):
    id: uuid.UUID
    dish_id: str
    restaurant_id: str
    name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class CartResponse(BaseModel):
    cart_id: uuid.UUID | None
    user_id: uuid.UUID
    restaurant_id: str | None
    version: int | None = None
    items: list[CartItemResponse] = Field(default_factory=list)
    total_amount: Decimal
    eta_minutes: int | None = None


class AddCartItemRequest(StrictModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(gt=0)


class UpdateCartItemRequest(StrictModel):
    quantity: int = Field(gt=0)


class PreviewLineResponse(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class CartPreviewResponse(BaseModel):
    cart_id: uuid.UUID
    user_id: uuid.UUID
    restaurant_id: str
    cart_version: int
    currency: str
    total_amount: Decimal
    cart_fingerprint: str
    items: list[PreviewLineResponse]
    eta_minutes: int | None = None


class ConfirmOrderRequest(StrictModel):
    pass


class ConfirmOrderResponse(BaseModel):
    confirmation_id: str
    confirmation_token: str
    expires_at: datetime
    cart_version: int
    total_amount: Decimal
    currency: str


class PlaceOrderRequest(StrictModel):
    confirmation_id: str = Field(min_length=1, max_length=256)
    confirmation_token: str | None = Field(default=None, max_length=256)


class PlaceOrderResponse(BaseModel):
    order_id: uuid.UUID
    status: str = "PLACED"


class LifecycleEventResponse(BaseModel):
    step: int
    status: str
    created_at: datetime


class OrderItemResponse(BaseModel):
    dish_id_snapshot: str
    name_snapshot: str
    quantity: int
    unit_price: Decimal
    line_total: Decimal


class OrderResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    restaurant_id: str
    confirmation_id: uuid.UUID | None = None
    status: str
    total_amount: Decimal
    currency: str
    created_at: datetime
    confirmed_at: datetime
    cancelled_at: datetime | None = None
    items: list[OrderItemResponse] = Field(default_factory=list)
    lifecycle_status: str | None = None
    lifecycle_events: list[LifecycleEventResponse] = Field(default_factory=list)


class AdvanceLifecycleRequest(StrictModel):
    status: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    code: str
    message: str
    details: dict[str, Any] | None = None
