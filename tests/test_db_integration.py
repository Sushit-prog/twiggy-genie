from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from twiggy_genie.config import get_test_database_url
from twiggy_genie.data.loader import DatasetLoadError
from twiggy_genie.data.validation import DatasetValidationError
from twiggy_genie.db import (
    CartItemORM,
    CartORM,
    DishORM,
    OrderConfirmationORM,
    OrderItemORM,
    OrderORM,
    RestaurantORM,
    UserORM,
    UserProfileORM,
)
from twiggy_genie.db.cli import _alembic_config
from twiggy_genie.db.seed import seed_catalog
from twiggy_genie.db.session import check_connection, make_engine, session_scope

pytestmark = pytest.mark.integration

_TRUNCATE_SQL = text(
    "TRUNCATE TABLE order_confirmations, order_items, orders, cart_items, carts, "
    "evaluation_intents, user_profiles, dishes, restaurants, users RESTART IDENTITY CASCADE"
)


def _drop_test_database(configured_url: str, db_name: str) -> None:
    admin_url = make_url(configured_url).set(database="postgres")

    async def drop() -> None:
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                await connection.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
        finally:
            await engine.dispose()

    asyncio.run(drop())


@pytest.fixture(scope="module")
def configured_test_url() -> str:
    url = get_test_database_url()
    if url is None:
        pytest.skip(
            "TWIGGY_TEST_DATABASE_URL is not configured; requires a live PostgreSQL 16 database."
        )
    return url


@pytest.fixture(scope="module")
def migrated_database(configured_test_url: str) -> str:
    base_url = make_url(configured_test_url)
    db_name = f"twiggy_p1a_test_{uuid.uuid4().hex[:10]}"
    test_url = base_url.set(database=db_name)
    rendered = test_url.render_as_string(hide_password=False)
    admin_url = base_url.set(database="postgres")

    async def create_db() -> None:
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                await connection.execute(text(f'CREATE DATABASE "{db_name}"'))
        finally:
            await engine.dispose()

    try:
        asyncio.run(create_db())
    except Exception as exc:
        pytest.fail(f"TWIGGY_TEST_DATABASE_URL is configured but PostgreSQL is unreachable: {exc}")

    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = rendered
    try:
        config = _alembic_config()
        asyncio.run(command.upgrade(config, "head"))
        asyncio.run(command.check(config))
    except Exception as exc:
        _drop_test_database(configured_test_url, db_name)
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        pytest.fail(f"Alembic migration failed or does not match SQLAlchemy metadata: {exc}")

    yield rendered

    _drop_test_database(configured_test_url, db_name)
    if previous_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = previous_url


@pytest_asyncio.fixture(scope="module")
async def engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    active_engine = make_engine(migrated_database)
    try:
        await check_connection(active_engine)
    except Exception as exc:
        await active_engine.dispose()
        pytest.fail(
            "TWIGGY_TEST_DATABASE_URL is configured but the test database is unreachable: "
            f"{exc}"
        )
    yield active_engine
    await active_engine.dispose()


@pytest_asyncio.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with engine.begin() as connection:
        await connection.execute(_TRUNCATE_SQL)
    async with session_scope(engine=engine) as active_session:
        yield active_session


def test_alembic_migrations_match_metadata(migrated_database: str) -> None:
    command.check(_alembic_config())


async def test_catalog_seed_is_idempotent_and_preserves_ids(
    session: AsyncSession,
    bundle: object,
) -> None:
    first = await seed_catalog(session)
    assert (first.restaurants_inserted, first.restaurants_updated) == (120, 0)
    assert (first.dishes_inserted, first.dishes_updated) == (3000, 0)

    second = await seed_catalog(session)
    assert (second.restaurants_inserted, second.restaurants_updated) == (0, 120)
    assert (second.dishes_inserted, second.dishes_updated) == (0, 3000)

    restaurant_ids = set((await session.scalars(select(RestaurantORM.id))).all())
    dish_ids = set((await session.scalars(select(DishORM.id))).all())
    assert restaurant_ids == {item.id for item in bundle.restaurants}
    assert dish_ids == {item.id for item in bundle.dishes}
    assert await session.scalar(select(func.count()).select_from(RestaurantORM)) == 120
    assert await session.scalar(select(func.count()).select_from(DishORM)) == 3000


async def test_failed_seed_does_not_partially_write(
    session: AsyncSession,
    dataset_copy: object,
    mutate_json: object,
) -> None:
    bad_load = dataset_copy(
        lambda root: mutate_json(root, "dishes.json", lambda rows: rows[0].update({"price": -1}))
    )
    with pytest.raises(DatasetLoadError):
        await seed_catalog(session, root=bad_load)

    bad_validation = dataset_copy(
        lambda root: mutate_json(root, "dishes.json", lambda rows: rows.pop())
    )
    with pytest.raises(DatasetValidationError):
        await seed_catalog(session, root=bad_validation)

    assert await session.scalar(select(func.count()).select_from(RestaurantORM)) == 0
    assert await session.scalar(select(func.count()).select_from(DishORM)) == 0


async def test_cart_and_order_ownership_constraints(session: AsyncSession) -> None:
    await seed_catalog(session)
    user = UserORM()
    session.add(user)
    await session.commit()

    cart = CartORM(user_id=user.id)
    session.add(cart)
    await session.commit()

    with pytest.raises(IntegrityError, match="uq_carts_user_id"):
        session.add(CartORM(user_id=user.id))
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="fk_carts_user_id"):
        session.add(CartORM(user_id=uuid.uuid4()))
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError):
        session.add(CartORM(user_id=None))
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError):
        session.add(
            OrderORM(
                user_id=None,
                restaurant_id="R001",
                total_amount=Decimal("100.00"),
            )
        )
        await session.commit()
    await session.rollback()

    item = CartItemORM(cart_id=cart.id, dish_id="D0001", quantity=1, unit_price=Decimal("100.00"))
    session.add(item)
    await session.commit()

    with pytest.raises(IntegrityError, match="uq_cart_items_cart_id_dish_id"):
        session.add(
            CartItemORM(cart_id=cart.id, dish_id="D0001", quantity=2, unit_price=Decimal("100.00"))
        )
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="fk_cart_items_dish_id"):
        session.add(
            CartItemORM(cart_id=cart.id, dish_id="D9999", quantity=1, unit_price=Decimal("100.00"))
        )
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="ck_cart_items_quantity_positive"):
        session.add(
            CartItemORM(cart_id=cart.id, dish_id="D0002", quantity=0, unit_price=Decimal("100.00"))
        )
        await session.commit()
    await session.rollback()


async def test_order_item_snapshots_are_independent_of_dish_changes(session: AsyncSession) -> None:
    await seed_catalog(session)
    user = UserORM()
    session.add(user)
    await session.flush()

    order = OrderORM(user_id=user.id, restaurant_id="R001", total_amount=Decimal("200.00"))
    session.add(order)
    await session.flush()

    item = OrderItemORM(
        order_id=order.id,
        dish_id="D0001",
        dish_id_snapshot="D0001",
        name_snapshot="Original Dish Name",
        quantity=2,
        unit_price=Decimal("100.00"),
        line_total=Decimal("200.00"),
    )
    session.add(item)
    await session.commit()

    dish = await session.get(DishORM, "D0001")
    assert dish is not None
    original_name = dish.name
    dish.name = "Changed Dish Name"
    dish.price = 999
    await session.commit()

    refreshed = await session.get(OrderItemORM, item.id)
    assert refreshed is not None
    assert (refreshed.dish_id_snapshot, refreshed.name_snapshot) == ("D0001", "Original Dish Name")
    assert (refreshed.quantity, refreshed.unit_price, refreshed.line_total) == (
        2,
        Decimal("100.00"),
        Decimal("200.00"),
    )

    await session.delete(dish)
    await session.commit()
    await session.refresh(refreshed)
    assert refreshed.dish_id is None
    assert refreshed.name_snapshot == "Original Dish Name"
    assert original_name != "Changed Dish Name"


async def test_confirmation_expiration_ownership_and_single_use_fields(
    session: AsyncSession,
) -> None:
    await seed_catalog(session)
    user_one = UserORM()
    user_two = UserORM()
    session.add_all([user_one, user_two])
    await session.flush()

    order_one = OrderORM(user_id=user_one.id, restaurant_id="R001", total_amount=Decimal("100.00"))
    order_two = OrderORM(user_id=user_two.id, restaurant_id="R002", total_amount=Decimal("200.00"))
    session.add_all([order_one, order_two])
    await session.commit()

    now = datetime.now(UTC)
    token_one = hashlib.sha256(b"confirmation-token-one").hexdigest()
    confirmation = OrderConfirmationORM(
        order_id=order_one.id,
        user_id=user_one.id,
        token_hash=token_one,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    session.add(confirmation)
    await session.commit()

    with pytest.raises(IntegrityError, match="uq_order_confirmations_order_id"):
        session.add(
            OrderConfirmationORM(
                order_id=order_one.id,
                user_id=user_one.id,
                token_hash=hashlib.sha256(b"other-token").hexdigest(),
                created_at=now,
                expires_at=now + timedelta(minutes=10),
            )
        )
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="uq_order_confirmations_token_hash"):
        session.add(
            OrderConfirmationORM(
                order_id=order_two.id,
                user_id=user_two.id,
                token_hash=token_one,
                created_at=now,
                expires_at=now + timedelta(minutes=10),
            )
        )
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="fk_order_confirmations_order_user"):
        session.add(
            OrderConfirmationORM(
                order_id=order_one.id,
                user_id=user_two.id,
                token_hash=hashlib.sha256(b"mismatched-owner").hexdigest(),
                created_at=now,
                expires_at=now + timedelta(minutes=10),
            )
        )
        await session.commit()
    await session.rollback()

    with pytest.raises(IntegrityError, match="ck_order_confirmations_expires_after_created"):
        session.add(
            OrderConfirmationORM(
                order_id=order_two.id,
                user_id=user_two.id,
                token_hash=hashlib.sha256(b"expired-token").hexdigest(),
                created_at=now,
                expires_at=now - timedelta(minutes=1),
            )
        )
        await session.commit()
    await session.rollback()

    confirmation.used_at = datetime.now(UTC)
    await session.commit()
    assert (await session.get(OrderConfirmationORM, confirmation.id)).used_at is not None


async def test_user_profile_optional_user_link(session: AsyncSession) -> None:
    evaluation_profile = UserProfileORM(
        diet="veg", allergens=[], city="Bengaluru", budget=300, user_id=None
    )
    session.add(evaluation_profile)
    await session.flush()

    user = UserORM()
    session.add(user)
    await session.flush()

    profile = UserProfileORM(
        diet="jain", allergens=["peanut"], city="Pune", budget=None, user_id=user.id
    )
    session.add(profile)
    await session.commit()

    with pytest.raises(IntegrityError, match="uq_user_profiles_user_id"):
        session.add(UserProfileORM(diet="veg", allergens=[], city="Delhi", user_id=user.id))
        await session.commit()
    await session.rollback()
