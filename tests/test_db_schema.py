from __future__ import annotations

import pytest
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Numeric, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import RelationshipProperty

from twiggy_genie.config import get_database_url, get_test_database_url
from twiggy_genie.db import (
    Base,
    CartItemORM,
    CartORM,
    DishORM,
    EvaluationIntentORM,
    OrderConfirmationORM,
    OrderItemORM,
    OrderORM,
    RestaurantORM,
    UserORM,
    UserProfileORM,
)

EXPECTED_TABLES = {
    "restaurants",
    "dishes",
    "user_profiles",
    "evaluation_intents",
    "users",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "order_confirmations",
}


def test_metadata_contains_all_expected_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_catalog_ids_and_relationships_are_preserved() -> None:
    assert RestaurantORM.__table__.c.id.primary_key
    assert DishORM.__table__.c.id.primary_key
    assert "ix_restaurants_city_is_open" in {i.name for i in RestaurantORM.__table__.indexes}
    assert "ix_dishes_restaurant_id" in {i.name for i in DishORM.__table__.indexes}
    assert EvaluationIntentORM.__table__.c.profile_id.nullable is False

    restaurant_dishes = RestaurantORM.dishes.property
    assert isinstance(restaurant_dishes, RelationshipProperty)
    assert restaurant_dishes.mapper.class_ is DishORM
    assert DishORM.restaurant.property.mapper.class_ is RestaurantORM


@pytest.mark.parametrize(
    ("model", "column", "precision", "scale"),
    [
        (CartItemORM, "unit_price", 10, 2),
        (OrderORM, "total_amount", 10, 2),
        (OrderItemORM, "unit_price", 10, 2),
        (OrderItemORM, "line_total", 12, 2),
    ],
)
def test_money_columns_use_decimal_numeric(
    model: object, column: str, precision: int, scale: int
) -> None:
    col = model.__table__.c[column]
    assert isinstance(col.type, Numeric)
    assert (col.type.precision, col.type.scale) == (precision, scale)
    assert col.nullable is False


@pytest.mark.parametrize(
    "model",
    [UserORM, CartORM, CartItemORM, OrderORM, OrderItemORM, OrderConfirmationORM],
)
def test_identity_columns_use_postgresql_uuid(model: object) -> None:
    col = model.__table__.c.id
    assert col.primary_key
    assert isinstance(col.type, UUID)


def test_user_and_profile_relationship_is_optional_one_to_one() -> None:
    profile_table = UserProfileORM.__table__
    assert profile_table.c.user_id.nullable is True
    assert "uq_user_profiles_user_id" in {
        c.name for c in profile_table.constraints if isinstance(c, UniqueConstraint)
    }
    fks = [fk for fk in profile_table.foreign_keys if fk.parent.name == "user_id"]
    assert len(fks) == 1
    assert fks[0].target_fullname == "users.id"
    assert UserORM.profile.property.uselist is False


def test_carts_and_cart_items_enforce_user_and_dish_constraints() -> None:
    cart_table = CartORM.__table__
    assert cart_table.c.user_id.nullable is False
    assert "uq_carts_user_id" in {
        c.name for c in cart_table.constraints if isinstance(c, UniqueConstraint)
    }
    assert any(fk.target_fullname == "users.id" for fk in cart_table.foreign_keys)

    item_table = CartItemORM.__table__
    assert "uq_cart_items_cart_id_dish_id" in {
        c.name for c in item_table.constraints if isinstance(c, UniqueConstraint)
    }
    dish_fks = [fk for fk in item_table.foreign_keys if fk.parent.name == "dish_id"]
    assert len(dish_fks) == 1
    assert dish_fks[0].target_fullname == "dishes.id"
    assert dish_fks[0].ondelete == "RESTRICT"
    assert "ck_cart_items_quantity_positive" in {
        c.name for c in item_table.constraints if isinstance(c, CheckConstraint)
    }


def test_order_items_are_independent_snapshots() -> None:
    table = OrderItemORM.__table__
    for column_name in (
        "dish_id_snapshot",
        "name_snapshot",
        "quantity",
        "unit_price",
        "line_total",
    ):
        assert table.c[column_name].nullable is False
    assert table.c.dish_id.nullable is True
    dish_fks = [fk for fk in table.foreign_keys if fk.parent.name == "dish_id"]
    assert len(dish_fks) == 1
    assert dish_fks[0].ondelete == "SET NULL"
    assert not any(
        fk.parent.name in {"dish_id_snapshot", "name_snapshot", "unit_price"}
        for fk in table.foreign_keys
    )


def test_orders_and_confirmations_enforce_ownership_and_single_use_fields() -> None:
    order_table = OrderORM.__table__
    assert order_table.c.user_id.nullable is False
    assert "uq_orders_id_user_id" in {
        c.name for c in order_table.constraints if isinstance(c, UniqueConstraint)
    }

    confirmation_table = OrderConfirmationORM.__table__
    unique_names = {
        c.name for c in confirmation_table.constraints if isinstance(c, UniqueConstraint)
    }
    assert "uq_order_confirmations_order_id" in unique_names
    assert "uq_order_confirmations_token_hash" in unique_names
    assert "token" not in confirmation_table.c
    assert "raw_token" not in confirmation_table.c
    assert confirmation_table.c.token_hash.nullable is False
    assert confirmation_table.c.expires_at.nullable is False
    assert "used_at" in confirmation_table.c

    composite_fks = [
        c for c in confirmation_table.constraints if isinstance(c, ForeignKeyConstraint)
    ]
    assert any(
        {col.name for col in c.columns} == {"order_id", "user_id"}
        and {col.target_fullname for col in c.elements} == {"orders.id", "orders.user_id"}
        for c in composite_fks
    )
    assert "ck_order_confirmations_expires_after_created" in {
        c.name for c in confirmation_table.constraints if isinstance(c, CheckConstraint)
    }


def test_database_url_requires_postgresql(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TWIGGY_TEST_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        get_database_url()
    assert get_test_database_url() is None

    for bad_url in ("sqlite+aiosqlite:///twiggy.db", "mysql+aiomysql://u:p@h/db"):
        with pytest.raises(ValueError, match="PostgreSQL"):
            get_database_url(bad_url)

    normalized = get_database_url("postgresql://user:pass@localhost:5432/twiggy")
    assert normalized == "postgresql+asyncpg://user:pass@localhost:5432/twiggy"
    assert get_database_url("postgresql+asyncpg://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
