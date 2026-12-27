from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from twiggy_genie.models.catalog import Allergen, City, ProfileDiet


class StrictToolModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchRestaurantsInput(StrictToolModel):
    city: City | None = None
    cuisine: str | None = Field(default=None, min_length=1, max_length=64)
    diet: ProfileDiet | None = None
    exclude_allergens: list[Allergen] | None = None
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_price_band: int | None = Field(default=None, ge=1, le=3)
    max_eta_minutes: int | None = Field(default=None, ge=0, le=600)
    include_closed: bool = True
    delivery_lat: float | None = Field(default=None, ge=-90, le=90)
    delivery_lng: float | None = Field(default=None, ge=-180, le=180)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class RestaurantOut(StrictToolModel):
    id: str
    name: str
    city: str
    cuisine: str
    description: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    eta_minutes: int | None = None


class SearchRestaurantsOutput(StrictToolModel):
    restaurants: list[RestaurantOut]
    count: int


class GetMenuInput(StrictToolModel):
    restaurant_id: str = Field(min_length=1, max_length=16)
    diet: ProfileDiet | None = None
    exclude_allergens: list[Allergen] | None = None
    delivery_lat: float | None = Field(default=None, ge=-90, le=90)
    delivery_lng: float | None = Field(default=None, ge=-180, le=180)
    max_eta_minutes: int | None = Field(default=None, ge=0, le=600)


class DishOut(StrictToolModel):
    id: str
    restaurant_id: str
    name: str
    description: str | None = None
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int | None = None


class GetMenuOutput(StrictToolModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]
    count: int


class AddToCartInput(StrictToolModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(gt=0, le=99)


class CartItemOut(StrictToolModel):
    id: str
    dish_id: str
    restaurant_id: str
    name: str
    quantity: int
    unit_price: str
    line_total: str


class CartOut(StrictToolModel):
    cart_id: str | None
    user_id: str
    restaurant_id: str | None
    restaurant: RestaurantOut | None = None
    version: int | None = None
    items: list[CartItemOut]
    total_amount: str
    eta_minutes: int | None = None


class ViewCartInput(StrictToolModel):
    delivery_lat: float | None = Field(default=None, ge=-90, le=90)
    delivery_lng: float | None = Field(default=None, ge=-180, le=180)


class PreviewOrderInput(StrictToolModel):
    delivery_lat: float | None = Field(default=None, ge=-90, le=90)
    delivery_lng: float | None = Field(default=None, ge=-180, le=180)


class PreviewLineOut(StrictToolModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: str
    line_total: str


class PreviewOrderOutput(StrictToolModel):
    confirmation_id: str
    confirmation_token: str
    expires_at: str
    cart_id: str
    user_id: str
    restaurant_id: str
    restaurant: RestaurantOut
    cart_version: int
    currency: str
    subtotal: str
    total_amount: str
    cart_fingerprint: str
    items: list[PreviewLineOut]
    eta_minutes: int | None = None
    requires_explicit_user_approval: bool = True
    message: str


class PlaceOrderInput(StrictToolModel):
    confirmation_id: str = Field(min_length=1, max_length=256)
    confirmation_token: str | None = Field(default=None, max_length=256)


class OrderItemOut(StrictToolModel):
    dish_id_snapshot: str
    name_snapshot: str
    quantity: int
    unit_price: str
    line_total: str


class PlaceOrderOutput(StrictToolModel):
    order_id: str
    status: str
    total_amount: str
    currency: str
    restaurant_id: str
    created_at: str
    confirmed_at: str
    items: list[OrderItemOut]
    message: str


class TrackOrderInput(StrictToolModel):
    order_id: str = Field(min_length=1, max_length=64)


class LifecycleEventOut(StrictToolModel):
    step: int
    status: str
    created_at: str


class OrderOut(StrictToolModel):
    id: str
    user_id: str
    restaurant_id: str
    confirmation_id: str | None = None
    status: str
    total_amount: str
    currency: str
    created_at: str
    confirmed_at: str
    cancelled_at: str | None = None
    items: list[OrderItemOut]
    lifecycle_status: str | None = None
    lifecycle_events: list[LifecycleEventOut]


class CancelOrderInput(StrictToolModel):
    order_id: str = Field(min_length=1, max_length=64)


class CancelOrderOutput(StrictToolModel):
    id: str
    status: str
    cancelled_at: str | None = None
    lifecycle_status: str | None = None
    message: str
