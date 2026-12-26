from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.commerce.errors import EtaCoordinatesRequiredError
from twiggy_genie.commerce.eta import best_achievable_eta_minutes, order_eta_minutes
from twiggy_genie.commerce.policy import (
    DishPolicyRecord,
    effective_filters,
    policy_clause,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.models.catalog import City, ProfileDiet


def _diet_clause(diet: ProfileDiet | None, *, alias: str = "d") -> str:
    if diet is None or diet is ProfileDiet.nonveg:
        return "TRUE"
    if diet is ProfileDiet.veg:
        return f"{alias}.veg_type = 'veg'"
    if diet is ProfileDiet.jain:
        return f"{alias}.veg_type = 'veg' AND {alias}.jain_friendly"
    return f"{alias}.veg_type IN ('veg', 'egg')"


def _allergen_clause(allergens: Sequence[str], *, alias: str = "d") -> tuple[str, dict[str, Any]]:
    if not allergens:
        return "TRUE", {}
    return (
        "NOT EXISTS ("
        f"SELECT 1 FROM jsonb_array_elements_text({alias}.allergens) AS pa(a) "
        "JOIN jsonb_array_elements_text(CAST(:active_allergens AS jsonb)) AS da(a) "
        "ON da.a = pa.a"
        ")",
        {"active_allergens": json.dumps(list(allergens))},
    )


def _validate_coords(delivery_lat: float | None, delivery_lng: float | None) -> None:
    if (delivery_lat is None) != (delivery_lng is None):
        raise EtaCoordinatesRequiredError("both delivery_lat and delivery_lng are required")
    if (
        delivery_lat is not None
        and delivery_lng is not None
        and (not (-90.0 <= delivery_lat <= 90.0) or not (-180.0 <= delivery_lng <= 180.0))
    ):
        raise EtaCoordinatesRequiredError("delivery coordinates out of range")


async def list_cities(session: AsyncSession) -> list[str]:
    result = await session.execute(
        text("SELECT DISTINCT city FROM public.restaurants ORDER BY city")
    )
    return [str(row[0]) for row in result]


async def list_cuisines(session: AsyncSession, *, city: City | str | None = None) -> list[str]:
    sql = "SELECT DISTINCT cuisine FROM public.restaurants"
    params: dict[str, Any] = {}
    if city is not None:
        sql += " WHERE city = :city"
        params["city"] = City(city).value
    sql += " ORDER BY cuisine"
    result = await session.execute(text(sql), params)
    return [str(row[0]) for row in result]


async def list_restaurants(
    session: AsyncSession,
    profile: EvalProfile,
    *,
    city: City | str | None = None,
    cuisine: str | None = None,
    diet: ProfileDiet | str | None = None,
    exclude_allergens: Sequence[str] | None = None,
    include_closed: bool = True,
    min_rating: Decimal | float | None = None,
    max_price_band: int | None = None,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
    max_eta_minutes: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    if max_eta_minutes is not None and (delivery_lat is None or delivery_lng is None):
        raise EtaCoordinatesRequiredError(
            "delivery_lat and delivery_lng are required for ETA filters"
        )
    _validate_coords(delivery_lat, delivery_lng)
    requested_diet, allergens = effective_filters(profile, diet, exclude_allergens)
    policy_sql, policy_params = policy_clause(profile, alias="d")
    allergen_sql, allergen_params = _allergen_clause(allergens, alias="d")

    params: dict[str, Any] = {
        "profile_city": profile.city.value,
        **policy_params,
        **allergen_params,
        "limit": limit,
        "offset": offset,
    }
    exists_sql = (
        "EXISTS (SELECT 1 FROM public.dishes d "
        f"WHERE d.restaurant_id = r.id AND ({policy_sql}) "
        f"AND ({allergen_sql}) AND {_diet_clause(requested_diet)})"
    )
    where = ["r.city = :profile_city", exists_sql]
    if city is not None:
        where.append("r.city = :city")
        params["city"] = City(city).value
    if cuisine is not None:
        where.append("r.cuisine = :cuisine")
        params["cuisine"] = cuisine
    if not include_closed:
        where.append("r.is_open")
    if min_rating is not None:
        where.append("r.rating >= :min_rating")
        params["min_rating"] = Decimal(str(min_rating))
    if max_price_band is not None:
        where.append("r.price_band <= :max_price_band")
        params["max_price_band"] = max_price_band

    sql = (
        "SELECT r.id, r.name, r.city, r.cuisine, r.description, r.lat, r.lng, "
        "r.rating, r.open_hours, r.is_open, r.price_band "
        "FROM public.restaurants r WHERE "
        + " AND ".join(where)
        + " ORDER BY r.id LIMIT :limit OFFSET :offset"
    )
    rows = (await session.execute(text(sql), params)).mappings().all()

    eligible = await _eligible_dishes_by_restaurant(session, profile, allergens, requested_diet)
    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        preps = [d.prep_minutes for d in eligible.get(str(row["id"]), [])]
        eta: int | None = None
        if delivery_lat is not None and delivery_lng is not None and preps:
            eta = best_achievable_eta_minutes(
                float(row["lat"]), float(row["lng"]), delivery_lat, delivery_lng, preps
            )
        item["eta_minutes"] = eta
        if max_eta_minutes is not None and (
            eta is None or eta > max_eta_minutes or not item["is_open"]
        ):
            continue
        results.append(item)
    return results


async def _eligible_dishes_by_restaurant(
    session: AsyncSession,
    profile: EvalProfile,
    allergens: Sequence[str],
    requested_diet: ProfileDiet | None,
) -> dict[str, list[DishPolicyRecord]]:
    policy_sql, policy_params = policy_clause(profile, alias="d")
    allergen_sql, allergen_params = _allergen_clause(allergens, alias="d")
    sql = (
        "SELECT d.id, d.restaurant_id, d.veg_type, d.jain_friendly, d.allergens, d.prep_minutes "
        "FROM public.dishes d WHERE "
        f"({policy_sql}) AND ({allergen_sql}) AND {_diet_clause(requested_diet)}"
    )
    result = await session.execute(text(sql), {**policy_params, **allergen_params})
    grouped: dict[str, list[DishPolicyRecord]] = {}
    for row in result.mappings():
        record = DishPolicyRecord(
            veg_type=str(row["veg_type"]),
            jain_friendly=bool(row["jain_friendly"]),
            allergens=tuple(str(a) for a in (row["allergens"] or [])),
            prep_minutes=int(row["prep_minutes"]),
        )
        grouped.setdefault(str(row["restaurant_id"]), []).append(record)
    return grouped


async def get_restaurant(
    session: AsyncSession,
    profile: EvalProfile,
    restaurant_id: str,
    *,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
) -> dict[str, Any] | None:
    _validate_coords(delivery_lat, delivery_lng)
    row = (
        (
            await session.execute(
                text("SELECT * FROM public.restaurants WHERE id = :restaurant_id"),
                {"restaurant_id": restaurant_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None or str(row["city"]) != profile.city.value:
        return None
    item = dict(row)
    if delivery_lat is not None and delivery_lng is not None and item["is_open"]:
        menu = await get_menu(session, profile, restaurant_id)
        preps = [int(dish["prep_minutes"]) for dish in menu["dishes"]]
        item["eta_minutes"] = best_achievable_eta_minutes(
            float(item["lat"]), float(item["lng"]), delivery_lat, delivery_lng, preps
        )
    else:
        item["eta_minutes"] = None
    return item


async def get_menu(
    session: AsyncSession,
    profile: EvalProfile,
    restaurant_id: str,
    *,
    diet: ProfileDiet | str | None = None,
    exclude_allergens: Sequence[str] | None = None,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
) -> dict[str, Any] | None:
    _validate_coords(delivery_lat, delivery_lng)
    restaurant = (
        (
            await session.execute(
                text(
                    "SELECT * FROM public.restaurants "
                    "WHERE id = :restaurant_id AND city = :profile_city"
                ),
                {"restaurant_id": restaurant_id, "profile_city": profile.city.value},
            )
        )
        .mappings()
        .first()
    )
    if restaurant is None:
        return None
    requested_diet, allergens = effective_filters(profile, diet, exclude_allergens)
    policy_sql, policy_params = policy_clause(profile, alias="d")
    allergen_sql, allergen_params = _allergen_clause(allergens, alias="d")
    sql = (
        "SELECT d.* FROM public.dishes d WHERE d.restaurant_id = :restaurant_id "
        f"AND ({policy_sql}) AND ({allergen_sql}) AND {_diet_clause(requested_diet)} "
        "ORDER BY d.id"
    )
    rows = (
        (
            await session.execute(
                text(sql),
                {"restaurant_id": restaurant_id, **policy_params, **allergen_params},
            )
        )
        .mappings()
        .all()
    )
    dishes = [_serialize_dish(row) for row in rows]
    eta: int | None = None
    if delivery_lat is not None and delivery_lng is not None and restaurant["is_open"]:
        eta = best_achievable_eta_minutes(
            float(restaurant["lat"]),
            float(restaurant["lng"]),
            delivery_lat,
            delivery_lng,
            [int(dish["prep_minutes"]) for dish in dishes],
        )
    return {
        "restaurant": {**dict(restaurant), "eta_minutes": eta},
        "dishes": dishes,
    }


async def get_dish(
    session: AsyncSession,
    profile: EvalProfile,
    dish_id: str,
    *,
    diet: ProfileDiet | str | None = None,
    exclude_allergens: Sequence[str] | None = None,
    delivery_lat: float | None = None,
    delivery_lng: float | None = None,
) -> dict[str, Any] | None:
    _validate_coords(delivery_lat, delivery_lng)
    requested_diet, allergens = effective_filters(profile, diet, exclude_allergens)
    policy_sql, policy_params = policy_clause(profile, alias="d")
    allergen_sql, allergen_params = _allergen_clause(allergens, alias="d")
    row = (
        (
            await session.execute(
                text(
                    "SELECT d.*, r.lat AS restaurant_lat, r.lng AS restaurant_lng, r.is_open "
                    "FROM public.dishes d JOIN public.restaurants r ON r.id = d.restaurant_id "
                    f"WHERE d.id = :dish_id AND r.city = :profile_city AND ({policy_sql}) "
                    f"AND ({allergen_sql}) AND {_diet_clause(requested_diet)}"
                ),
                {
                    "dish_id": dish_id,
                    "profile_city": profile.city.value,
                    **policy_params,
                    **allergen_params,
                },
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    item = _serialize_dish(row)
    if delivery_lat is not None and delivery_lng is not None and row["is_open"]:
        item["eta_minutes"] = order_eta_minutes(
            float(row["restaurant_lat"]),
            float(row["restaurant_lng"]),
            delivery_lat,
            delivery_lng,
            int(row["prep_minutes"]),
        )
    else:
        item["eta_minutes"] = None
    return item


def _serialize_dish(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "restaurant_id": str(row["restaurant_id"]),
        "name": str(row["name"]),
        "veg_type": str(row["veg_type"]),
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": int(row["spice_level"]),
        "allergens": [str(a) for a in (row["allergens"] or [])],
        "price": int(row["price"]),
        "prep_minutes": int(row["prep_minutes"]),
        "rating": str(row["rating"]),
    }


@dataclass
class DishRow:
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: tuple[str, ...]
    price: int
    prep_minutes: int
    restaurant_lat: Decimal
    restaurant_lng: Decimal
    is_open: bool

    @property
    def policy_record(self) -> DishPolicyRecord:
        return DishPolicyRecord(
            veg_type=self.veg_type,
            jain_friendly=self.jain_friendly,
            allergens=self.allergens,
        )


async def load_dish_row(session: AsyncSession, dish_id: str) -> DishRow | None:
    row = (
        (
            await session.execute(
                text(
                    "SELECT d.id, d.restaurant_id, d.name, d.veg_type, d.jain_friendly, "
                    "d.allergens, d.price, d.prep_minutes, r.lat AS restaurant_lat, "
                    "r.lng AS restaurant_lng, r.is_open "
                    "FROM public.dishes d JOIN public.restaurants r ON r.id = d.restaurant_id "
                    "WHERE d.id = :dish_id"
                ),
                {"dish_id": dish_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return DishRow(
        id=str(row["id"]),
        restaurant_id=str(row["restaurant_id"]),
        name=str(row["name"]),
        veg_type=str(row["veg_type"]),
        jain_friendly=bool(row["jain_friendly"]),
        allergens=tuple(str(a) for a in (row["allergens"] or [])),
        price=int(row["price"]),
        prep_minutes=int(row["prep_minutes"]),
        restaurant_lat=Decimal(str(row["restaurant_lat"])),
        restaurant_lng=Decimal(str(row["restaurant_lng"])),
        is_open=bool(row["is_open"]),
    )


async def load_dish_rows(session: AsyncSession, dish_ids: Iterable[str]) -> dict[str, DishRow]:
    ids = list(dict.fromkeys(dish_ids))
    if not ids:
        return {}
    rows = (
        (
            await session.execute(
                text(
                    "SELECT d.id, d.restaurant_id, d.name, d.veg_type, d.jain_friendly, "
                    "d.allergens, d.price, d.prep_minutes, r.lat AS restaurant_lat, "
                    "r.lng AS restaurant_lng, r.is_open "
                    "FROM public.dishes d JOIN public.restaurants r ON r.id = d.restaurant_id "
                    "WHERE d.id IN ("
                    "SELECT jsonb_array_elements_text(CAST(:dish_ids AS jsonb)))"
                ),
                {"dish_ids": json.dumps(ids)},
            )
        )
        .mappings()
        .all()
    )
    result: dict[str, DishRow] = {}
    for row in rows:
        result[str(row["id"])] = DishRow(
            id=str(row["id"]),
            restaurant_id=str(row["restaurant_id"]),
            name=str(row["name"]),
            veg_type=str(row["veg_type"]),
            jain_friendly=bool(row["jain_friendly"]),
            allergens=tuple(str(a) for a in (row["allergens"] or [])),
            price=int(row["price"]),
            prep_minutes=int(row["prep_minutes"]),
            restaurant_lat=Decimal(str(row["restaurant_lat"])),
            restaurant_lng=Decimal(str(row["restaurant_lng"])),
            is_open=bool(row["is_open"]),
        )
    return result
