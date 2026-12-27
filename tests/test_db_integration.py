from __future__ import annotations

import asyncio
import hashlib
import os
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine

from twiggy_genie.config import (
    SUPPORTED_POSTGRES_MAJOR_VERSION,
    get_test_app_database_url,
    get_test_database_url,
)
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
from twiggy_genie.db import seed as seed_module
from twiggy_genie.db.cli import _alembic_config
from twiggy_genie.db.seed import seed_catalog
from twiggy_genie.db.session import check_connection, make_engine, session_scope
from twiggy_genie.models.catalog import Dish

pytestmark = pytest.mark.integration

_TRUNCATE_SQL = text(
    "TRUNCATE TABLE order_lifecycle_events, order_confirmations, order_items, orders, "
    "cart_items, carts, evaluation_intents, user_profiles, dishes, restaurants, users "
    "RESTART IDENTITY CASCADE"
)


def _postgres_major_version(server_version_num: int) -> int:
    return server_version_num // 10000


async def _server_major_version(admin_url: URL) -> int:
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            raw_version = await connection.scalar(text("SHOW server_version_num"))
    finally:
        await engine.dispose()
    return _postgres_major_version(int(raw_version))


async def _drop_test_database(configured_url: str, db_name: str) -> None:
    admin_url = make_url(configured_url).set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


async def _create_disposable_database(configured_test_url: str, prefix: str) -> tuple[str, str]:
    base_url = make_url(configured_test_url)
    db_name = f"{prefix}_{uuid.uuid4().hex[:10]}"
    rendered = base_url.set(database=db_name).render_as_string(hide_password=False)
    admin_url = base_url.set(database="postgres")
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        await engine.dispose()
    return db_name, rendered


@asynccontextmanager
async def _disposable_migration_database(
    configured_test_url: str, prefix: str
) -> AsyncIterator[str]:
    db_name, rendered = await _create_disposable_database(configured_test_url, prefix)
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = rendered
    try:
        yield rendered
    finally:
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        await _drop_test_database(configured_test_url, db_name)


async def _backend_pid(session_or_connection: AsyncSession | AsyncConnection) -> int:
    return int(await session_or_connection.scalar(text("SELECT pg_catalog.pg_backend_pid()")))


async def _wait_for_lock_wait(
    engine: AsyncEngine,
    target_pid: int | None = None,
    *,
    expected_blocker_pid: int | None = None,
    query_pattern: str | None = None,
    expected_relation: str | None = None,
    expected_mode: str | None = None,
    timeout: float = 20.0,
) -> dict[str, object]:
    if (
        target_pid is None
        and query_pattern is None
        and expected_blocker_pid is None
        and expected_relation is None
    ):
        pytest.fail("_wait_for_lock_wait requires a pid, blocker pid, query pattern, or relation")
    clauses = ["a.wait_event_type = 'Lock'"]
    params: dict[str, object] = {
        "relation": expected_relation,
        "mode": expected_mode,
    }
    if target_pid is not None:
        clauses.append("a.pid = :pid")
        params["pid"] = target_pid
    if query_pattern is not None:
        clauses.append("a.query ILIKE :query_pattern")
        params["query_pattern"] = query_pattern
    if expected_blocker_pid is not None:
        clauses.append(":blocker = ANY(pg_catalog.pg_blocking_pids(a.pid))")
        params["blocker"] = expected_blocker_pid
    deadline = asyncio.get_running_loop().time() + timeout
    last: dict[str, object] = {}
    async with engine.connect() as monitor:
        while True:
            row = (
                await monitor.execute(
                    text(
                        "SELECT a.pid, a.query, a.wait_event_type, a.wait_event, "
                        "       pg_catalog.pg_blocking_pids(a.pid) AS blocking_pids, "
                        "       EXISTS (SELECT 1 FROM pg_catalog.pg_locks l "
                        "                WHERE l.pid = a.pid AND NOT l.granted) "
                        "           AS has_ungranted_lock, "
                        "       EXISTS (SELECT 1 FROM pg_catalog.pg_locks l "
                        "                WHERE l.pid = a.pid AND NOT l.granted "
                        "                  AND (CAST(:relation AS text) IS NULL "
                        "                       OR l.relation = CAST(:relation AS regclass)) "
                        "                  AND (CAST(:mode AS text) IS NULL OR l.mode = :mode)) "
                        "           AS has_expected_lock "
                        "  FROM pg_catalog.pg_stat_activity a "
                        f" WHERE {' AND '.join(clauses)}"
                    ),
                    params,
                )
            ).mappings().first()
            if row is not None:
                last = dict(row)
                blockers = list(row["blocking_pids"] or [])
                if (
                    row["wait_event_type"] == "Lock"
                    and row["has_ungranted_lock"]
                    and row["has_expected_lock"]
                    and blockers
                ):
                    return last
            if asyncio.get_running_loop().time() >= deadline:
                waiting = (
                    await monitor.execute(
                        text(
                            "SELECT pid, query, wait_event_type, wait_event, "
                            "       pg_catalog.pg_blocking_pids(pid) AS blocking_pids "
                            "  FROM pg_catalog.pg_stat_activity "
                            " WHERE wait_event_type = 'Lock' OR pid = :pid"
                        ),
                        {"pid": target_pid or -1},
                    )
                ).mappings().all()
                lock_rows = (
                    await monitor.execute(
                        text(
                            "SELECT l.pid, l.locktype, l.relation::text AS relation, "
                            "       l.mode, l.granted "
                            "  FROM pg_catalog.pg_locks l "
                            " WHERE NOT l.granted"
                        )
                    )
                ).mappings().all()
                pytest.fail(
                    "backend was not observed waiting on a PostgreSQL lock "
                    f"(expected blocker {expected_blocker_pid}); last state: {last}; "
                    f"waiting backends: {[dict(row) for row in waiting]}; "
                    f"ungranted locks: {[dict(row) for row in lock_rows]}"
                )
            await asyncio.sleep(0.02)


async def _wait_for_granted_relation_lock(
    engine: AsyncEngine,
    pid: int,
    relation: str,
    modes: tuple[str, ...],
    timeout: float = 10.0,
) -> str:
    def normalize(mode: str) -> str:
        return re.sub(r"(?<!^)(?=[A-Z])", "_", mode.removesuffix("Lock")).upper()

    deadline = asyncio.get_running_loop().time() + timeout
    async with engine.connect() as monitor:
        while True:
            rows = (
                await monitor.execute(
                    text(
                        "SELECT l.mode FROM pg_catalog.pg_locks l "
                        " WHERE l.pid = :pid AND l.granted AND l.locktype = 'relation' "
                        "   AND l.relation = CAST(:relation AS regclass)"
                    ),
                    {"pid": pid, "relation": relation},
                )
            ).scalars().all()
            for raw_mode in rows:
                mode = normalize(str(raw_mode))
                if mode in modes:
                    return mode
            if asyncio.get_running_loop().time() >= deadline:
                pytest.fail(
                    f"backend {pid} did not acquire {modes} on {relation}; "
                    f"found {[normalize(str(row)) for row in rows]}"
                )
            await asyncio.sleep(0.02)


async def _schema_and_data_snapshot(
    session: AsyncSession | AsyncConnection,
) -> dict[str, object]:
    constraints = (
        await session.execute(
            text(
                "SELECT con.conname, con.contype, pg_catalog.pg_get_constraintdef(con.oid) "
                "  FROM pg_catalog.pg_constraint con "
                "  JOIN pg_catalog.pg_class cls ON cls.oid = con.conrelid "
                " WHERE cls.relnamespace = 'public'::regnamespace "
                " ORDER BY con.conname"
            )
        )
    ).all()
    triggers = (
        await session.execute(
            text(
                "SELECT tg.tgname, tg.tgrelid::regclass::text, "
                "       pg_catalog.pg_get_triggerdef(tg.oid) "
                "  FROM pg_catalog.pg_trigger tg "
                "  JOIN pg_catalog.pg_class cls ON cls.oid = tg.tgrelid "
                " WHERE cls.relnamespace = 'public'::regnamespace AND NOT tg.tgisinternal "
                " ORDER BY tg.tgname"
            )
        )
    ).all()
    functions = (
        await session.execute(
            text(
                "SELECT p.proname, p.proowner::regrole::text, p.prosecdef, p.proconfig "
                "  FROM pg_catalog.pg_proc p "
                " WHERE p.pronamespace = 'public'::regnamespace "
                " ORDER BY p.proname, p.proargtypes::text"
            )
        )
    ).all()
    table_privileges = (
        await session.execute(
            text(
                "SELECT table_name, privilege_type "
                "  FROM information_schema.table_privileges "
                " WHERE grantee = 'twiggy_app' AND table_schema = 'public' "
                " ORDER BY 1, 2"
            )
        )
    ).all()
    column_privileges = (
        await session.execute(
            text(
                "SELECT table_name, column_name, privilege_type "
                "  FROM information_schema.column_privileges "
                " WHERE grantee = 'twiggy_app' AND table_schema = 'public' "
                " ORDER BY 1, 2, 3"
            )
        )
    ).all()
    routine_privileges = (
        await session.execute(
            text(
                "SELECT routine_name, privilege_type "
                "  FROM information_schema.routine_privileges "
                " WHERE grantee = 'twiggy_app' AND routine_schema = 'public' "
                " ORDER BY 1, 2"
            )
        )
    ).all()
    version = await session.scalar(text("SELECT version_num FROM alembic_version"))
    digests: dict[str, str] = {}
    tables = [
        "restaurants",
        "dishes",
        "users",
        "user_profiles",
        "evaluation_intents",
        "carts",
        "cart_items",
        "order_confirmations",
        "orders",
        "order_items",
    ]
    if await session.scalar(text("SELECT to_regclass('public.order_lifecycle_events')")):
        tables.append("order_lifecycle_events")
    for table in tables:
        digests[table] = str(
            await session.scalar(
                text(
                    f"SELECT md5(coalesce(string_agg(row_to_json(t)::text, '|' "
                    f"ORDER BY row_to_json(t)::text), '')) FROM public.{table} t"
                )
            )
        )
    return {
        "version": version,
        "constraints": [tuple(row) for row in constraints],
        "triggers": [tuple(row) for row in triggers],
        "functions": [tuple(row) for row in functions],
        "table_privileges": [tuple(row) for row in table_privileges],
        "column_privileges": [tuple(row) for row in column_privileges],
        "routine_privileges": [tuple(row) for row in routine_privileges],
        "row_digests": digests,
    }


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
        major_version = asyncio.run(_server_major_version(admin_url))
    except Exception as exc:
        pytest.fail(f"TWIGGY_TEST_DATABASE_URL is configured but PostgreSQL is unreachable: {exc}")
    if major_version != SUPPORTED_POSTGRES_MAJOR_VERSION:
        pytest.fail(
            f"PostgreSQL {SUPPORTED_POSTGRES_MAJOR_VERSION} is required; "
            f"TWIGGY_TEST_DATABASE_URL points to PostgreSQL {major_version}."
        )

    try:
        asyncio.run(create_db())
    except Exception as exc:
        pytest.fail(f"TWIGGY_TEST_DATABASE_URL is configured but PostgreSQL is unreachable: {exc}")

    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = rendered
    try:
        config = _alembic_config()
        command.upgrade(config, "head")
        command.check(config)
    except Exception as exc:
        asyncio.run(_drop_test_database(configured_test_url, db_name))
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        pytest.fail(f"Alembic migration failed or does not match SQLAlchemy metadata: {exc}")

    yield rendered

    asyncio.run(_drop_test_database(configured_test_url, db_name))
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


@pytest.fixture(scope="module")
def app_database_url(configured_test_url: str, migrated_database: str) -> str:
    configured = get_test_app_database_url()
    if configured is None:
        pytest.fail(
            "TWIGGY_TEST_APP_DATABASE_URL is required to verify twiggy_app runtime permissions."
        )
    db_name = make_url(migrated_database).database
    return make_url(configured).set(database=db_name).render_as_string(hide_password=False)


@pytest_asyncio.fixture(scope="module")
async def app_engine(app_database_url: str) -> AsyncIterator[AsyncEngine]:
    active_engine = create_async_engine(app_database_url)
    try:
        async with active_engine.connect() as connection:
            current_user = await connection.scalar(text("SELECT current_user"))
            if current_user != "twiggy_app":
                pytest.fail(
                    "TWIGGY_TEST_APP_DATABASE_URL must authenticate as twiggy_app; "
                    f"got {current_user!r}."
                )
    except Exception as exc:
        await active_engine.dispose()
        pytest.fail(f"TWIGGY_TEST_APP_DATABASE_URL is unreachable or misconfigured: {exc}")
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


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def _cart_fingerprint(session: AsyncSession, cart_id: uuid.UUID) -> str:
    return str(
        await session.scalar(
            text("SELECT public.cart_fingerprint(:cart_id)"), {"cart_id": cart_id}
        )
    )


async def _rollback_and_refresh(
    session: AsyncSession, *objects: object
) -> None:
    await session.rollback()
    for obj in objects:
        await session.refresh(obj)


async def _seed_user_and_cart(session: AsyncSession) -> tuple[UserORM, CartORM]:
    await seed_catalog(session)
    user = UserORM()
    session.add(user)
    await session.flush()
    cart = CartORM(user_id=user.id)
    session.add(cart)
    await session.commit()
    return user, cart


async def _add_cart_item(
    session: AsyncSession,
    cart: CartORM,
    dish_id: str,
    *,
    quantity: int = 1,
    name_at_add: str | None = None,
    unit_price: Decimal | None = None,
    restaurant_id: str | None = None,
) -> CartItemORM:
    dish = await session.get(DishORM, dish_id)
    assert dish is not None
    item = CartItemORM(
        cart_id=cart.id,
        dish_id=dish.id,
        restaurant_id=restaurant_id if restaurant_id is not None else dish.restaurant_id,
        name_at_add=name_at_add if name_at_add is not None else dish.name,
        quantity=quantity,
        unit_price=unit_price if unit_price is not None else Decimal(dish.price),
    )
    session.add(item)
    await session.commit()
    return item


async def _create_confirmation(
    session: AsyncSession,
    user: UserORM,
    cart: CartORM,
    *,
    token_label: str = "confirmation-token-one",
    total_amount: Decimal,
    cart_fingerprint: str | None = None,
    cart_version: int | None = None,
    restaurant_id: str = "R001",
    created_at: datetime | None = None,
    expires_at: datetime | None = None,
    used_at: datetime | None = None,
    revoked_at: datetime | None = None,
) -> OrderConfirmationORM:
    now = created_at if created_at is not None else datetime.now(UTC)
    confirmation = OrderConfirmationORM(
        user_id=user.id,
        cart_id=cart.id,
        restaurant_id=restaurant_id,
        cart_version=cart_version if cart_version is not None else cart.version,
        cart_fingerprint=cart_fingerprint
        if cart_fingerprint is not None
        else await _cart_fingerprint(session, cart.id),
        total_amount=total_amount,
        currency="INR",
        key_id="test-key-1",
        token_hash=_sha256_hex(token_label),
        created_at=now,
        expires_at=expires_at if expires_at is not None else now + timedelta(minutes=10),
        used_at=used_at,
        revoked_at=revoked_at,
    )
    session.add(confirmation)
    await session.commit()
    return confirmation


async def _seed_downgrade_state(
    session: AsyncSession, *, clear_cart_items: bool
) -> tuple[uuid.UUID, uuid.UUID]:
    user, cart = await _seed_user_and_cart(session)
    dish = await session.get(DishORM, "D0001")
    assert dish is not None
    item = await _add_cart_item(session, cart, dish.id, quantity=1)
    await session.refresh(cart)
    confirmation = await _create_confirmation(
        session,
        user,
        cart,
        token_label="p2-downgrade-test-token",
        total_amount=Decimal(dish.price),
        cart_fingerprint=await _cart_fingerprint(session, cart.id),
    )
    if clear_cart_items:
        await session.delete(item)
        await session.commit()
        await session.refresh(cart)
    return cart.id, confirmation.id


async def test_cart_and_order_ownership_constraints(session: AsyncSession) -> None:
    user, cart = await _seed_user_and_cart(session)
    cart_id = cart.id
    assert (cart.restaurant_id, cart.version) == (None, 1)

    with pytest.raises(IntegrityError, match="uq_carts_user_id"):
        session.add(CartORM(user_id=user.id))
        await session.commit()
    await _rollback_and_refresh(session, user, cart)

    with pytest.raises(IntegrityError, match="fk_carts_user_id"):
        session.add(CartORM(user_id=uuid.uuid4()))
        await session.commit()
    await _rollback_and_refresh(session, user, cart)

    with pytest.raises(IntegrityError):
        session.add(CartORM(user_id=None))
        await session.commit()
    await _rollback_and_refresh(session, user, cart)

    with pytest.raises(IntegrityError, match="cart version must not decrease"):
        cart.version = cart.version - 1
        await session.commit()
    await _rollback_and_refresh(session, user, cart)

    item = await _add_cart_item(session, cart, "D0001", quantity=1)
    await session.refresh(cart)
    assert (cart.restaurant_id, cart.version) == ("R001", 2)

    with pytest.raises(IntegrityError, match="uq_cart_items_cart_id_dish_id"):
        session.add(
            CartItemORM(
                cart_id=cart_id,
                dish_id="D0001",
                restaurant_id="R001",
                name_at_add=item.name_at_add,
                quantity=2,
                unit_price=Decimal("100.00"),
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, item)

    with pytest.raises(IntegrityError, match="dish D9999 does not belong to restaurant R001"):
        session.add(
            CartItemORM(
                cart_id=cart_id,
                dish_id="D9999",
                restaurant_id="R001",
                name_at_add="Missing",
                quantity=1,
                unit_price=Decimal("100.00"),
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, item)

    with pytest.raises(IntegrityError, match="ck_cart_items_quantity_positive"):
        session.add(
            CartItemORM(
                cart_id=cart_id,
                dish_id="D0002",
                restaurant_id="R001",
                name_at_add="Any",
                quantity=0,
                unit_price=Decimal("100.00"),
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, item)

    other_dish = (
        await session.scalars(select(DishORM).where(DishORM.restaurant_id == "R002"))
    ).first()
    assert other_dish is not None
    with pytest.raises(IntegrityError, match="belongs to restaurant"):
        session.add(
            CartItemORM(
                cart_id=cart_id,
                dish_id=other_dish.id,
                restaurant_id="R002",
                name_at_add=other_dish.name,
                quantity=1,
                unit_price=Decimal(other_dish.price),
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, item)

    with pytest.raises(IntegrityError, match="cannot delete a populated cart"):
        await session.execute(text("DELETE FROM public.carts WHERE id = :id"), {"id": cart_id})
        await session.commit()
    await _rollback_and_refresh(session, user, cart, item)

    item.quantity = 2
    await session.commit()
    await session.refresh(cart)
    assert cart.version == 3

    await session.delete(item)
    await session.commit()
    await session.refresh(cart)
    assert (cart.restaurant_id, cart.version) == (None, 4)


async def test_confirmation_snapshot_and_order_redemption_invariants(
    session: AsyncSession,
) -> None:
    user, cart = await _seed_user_and_cart(session)
    dish = await session.get(DishORM, "D0001")
    assert dish is not None
    unit_price = Decimal(dish.price)
    item = await _add_cart_item(session, cart, dish.id, quantity=2, unit_price=unit_price)
    await session.refresh(cart)

    fingerprint = await _cart_fingerprint(session, cart.id)
    total = unit_price * 2
    now = datetime.now(UTC)
    used_at = now + timedelta(seconds=1)
    confirmation = await _create_confirmation(
        session,
        user,
        cart,
        token_label="token-one",
        total_amount=total,
        cart_fingerprint=fingerprint,
        created_at=now,
        used_at=used_at,
    )
    confirmation_id = confirmation.id

    with pytest.raises(IntegrityError, match="uq_order_confirmations_token_hash"):
        await _create_confirmation(
            session,
            user,
            cart,
            token_label="token-one",
            total_amount=total,
            cart_fingerprint=fingerprint,
            cart_version=cart.version + 10,
            created_at=now,
        )
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="uq_order_confirmations_cart_version"):
        await _create_confirmation(
            session,
            user,
            cart,
            token_label="token-two",
            total_amount=total,
            cart_fingerprint=fingerprint,
            created_at=now,
        )
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="fk_order_confirmations_user_cart"):
        await _create_confirmation(
            session,
            UserORM(id=uuid.uuid4()),
            cart,
            token_label="token-other-user",
            total_amount=total,
            cart_fingerprint=fingerprint,
            cart_version=cart.version + 30,
            created_at=now,
        )
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="fk_order_confirmations_cart_restaurant"):
        await _create_confirmation(
            session,
            user,
            cart,
            token_label="token-other-restaurant",
            total_amount=total,
            cart_fingerprint=fingerprint,
            cart_version=cart.version + 40,
            restaurant_id="R002",
            created_at=now,
        )
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="ck_order_confirmations_expires_after_created"):
        await _create_confirmation(
            session,
            user,
            cart,
            token_label="token-bad-expiry",
            total_amount=total,
            cart_fingerprint=fingerprint,
            cart_version=cart.version + 20,
            created_at=now,
            expires_at=now - timedelta(seconds=1),
        )
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="confirmation snapshot columns are immutable"):
        confirmation.total_amount = total + Decimal("1.00")
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="used_at may only transition once"):
        confirmation.used_at = used_at + timedelta(seconds=1)
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="order confirmations cannot be deleted"):
        await session.delete(confirmation)
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    unredeemed = await _create_confirmation(
        session,
        user,
        cart,
        token_label="token-unredeemed",
        total_amount=total,
        cart_fingerprint=fingerprint,
        cart_version=cart.version + 50,
        created_at=now,
    )
    with pytest.raises(IntegrityError, match="order requires a redeemed, unrevoked confirmation"):
        session.add(
            OrderORM(
                user_id=user.id,
                restaurant_id="R001",
                confirmation_id=unredeemed.id,
                total_amount=total,
                confirmed_at=used_at,
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="order does not match its confirmation"):
        session.add(
            OrderORM(
                user_id=user.id,
                restaurant_id="R001",
                confirmation_id=confirmation_id,
                total_amount=total + Decimal("1.00"),
                confirmed_at=used_at,
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    with pytest.raises(IntegrityError, match="outside the confirmation validity window"):
        session.add(
            OrderORM(
                user_id=user.id,
                restaurant_id="R001",
                confirmation_id=confirmation_id,
                total_amount=total,
                confirmed_at=now + timedelta(minutes=30),
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, confirmation, dish, item)

    order = OrderORM(
        user_id=user.id,
        restaurant_id="R001",
        confirmation_id=confirmation_id,
        total_amount=total,
        confirmed_at=used_at,
    )
    session.add(order)
    await session.flush()

    order_item = OrderItemORM(
        order_id=order.id,
        dish_id_snapshot=dish.id,
        name_snapshot=item.name_at_add,
        quantity=2,
        unit_price=unit_price,
        line_total=total,
    )
    session.add(order_item)
    await session.commit()

    dish.name = "Changed Dish Name"
    dish.price = 999
    await session.commit()

    refreshed_item = await session.get(OrderItemORM, order_item.id)
    assert refreshed_item is not None
    assert (refreshed_item.dish_id_snapshot, refreshed_item.name_snapshot) == (
        dish.id,
        item.name_at_add,
    )
    assert (refreshed_item.quantity, refreshed_item.unit_price, refreshed_item.line_total) == (
        2,
        unit_price,
        total,
    )

    with pytest.raises(IntegrityError, match="order items are immutable"):
        refreshed_item.name_snapshot = "Tampered"
        await session.commit()
    await _rollback_and_refresh(
        session, user, cart, confirmation, dish, item, order, refreshed_item
    )

    with pytest.raises(IntegrityError, match="orders cannot be deleted"):
        await session.execute(text("DELETE FROM public.orders WHERE id = :id"), {"id": order.id})
        await session.commit()
    await _rollback_and_refresh(
        session, user, cart, confirmation, dish, item, order, refreshed_item
    )

    order.status = "cancelled"
    order.cancelled_at = used_at + timedelta(minutes=1)
    await session.commit()

    with pytest.raises(IntegrityError, match="cancelled orders cannot be modified"):
        order.status = "confirmed"
        order.cancelled_at = None
        await session.commit()
    await _rollback_and_refresh(
        session, user, cart, confirmation, dish, item, order, refreshed_item
    )


async def test_catalog_change_invalidates_pending_confirmation(session: AsyncSession) -> None:
    user, cart = await _seed_user_and_cart(session)
    dish = await session.get(DishORM, "D0001")
    assert dish is not None
    await _add_cart_item(session, cart, dish.id, quantity=1)
    await session.refresh(cart)
    total = Decimal(dish.price)

    confirmation = await _create_confirmation(
        session,
        user,
        cart,
        token_label="token-catalog-change",
        total_amount=total,
        created_at=datetime.now(UTC),
    )

    dish.name = "Changed Dish Name"
    await session.commit()

    with pytest.raises(IntegrityError, match="catalog approval changed for dish D0001"):
        await _cart_fingerprint(session, cart.id)
    await _rollback_and_refresh(session, user, cart, dish, confirmation)

    confirmation.used_at = datetime.now(UTC)
    await session.commit()

    with pytest.raises(IntegrityError, match="catalog approval changed for dish D0001"):
        session.add(
            OrderORM(
                user_id=user.id,
                restaurant_id="R001",
                confirmation_id=confirmation.id,
                total_amount=total,
                confirmed_at=confirmation.used_at,
            )
        )
        await session.commit()
    await _rollback_and_refresh(session, user, cart, dish, confirmation)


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


def test_postgres_major_version_parsing() -> None:
    assert _postgres_major_version(160009) == 16
    assert _postgres_major_version(180000) == 18


@pytest.fixture
def inject_overlong_dish_id(monkeypatch: pytest.MonkeyPatch) -> None:
    original = seed_module._dish_values

    def _mutate(dish: Dish) -> dict[str, object]:
        values = original(dish)
        if values["id"] == "D0001":
            values["id"] = "D" * 17
        return values

    monkeypatch.setattr(seed_module, "_dish_values", _mutate)


async def test_catalog_seed_rolls_back_on_db_error(
    engine: AsyncEngine,
    inject_overlong_dish_id: None,
) -> None:
    async with engine.begin() as connection:
        await connection.execute(_TRUNCATE_SQL)

    with pytest.raises(DataError):
        async with session_scope(engine=engine) as active_session:
            await seed_catalog(active_session)

    async with session_scope(engine=engine) as verify_session:
        assert await verify_session.scalar(select(func.count()).select_from(RestaurantORM)) == 0
        assert await verify_session.scalar(select(func.count()).select_from(DishORM)) == 0


async def test_catalog_seed_commit_false_caller_rollback(
    engine: AsyncEngine,
    inject_overlong_dish_id: None,
) -> None:
    async with engine.begin() as connection:
        await connection.execute(_TRUNCATE_SQL)

    async with session_scope(engine=engine) as active_session:
        await active_session.begin()
        with pytest.raises(DataError):
            await seed_catalog(active_session, commit=False)
        await active_session.rollback()

    async with session_scope(engine=engine) as verify_session:
        assert await verify_session.scalar(select(func.count()).select_from(RestaurantORM)) == 0
        assert await verify_session.scalar(select(func.count()).select_from(DishORM)) == 0


async def test_twiggy_app_role_permissions_and_introspection(
    app_engine: AsyncEngine,
) -> None:
    protected_tables = (
        "carts",
        "cart_items",
        "order_confirmations",
        "orders",
        "order_items",
    )
    owner_functions = (
        "public.cart_fingerprint(uuid)",
        "public.assert_order_total(uuid)",
        "public.tg_carts_guard()",
        "public.tg_order_items_total()",
    )
    confirmation_columns = (
        "id",
        "user_id",
        "cart_id",
        "restaurant_id",
        "cart_version",
        "cart_fingerprint",
        "total_amount",
        "currency",
        "key_id",
        "expires_at",
        "used_at",
        "revoked_at",
        "created_at",
    )

    async with app_engine.connect() as connection:
        assert await connection.scalar(text("SELECT current_user")) == "twiggy_app"
        role = dict(
            (
                await connection.execute(
                    text("SELECT * FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_app'")
                )
            )
            .mappings()
            .one()
        )
        assert role["rolcanlogin"] is True
        assert not any(
            role[attr] for attr in ("rolsuper", "rolcreaterole", "rolcreatedb", "rolbypassrls")
        )
        assert not await connection.scalar(
            text("SELECT pg_catalog.pg_has_role('twiggy_app', 'twiggy_owner', 'MEMBER')")
        )
        owner_role = dict(
            (
                await connection.execute(
                    text("SELECT * FROM pg_catalog.pg_roles WHERE rolname = 'twiggy_owner'")
                )
            )
            .mappings()
            .one()
        )
        assert owner_role["rolcanlogin"] is False

        for table in protected_tables:
            if table == "order_confirmations":
                continue
            assert await connection.scalar(
                text(f"SELECT has_table_privilege('public.{table}', 'SELECT')")
            )
            for action in ("INSERT", "UPDATE", "DELETE"):
                assert not await connection.scalar(
                    text(f"SELECT has_table_privilege('public.{table}', '{action}')")
                )

        assert not await connection.scalar(
            text("SELECT has_table_privilege('public.order_confirmations', 'SELECT')")
        )
        for action in ("INSERT", "UPDATE", "DELETE"):
            assert not await connection.scalar(
                text(f"SELECT has_table_privilege('public.order_confirmations', '{action}')")
            )
        assert not await connection.scalar(
            text(
                "SELECT has_column_privilege("
                "'public.order_confirmations', 'token_hash', 'SELECT')"
            )
        )
        for column in confirmation_columns:
            assert await connection.scalar(
                text(
                    "SELECT has_column_privilege("
                    f"'public.order_confirmations', '{column}', 'SELECT')"
                )
            )
        for function in owner_functions:
            assert not await connection.scalar(
                text(f"SELECT has_function_privilege('{function}', 'EXECUTE')")
            )

            remaining = await connection.execute(
                text("SELECT id FROM public.order_confirmations")
            )
            assert remaining.all() == []
            with pytest.raises(
                ProgrammingError, match="permission denied for table order_confirmations"
            ):
                await connection.execute(text("SELECT token_hash FROM public.order_confirmations"))
            await connection.rollback()
            with pytest.raises(ProgrammingError, match="permission denied for table carts"):
                await connection.execute(
                    text(
                        "INSERT INTO public.carts (id, user_id) "
                        "VALUES (gen_random_uuid(), gen_random_uuid())"
                    )
                )
            await connection.rollback()
            with pytest.raises(ProgrammingError, match="permission denied for function"):
                await connection.execute(text("SELECT public.cart_fingerprint(gen_random_uuid())"))
            await connection.rollback()


async def test_migration_downgrade_upgrade_cycle(configured_test_url: str) -> None:
    async with _disposable_migration_database(configured_test_url, "twiggy_p2_cycle") as rendered:
        config = _alembic_config()
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.downgrade, config, "0002_confirmation_cart_integrity")
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.downgrade, config, "0001_initial")
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.check, config)

        engine = make_engine(rendered)
        try:
            async with engine.connect() as connection:
                secdef_functions = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT p.proname FROM pg_catalog.pg_proc p "
                                " WHERE p.pronamespace = 'public'::regnamespace "
                                "   AND p.prosecdef AND p.proowner = 'twiggy_owner'::regrole"
                            )
                        )
                    ).scalars().all()
                )
                assert secdef_functions == {
                    "cart_fingerprint",
                    "assert_order_total",
                    "tg_carts_guard",
                    "tg_cart_items_guard",
                    "tg_cart_items_sync",
                    "tg_order_confirmations_immutable",
                    "tg_orders_require_redeemed_confirmation",
                    "tg_orders_update_guard",
                    "tg_orders_delete_guard",
                    "tg_order_items_immutable",
                    "tg_order_items_total",
                    "tg_order_confirmations_cart_restaurant_check",
                    "create_cart",
                    "add_cart_item",
                    "update_cart_item_quantity",
                    "remove_cart_item",
                    "clear_cart",
                    "cart_preview",
                    "issue_confirmation",
                    "redeem_confirmation",
                    "cancel_order",
                    "get_order",
                    "tg_orders_lifecycle_init",
                    "tg_user_profiles_immutable",
                    "provision_eval_user",
                    "advance_order_lifecycle",
                    "cancel_order_before_preparing",
                    "redeem_confirmation_with_policy",
                    "register_user",
                    "get_user_auth_by_email",
                }
                assert await connection.scalar(
                    text(
                        "SELECT has_function_privilege("
                        "'twiggy_app', 'public.redeem_confirmation("
                        "uuid, varchar, varchar, uuid)', 'EXECUTE')"
                    )
                )
        finally:
            await engine.dispose()


async def test_migration_rejected_downgrade_preserves_schema_and_data(
    configured_test_url: str,
) -> None:
    async with _disposable_migration_database(configured_test_url, "twiggy_p2_reject") as rendered:
        config = _alembic_config()
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.check, config)
        await asyncio.to_thread(command.downgrade, config, "0003_cart_order_write_api")

        engine = make_engine(rendered)
        try:
            async with session_scope(engine=engine) as session:
                await seed_catalog(session)
                cart_id, confirmation_id = await _seed_downgrade_state(
                    session, clear_cart_items=True
                )
                assert await session.scalar(
                    text("SELECT restaurant_id FROM public.carts WHERE id = :cart_id"),
                    {"cart_id": cart_id},
                ) is None
                assert await session.scalar(
                    text(
                        "SELECT restaurant_id FROM public.order_confirmations WHERE id = :id"
                    ),
                    {"id": confirmation_id},
                ) == "R001"
                before = await _schema_and_data_snapshot(session)

            with pytest.raises(Exception, match="P2 0003 downgrade blocker"):
                await asyncio.to_thread(
                    command.downgrade, config, "0002_confirmation_cart_integrity"
                )

            async with session_scope(engine=engine) as session:
                after = await _schema_and_data_snapshot(session)
                assert after == before
                assert await session.scalar(text("SELECT version_num FROM alembic_version")) == (
                    "0003_cart_order_write_api"
                )
                assert await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_catalog.pg_constraint "
                        " WHERE conname = 'fk_order_confirmations_restaurant_id'"
                    )
                ) == 1
                assert await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_catalog.pg_constraint "
                        " WHERE conname = 'fk_order_confirmations_cart_restaurant'"
                    )
                ) == 0
                assert await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_catalog.pg_trigger "
                        " WHERE tgname = 'trg_order_confirmations_cart_restaurant_check'"
                    )
                ) == 1
                assert await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_catalog.pg_proc "
                        " WHERE pronamespace = 'public'::regnamespace "
                        "   AND proname = ANY(ARRAY["
                        "'create_cart', 'add_cart_item', 'update_cart_item_quantity', "
                        "'remove_cart_item', 'clear_cart', 'cart_preview', "
                        "'issue_confirmation', 'redeem_confirmation', "
                        "'cancel_order', 'get_order'])"
                    )
                ) == 10
            await asyncio.to_thread(command.upgrade, config, "head")
            await asyncio.to_thread(command.check, config)
        finally:
            await engine.dispose()


async def test_migration_downgrade_preflight_waits_for_cart_writer(
    configured_test_url: str,
) -> None:
    async with _disposable_migration_database(configured_test_url, "twiggy_p2_lock") as rendered:
        config = _alembic_config()
        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.downgrade, config, "0003_cart_order_write_api")

        engine = make_engine(rendered)
        try:
            async with session_scope(engine=engine) as session:
                await seed_catalog(session)
                cart_id, _ = await _seed_downgrade_state(session, clear_cart_items=False)
                before = await _schema_and_data_snapshot(session)

            release_writer = asyncio.Event()
            writer_ready: asyncio.Future[int] = asyncio.get_running_loop().create_future()
            after_writer: dict[str, object] = {}

            async def write_cart_mutation() -> None:
                async with engine.connect() as connection:
                    async with connection.begin():
                        pid = await _backend_pid(connection)
                        writer_ready.set_result(pid)
                        await connection.execute(
                            text("SELECT 1 FROM public.carts WHERE id = :cart_id FOR UPDATE"),
                            {"cart_id": cart_id},
                        )
                        await connection.execute(
                            text("DELETE FROM public.cart_items WHERE cart_id = :cart_id"),
                            {"cart_id": cart_id},
                        )
                        await _wait_for_granted_relation_lock(
                            engine, pid, "public.carts", ("ROW_EXCLUSIVE",)
                        )
                        await release_writer.wait()
                    after_writer.update(await _schema_and_data_snapshot(connection))

            writer_task = asyncio.create_task(write_cart_mutation())
            blocker = await asyncio.wait_for(writer_ready, timeout=5)
            downgrade_task = asyncio.create_task(
                asyncio.to_thread(command.downgrade, config, "0002_confirmation_cart_integrity")
            )
            wait_state = await _wait_for_lock_wait(
                engine,
                None,
                expected_blocker_pid=blocker,
                expected_relation="public.carts",
                expected_mode="ShareRowExclusiveLock",
            )
            assert wait_state["wait_event_type"] == "Lock"
            assert wait_state["has_ungranted_lock"] is True
            assert wait_state["has_expected_lock"] is True
            assert blocker in list(wait_state["blocking_pids"] or [])
            assert not downgrade_task.done()

            release_writer.set()
            await writer_task
            with pytest.raises(Exception, match="P2 0003 downgrade blocker"):
                await downgrade_task

            async with session_scope(engine=engine) as session:
                after = await _schema_and_data_snapshot(session)
                assert after == after_writer
                assert after["row_digests"] != before["row_digests"]
            await asyncio.to_thread(command.upgrade, config, "head")
            await asyncio.to_thread(command.check, config)
        finally:
            await engine.dispose()
