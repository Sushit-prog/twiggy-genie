from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from twiggy_genie.data.loader import DatasetBundle, load_dataset
from twiggy_genie.data.validation import run_validation
from twiggy_genie.db.schema import DishORM, RestaurantORM
from twiggy_genie.models.catalog import Dish, Restaurant

SEED_BATCH_SIZE = 500

_RESTAURANT_UPDATE_COLUMNS = (
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)
_DISH_UPDATE_COLUMNS = (
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "price",
    "prep_minutes",
    "rating",
)


@dataclass(frozen=True)
class SeedResult:
    restaurants_inserted: int
    restaurants_updated: int
    dishes_inserted: int
    dishes_updated: int

    @property
    def restaurants_total(self) -> int:
        return self.restaurants_inserted + self.restaurants_updated

    @property
    def dishes_total(self) -> int:
        return self.dishes_inserted + self.dishes_updated


def _batched(rows: Sequence[dict[str, object]], size: int) -> Sequence[Sequence[dict[str, object]]]:
    return [rows[start : start + size] for start in range(0, len(rows), size)]


def _restaurant_values(restaurant: Restaurant) -> dict[str, object]:
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": str(restaurant.city),
        "cuisine": restaurant.cuisine,
        "description": restaurant.description,
        "lat": Decimal(str(restaurant.lat)),
        "lng": Decimal(str(restaurant.lng)),
        "rating": Decimal(str(restaurant.rating)),
        "open_hours": restaurant.open_hours,
        "is_open": restaurant.is_open,
        "price_band": restaurant.price_band,
    }


def _dish_values(dish: Dish) -> dict[str, object]:
    return {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "veg_type": str(dish.veg_type),
        "jain_friendly": dish.jain_friendly,
        "spice_level": dish.spice_level,
        "allergens": [str(allergen) for allergen in dish.allergens],
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "rating": Decimal(str(dish.rating)),
    }


async def _upsert_by_id(
    session: AsyncSession,
    model: type[RestaurantORM] | type[DishORM],
    rows: Sequence[dict[str, object]],
    existing_ids: set[str],
    update_columns: Sequence[str],
) -> tuple[int, int]:
    new_rows = [row for row in rows if str(row["id"]) not in existing_ids]
    existing_rows = [row for row in rows if str(row["id"]) in existing_ids]
    inserted = 0
    updated = 0

    for batch in _batched(new_rows, SEED_BATCH_SIZE):
        stmt = insert(model).values(batch).on_conflict_do_nothing(index_elements=["id"])
        result = await session.execute(stmt)
        inserted += result.rowcount if result.rowcount and result.rowcount >= 0 else len(batch)

    for batch in _batched(existing_rows, SEED_BATCH_SIZE):
        base = insert(model).values(batch)
        stmt = base.on_conflict_do_update(
            index_elements=["id"],
            set_={column: base.excluded[column] for column in update_columns},
        )
        result = await session.execute(stmt)
        updated += result.rowcount if result.rowcount and result.rowcount >= 0 else len(batch)

    return inserted, updated


async def seed_catalog(
    session: AsyncSession,
    root: Path | str | None = None,
    bundle: DatasetBundle | None = None,
    *,
    commit: bool = True,
) -> SeedResult:
    """Upsert restaurants and dishes transactionally from the validated dataset.

    With ``commit=True``, this function commits only when it owns the transaction
    (the session has no active transaction on entry). If the caller already has an
    active transaction, the caller remains responsible for commit/rollback.
    With ``commit=False``, transaction management always belongs to the caller.
    Validation runs before any writes; errors inside an owned transaction roll back.
    """
    if bundle is None:
        bundle = load_dataset(root)
    run_validation(bundle)

    owns_transaction = not session.in_transaction()
    context = session.begin() if owns_transaction and commit else nullcontext()
    async with context:
        existing_restaurant_ids = set((await session.scalars(select(RestaurantORM.id))).all())
        existing_dish_ids = set((await session.scalars(select(DishORM.id))).all())

        restaurant_rows = [_restaurant_values(item) for item in bundle.restaurants]
        dish_rows = [_dish_values(item) for item in bundle.dishes]

        restaurants_inserted, restaurants_updated = await _upsert_by_id(
            session,
            RestaurantORM,
            restaurant_rows,
            existing_restaurant_ids,
            _RESTAURANT_UPDATE_COLUMNS,
        )
        dishes_inserted, dishes_updated = await _upsert_by_id(
            session,
            DishORM,
            dish_rows,
            existing_dish_ids,
            _DISH_UPDATE_COLUMNS,
        )

    return SeedResult(
        restaurants_inserted=restaurants_inserted,
        restaurants_updated=restaurants_updated,
        dishes_inserted=dishes_inserted,
        dishes_updated=dishes_updated,
    )
