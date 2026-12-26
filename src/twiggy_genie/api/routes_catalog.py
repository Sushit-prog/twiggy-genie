from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.api.deps import get_current_profile, get_session
from twiggy_genie.api.schemas import (
    DishResponse,
    MenuResponse,
    RestaurantResponse,
)
from twiggy_genie.commerce.catalog_service import (
    get_dish,
    get_menu,
    get_restaurant,
    list_cities,
    list_cuisines,
    list_restaurants,
)
from twiggy_genie.commerce.errors import EtaCoordinatesRequiredError
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.models.catalog import Allergen, City, ProfileDiet

router = APIRouter(tags=["catalog"])


@router.get("/api/cities", response_model=list[str])
async def cities(session: AsyncSession = Depends(get_session)) -> list[str]:
    return await list_cities(session)


@router.get("/api/cuisines", response_model=list[str])
async def cuisines(
    city: City | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[str]:
    return await list_cuisines(session, city=city)


@router.get("/api/restaurants", response_model=list[RestaurantResponse])
async def restaurants(
    city: City | None = None,
    cuisine: str | None = None,
    min_rating: Decimal | None = None,
    max_price_band: int | None = Query(default=None, ge=1, le=3),
    diet: ProfileDiet | None = None,
    exclude_allergens: list[Allergen] | None = Query(default=None),
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    max_eta_minutes: int | None = Query(default=None, ge=0),
    include_closed: bool = False,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> list[RestaurantResponse]:
    rows = await list_restaurants(
        session,
        profile,
        city=city,
        cuisine=cuisine,
        min_rating=min_rating,
        max_price_band=max_price_band,
        diet=diet,
        exclude_allergens=[a.value for a in (exclude_allergens or [])],
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
        max_eta_minutes=max_eta_minutes,
        include_closed=include_closed,
        limit=limit,
        offset=offset,
    )
    return [RestaurantResponse(**row) for row in rows]


@router.get("/api/restaurants/{restaurant_id}", response_model=RestaurantResponse)
async def restaurant(
    restaurant_id: str,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> RestaurantResponse:
    row = await get_restaurant(
        session,
        profile,
        restaurant_id,
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return RestaurantResponse(**row)


@router.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuResponse)
async def menu(
    restaurant_id: str,
    diet: ProfileDiet | None = None,
    exclude_allergens: list[Allergen] | None = Query(default=None),
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    max_eta_minutes: int | None = Query(default=None, ge=0),
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> MenuResponse:
    if max_eta_minutes is not None and (delivery_lat is None or delivery_lng is None):
        raise EtaCoordinatesRequiredError(
            "delivery_lat and delivery_lng are required for ETA filters"
        )
    payload = await get_menu(
        session,
        profile,
        restaurant_id,
        diet=diet,
        exclude_allergens=[a.value for a in (exclude_allergens or [])],
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    if payload is None:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    restaurant_data = payload["restaurant"]
    if max_eta_minutes is not None and (
        restaurant_data["eta_minutes"] is None
        or restaurant_data["eta_minutes"] > max_eta_minutes
        or not restaurant_data["is_open"]
    ):
        raise HTTPException(status_code=404, detail="Restaurant not found")
    return MenuResponse(
        restaurant=RestaurantResponse(**restaurant_data),
        dishes=[DishResponse(**item) for item in payload["dishes"]],
    )


@router.get("/api/dishes/{dish_id}", response_model=DishResponse)
async def dish(
    dish_id: str,
    diet: ProfileDiet | None = None,
    exclude_allergens: list[Allergen] | None = Query(default=None),
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    session: AsyncSession = Depends(get_session),
    profile: EvalProfile = Depends(get_current_profile),
) -> DishResponse:
    row = await get_dish(
        session,
        profile,
        dish_id,
        diet=diet,
        exclude_allergens=[a.value for a in (exclude_allergens or [])],
        delivery_lat=delivery_lat,
        delivery_lng=delivery_lng,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Dish not found")
    return DishResponse(**row)
