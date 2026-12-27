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
    OrderLifecycleEventORM,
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
    "order_lifecycle_events",
    "user_credentials",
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


def test_carts_and_cart_items_enforce_restaurant_and_approval_constraints() -> None:
    cart_table = CartORM.__table__
    assert cart_table.c.user_id.nullable is False
    assert cart_table.c.restaurant_id.nullable is True
    assert cart_table.c.version.nullable is False
    assert {
        c.name for c in cart_table.constraints if isinstance(c, UniqueConstraint)
    } == {"uq_carts_user_id", "uq_carts_id_user_id", "uq_carts_id_restaurant_id"}
    assert "fk_carts_restaurant_id" in {
        c.name for c in cart_table.constraints if isinstance(c, ForeignKeyConstraint)
    }
    assert "ck_carts_version_positive" in {
        c.name for c in cart_table.constraints if isinstance(c, CheckConstraint)
    }
    assert "ix_carts_restaurant_id" in {i.name for i in cart_table.indexes}

    item_table = CartItemORM.__table__
    assert item_table.c.restaurant_id.nullable is False
    assert item_table.c.name_at_add.nullable is False
    assert "uq_cart_items_cart_id_dish_id" in {
        c.name for c in item_table.constraints if isinstance(c, UniqueConstraint)
    }
    fk_names = {
        c.name: (
            {col.name for col in c.columns},
            {e.target_fullname for e in c.elements},
            c.ondelete,
        )
        for c in item_table.constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fk_names["fk_cart_items_cart_id"] == ({"cart_id"}, {"carts.id"}, "RESTRICT")
    assert fk_names["fk_cart_items_dish_id"] == ({"dish_id"}, {"dishes.id"}, "RESTRICT")
    assert fk_names["fk_cart_items_cart_restaurant"] == (
        {"cart_id", "restaurant_id"},
        {"carts.id", "carts.restaurant_id"},
        "RESTRICT",
    )
    assert fk_names["fk_cart_items_dish_restaurant"] == (
        {"dish_id", "restaurant_id"},
        {"dishes.id", "dishes.restaurant_id"},
        "RESTRICT",
    )
    assert "ck_cart_items_quantity_positive" in {
        c.name for c in item_table.constraints if isinstance(c, CheckConstraint)
    }
    assert "ix_cart_items_restaurant_id" in {i.name for i in item_table.indexes}


def test_order_items_are_immutable_dish_snapshots() -> None:
    table = OrderItemORM.__table__
    assert "dish_id" not in table.c
    for column_name in (
        "dish_id_snapshot",
        "name_snapshot",
        "quantity",
        "unit_price",
        "line_total",
    ):
        assert table.c[column_name].nullable is False
    fks = [c for c in table.constraints if isinstance(c, ForeignKeyConstraint)]
    assert len(fks) == 1
    assert fks[0].name == "fk_order_items_order_id"
    assert {col.name for col in fks[0].columns} == {"order_id"}
    assert {e.target_fullname for e in fks[0].elements} == {"orders.id"}
    assert fks[0].ondelete == "RESTRICT"
    assert "ck_order_items_line_total_matches" in {
        c.name for c in table.constraints if isinstance(c, CheckConstraint)
    }
    assert "ix_order_items_dish_id_snapshot" in {i.name for i in table.indexes}


def test_orders_and_confirmations_enforce_approval_and_redemption_invariants() -> None:
    order_table = OrderORM.__table__
    assert order_table.c.user_id.nullable is False
    assert order_table.c.confirmation_id.nullable is False
    assert order_table.c.confirmed_at.nullable is False
    assert order_table.c.cancelled_at.nullable is True
    assert "uq_orders_id_user_id" in {
        c.name for c in order_table.constraints if isinstance(c, UniqueConstraint)
    }
    order_fks = {
        c.name: ({col.name for col in c.columns}, {e.target_fullname for e in c.elements})
        for c in order_table.constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert order_fks["fk_orders_confirmation_user"] == (
        {"confirmation_id", "user_id"},
        {"order_confirmations.id", "order_confirmations.user_id"},
    )
    assert order_fks["fk_orders_confirmation_restaurant"] == (
        {"confirmation_id", "restaurant_id"},
        {"order_confirmations.id", "order_confirmations.restaurant_id"},
    )
    assert {"ck_orders_status", "ck_orders_cancellation_state"} <= {
        c.name for c in order_table.constraints if isinstance(c, CheckConstraint)
    }
    assert "ix_orders_confirmation_id" in {i.name for i in order_table.indexes}

    confirmation_table = OrderConfirmationORM.__table__
    unique_names = {
        c.name for c in confirmation_table.constraints if isinstance(c, UniqueConstraint)
    }
    assert unique_names == {
        "uq_order_confirmations_token_hash",
        "uq_order_confirmations_cart_version",
        "uq_order_confirmations_id_user_id",
        "uq_order_confirmations_id_restaurant_id",
    }
    assert "token" not in confirmation_table.c
    assert "raw_token" not in confirmation_table.c
    assert "order_id" not in confirmation_table.c
    for column_name in (
        "cart_id",
        "restaurant_id",
        "cart_version",
        "cart_fingerprint",
        "total_amount",
        "currency",
        "key_id",
        "token_hash",
        "expires_at",
    ):
        assert confirmation_table.c[column_name].nullable is False
    assert confirmation_table.c.used_at.nullable is True
    assert confirmation_table.c.revoked_at.nullable is True

    composite_fks = [
        c for c in confirmation_table.constraints if isinstance(c, ForeignKeyConstraint)
    ]
    assert any(
        {col.name for col in c.columns} == {"cart_id", "user_id"}
        and {col.target_fullname for col in c.elements} == {"carts.id", "carts.user_id"}
        for c in composite_fks
    )
    assert not any(
        {col.name for col in c.columns} == {"cart_id", "restaurant_id"}
        and {col.target_fullname for col in c.elements}
        == {"carts.id", "carts.restaurant_id"}
        for c in composite_fks
    )
    assert any(
        c.name == "fk_order_confirmations_restaurant_id"
        and {col.name for col in c.columns} == {"restaurant_id"}
        and {col.target_fullname for col in c.elements} == {"restaurants.id"}
        for c in composite_fks
    )
    checks = {c.name for c in confirmation_table.constraints if isinstance(c, CheckConstraint)}
    assert {
        "ck_order_confirmations_cart_version_positive",
        "ck_order_confirmations_cart_fingerprint_hex",
        "ck_order_confirmations_token_hash_hex",
        "ck_order_confirmations_key_id_format",
        "ck_order_confirmations_currency_format",
        "ck_order_confirmations_total_amount_non_negative",
        "ck_order_confirmations_expires_after_created",
        "ck_order_confirmations_used_after_created",
        "ck_order_confirmations_revoked_after_created",
    } <= checks


def test_order_lifecycle_events_metadata_constraints() -> None:
    table = OrderLifecycleEventORM.__table__
    checks = {c.name for c in table.constraints if isinstance(c, CheckConstraint)}
    uniques = {c.name for c in table.constraints if isinstance(c, UniqueConstraint)}
    foreign_keys = {c.name for c in table.constraints if isinstance(c, ForeignKeyConstraint)}
    assert "ck_order_lifecycle_events_status" in checks
    assert {
        "uq_order_lifecycle_events_order_step",
        "uq_order_lifecycle_events_order_status",
    } <= uniques
    assert "fk_order_lifecycle_events_order_user" in foreign_keys
    assert table.c.step.nullable is False
    assert table.c.status.nullable is False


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
