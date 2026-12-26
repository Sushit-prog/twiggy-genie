from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from tests.test_db_integration import (
    _backend_pid,
    _cart_fingerprint,
    _seed_user_and_cart,
    _wait_for_granted_relation_lock,
    _wait_for_lock_wait,
)

from twiggy_genie.db import (
    CartItemORM,
    CartORM,
    DishORM,
    OrderConfirmationORM,
    OrderItemORM,
    OrderORM,
    RestaurantORM,
    UserORM,
)
from twiggy_genie.db.session import session_scope
from twiggy_genie.services import (
    CartOwnershipError,
    CatalogChangedError,
    ConfigurationError,
    ConfirmationInvalidError,
    DishUnavailableError,
    EmptyCartError,
    EnvConfirmationKeyProvider,
    MixedRestaurantError,
    OrderAlreadyCancelledError,
    OrderNotFoundError,
    add_item,
    cancel_order,
    clear_cart,
    create_cart,
    get_order,
    issue_confirmation,
    preview_cart,
    redeem_confirmation,
    remove_item,
    update_quantity,
)
from twiggy_genie.services.confirmation_tokens import derive_token_hash, issue_token

pytest_plugins = ["tests.test_db_integration"]
pytestmark = pytest.mark.integration

PROVIDER = EnvConfirmationKeyProvider(
    peppers={
        "k1": "phase2-test-pepper-k1-" + "a" * 40,
        "k2": "phase2-test-pepper-k2-" + "b" * 40,
    },
    active_key="k1",
)

SIGNATURES = (
    "public.create_cart(uuid)",
    "public.add_cart_item(uuid, uuid, varchar, integer)",
    "public.update_cart_item_quantity(uuid, uuid, uuid, integer)",
    "public.remove_cart_item(uuid, uuid, uuid)",
    "public.clear_cart(uuid, uuid)",
    "public.cart_preview(uuid, uuid)",
    "public.issue_confirmation(uuid, uuid, uuid, varchar, varchar, timestamptz)",
    "public.redeem_confirmation(uuid, varchar, varchar, uuid)",
    "public.cancel_order(uuid, uuid, timestamptz)",
    "public.get_order(uuid, uuid)",
)


async def _new_user(session: AsyncSession) -> UserORM:
    user = UserORM()
    session.add(user)
    await session.commit()
    return user


async def _two_dishes_same_restaurant(session: AsyncSession) -> tuple[DishORM, DishORM]:
    first = await session.scalar(select(DishORM).order_by(DishORM.id).limit(1))
    assert first is not None
    second = await session.scalar(
        select(DishORM)
        .where(DishORM.restaurant_id == first.restaurant_id, DishORM.id != first.id)
        .order_by(DishORM.id)
        .limit(1)
    )
    assert second is not None
    return first, second


async def _first_two_dishes(session: AsyncSession) -> tuple[DishORM, DishORM]:
    first = await session.scalar(select(DishORM).order_by(DishORM.id).limit(1))
    assert first is not None
    second = await session.scalar(
        select(DishORM)
        .where(DishORM.restaurant_id != first.restaurant_id)
        .order_by(DishORM.id)
        .limit(1)
    )
    assert second is not None
    return first, second


async def _owned_cart_with_items(
    session: AsyncSession,
) -> tuple[UserORM, CartORM, list[CartItemORM], list[DishORM]]:
    user, cart = await _seed_user_and_cart(session)
    user_id, cart_id = user.id, cart.id
    first, second = await _two_dishes_same_restaurant(session)
    first_id = await add_item(session, user_id, cart_id, first.id, 2)
    second_id = await add_item(session, user_id, cart_id, second.id, 1)
    assert first_id != second_id
    items = list(
        await session.scalars(
            select(CartItemORM).where(CartItemORM.cart_id == cart_id).order_by(CartItemORM.dish_id)
        )
    )
    await session.refresh(cart)
    return user, cart, items, [first, second]


async def test_p2_function_metadata_and_privileges(
    app_engine: AsyncEngine, engine: AsyncEngine
) -> None:
    async with app_engine.connect() as connection:
        assert await connection.scalar(text("SELECT current_user")) == "twiggy_app"
        for signature in SIGNATURES:
            assert await connection.scalar(
                text("SELECT has_function_privilege(:sig, 'EXECUTE')"), {"sig": signature}
            )
            owner, secdef, config = (
                await connection.execute(
                    text(
                        "SELECT p.proowner::regrole::text, p.prosecdef, p.proconfig "
                        "FROM pg_catalog.pg_proc p WHERE p.oid = CAST(:sig AS regprocedure)"
                    ),
                    {"sig": signature},
                )
            ).one()
            assert owner == "twiggy_owner"
            assert secdef is True
            assert config is not None
            assert "search_path=pg_catalog, pg_temp" in config
        assert not await connection.scalar(
            text("SELECT has_function_privilege('public.cart_fingerprint(uuid)', 'EXECUTE')")
        )
        assert not await connection.scalar(
            text("SELECT has_function_privilege('public.assert_order_total(uuid)', 'EXECUTE')")
        )
        with pytest.raises(Exception, match="permission denied to set role"):
            await connection.execute(text("SET ROLE twiggy_owner"))
        await connection.rollback()
        with pytest.raises(Exception, match="permission denied for table carts"):
            await connection.execute(
                text(
                    "INSERT INTO public.carts (id, user_id) "
                    "VALUES (gen_random_uuid(), gen_random_uuid())"
                )
            )
        await connection.rollback()

    async with engine.connect() as connection:
        for signature in SIGNATURES:
            assert not await connection.scalar(
                text("SELECT has_function_privilege('twiggy_maintenance', :sig, 'EXECUTE')"),
                {"sig": signature},
            )
            assert not await connection.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_catalog.pg_proc p, LATERAL aclexplode(p.proacl) a "
                    "WHERE p.oid = CAST(:sig AS regprocedure) "
                    "AND a.grantee = 0 AND a.privilege_type = 'EXECUTE')"
                ),
                {"sig": signature},
            )


async def test_cart_service_mutations_ownership_and_versioning(
    session: AsyncSession,
) -> None:
    user, cart = await _seed_user_and_cart(session)
    other = await _new_user(session)
    first, second = await _first_two_dishes(session)
    user_id, cart_id, other_id = user.id, cart.id, other.id
    first_dish_id, second_dish_id, restaurant_id = first.id, second.id, first.restaurant_id
    first_price, first_name = Decimal(first.price), first.name

    assert await create_cart(session, user_id) == cart_id
    item_id = await add_item(session, user_id, cart_id, first_dish_id, 2)
    await session.refresh(cart)
    assert cart.restaurant_id == restaurant_id
    assert cart.version == 2

    with pytest.raises(MixedRestaurantError):
        await add_item(session, user_id, cart_id, second_dish_id, 1)
    with pytest.raises(CartOwnershipError):
        await add_item(session, other_id, cart_id, second_dish_id, 1)
    with pytest.raises(CartOwnershipError):
        await update_quantity(session, other_id, cart_id, item_id, 3)

    await update_quantity(session, user_id, cart_id, item_id, 3)
    await session.refresh(cart)
    assert cart.version == 3
    item = await session.get(CartItemORM, item_id)
    assert item is not None
    assert (item.quantity, item.unit_price, item.name_at_add) == (3, first_price, first_name)

    await remove_item(session, user_id, cart_id, item_id)
    await session.refresh(cart)
    assert cart.restaurant_id is None
    assert cart.version == 4

    with pytest.raises(EmptyCartError):
        await preview_cart(session, user_id, cart_id)

    await add_item(session, user_id, cart_id, first_dish_id, 1)
    await clear_cart(session, user_id, cart_id)
    await session.refresh(cart)
    assert cart.restaurant_id is None
    assert cart.version == 6


async def test_cart_service_catalog_and_availability_checks(
    session: AsyncSession,
) -> None:
    user, cart = await _seed_user_and_cart(session)
    dish = await session.scalar(select(DishORM).order_by(DishORM.id).limit(1))
    assert dish is not None
    restaurant = await session.get(RestaurantORM, dish.restaurant_id)
    assert restaurant is not None
    user_id, cart_id, dish_id = user.id, cart.id, dish.id
    dish_price, dish_name = dish.price, dish.name

    restaurant.is_open = False
    await session.commit()
    with pytest.raises(DishUnavailableError):
        await add_item(session, user_id, cart_id, dish_id, 1)
    restaurant.is_open = True
    await session.commit()

    item_id = await add_item(session, user_id, cart_id, dish_id, 2)
    preview = await preview_cart(session, user_id, cart_id)
    assert preview.total_amount == Decimal(dish_price) * 2
    assert preview.cart_fingerprint == await _cart_fingerprint(session, cart_id)
    version_after_add = await session.scalar(
        text("SELECT version FROM public.carts WHERE id = :cart_id"), {"cart_id": cart_id}
    )

    await session.execute(
        text("UPDATE public.dishes SET price = :price WHERE id = :dish_id"),
        {"price": dish_price + 75, "dish_id": dish_id},
    )
    await session.commit()
    with pytest.raises(CatalogChangedError):
        await preview_cart(session, user_id, cart_id)

    await update_quantity(session, user_id, cart_id, item_id, 2)
    refreshed = await preview_cart(session, user_id, cart_id)
    assert refreshed.total_amount == Decimal(dish_price + 75) * 2
    assert refreshed.cart_fingerprint != preview.cart_fingerprint

    await session.execute(
        text("UPDATE public.dishes SET name = :name WHERE id = :dish_id"),
        {"name": dish_name + " Special", "dish_id": dish_id},
    )
    await session.commit()
    with pytest.raises(CatalogChangedError):
        await preview_cart(session, user_id, cart_id)
    with pytest.raises(CatalogChangedError):
        await update_quantity(session, user_id, cart_id, item_id, 1)

    await remove_item(session, user_id, cart_id, item_id)
    await add_item(session, user_id, cart_id, dish_id, 1)
    assert (await preview_cart(session, user_id, cart_id)).cart_version == version_after_add + 3


async def test_p2_end_to_end_through_twiggy_app_role(
    session: AsyncSession, app_engine: AsyncEngine
) -> None:
    user, cart = await _seed_user_and_cart(session)
    dish = await session.scalar(select(DishORM).order_by(DishORM.id).limit(1))
    assert dish is not None
    user_id, cart_id, dish_id = user.id, cart.id, dish.id
    dish_price, dish_name = dish.price, dish.name

    async with session_scope(engine=app_engine) as app_session:
        await create_cart(app_session, user_id)
        await add_item(app_session, user_id, cart_id, dish_id, 2)
        preview = await preview_cart(app_session, user_id, cart_id)
        issued = await issue_confirmation(
            app_session, user_id, cart_id, provider=PROVIDER, ttl_seconds=120
        )
        order_id = await redeem_confirmation(
            app_session, issued.raw_token, user_id, provider=PROVIDER
        )
        await cancel_order(app_session, user_id, order_id)
        order = await get_order(app_session, user_id, order_id)

    assert preview.currency == "INR"
    assert len(preview.items) == 1
    assert preview.total_amount == preview.items[0].line_total == Decimal(dish_price) * 2
    assert order["status"] == "cancelled"
    assert Decimal(order["total_amount"]) == Decimal(dish_price) * 2
    assert order["cancelled_at"] is not None
    assert order["items"][0]["name_snapshot"] == dish_name
    assert "token_hash" not in order

    async with session_scope(engine=app_engine) as verify:
        assert await verify.scalar(select(OrderORM).where(OrderORM.id == order_id)) is not None
        with pytest.raises(Exception, match="permission denied"):
            await verify.execute(
                text(
                    "SELECT token_hash FROM public.order_confirmations "
                    "WHERE id = :confirmation_id"
                ),
                {"confirmation_id": issued.confirmation_id},
            )

    confirmation = await session.get(OrderConfirmationORM, issued.confirmation_id)
    assert confirmation is not None
    assert confirmation.used_at is not None
    assert confirmation.token_hash != issued.raw_token


async def test_confirmation_token_format_hmac_and_rotation(
    session: AsyncSession,
) -> None:
    user, cart, items, _ = await _owned_cart_with_items(session)
    user_id, cart_id, item_id = user.id, cart.id, items[0].id
    issued = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER, ttl_seconds=30)
    parts = issued.raw_token.split(".")
    assert len(parts) == 4
    assert parts[0] == "v1" and parts[1] == "k1" and parts[2] == str(issued.confirmation_id)
    assert len(parts[3]) == 43
    assert len(base64.urlsafe_b64decode(parts[3] + "=")) == 32
    expected_hash = hmac.new(
        PROVIDER.pepper_for("k1").encode("utf-8"), issued.raw_token.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    stored = await session.scalar(
        select(OrderConfirmationORM.token_hash).where(
            OrderConfirmationORM.id == issued.confirmation_id
        )
    )
    assert stored == expected_hash == derive_token_hash(issued.raw_token, "k1", PROVIDER)

    rotated = EnvConfirmationKeyProvider(peppers=PROVIDER.peppers, active_key="k2")
    await update_quantity(session, user_id, cart_id, item_id, 5)
    rotated_issued = await issue_confirmation(session, user_id, cart_id, provider=rotated)
    assert rotated_issued.key_id == "k2"

    with pytest.raises(ConfigurationError):
        await issue_confirmation(session, user_id, cart_id, provider=PROVIDER, ttl_seconds=901)
    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, issued.raw_token, user_id, provider=rotated)
    assert (
        await redeem_confirmation(session, rotated_issued.raw_token, user_id, provider=rotated)
        is not None
    )


async def test_confirmation_single_use_and_sibling_revocation(
    session: AsyncSession,
) -> None:
    user, cart, items, _ = await _owned_cart_with_items(session)
    user_id, cart_id, item_id = user.id, cart.id, items[0].id
    first = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER)
    await update_quantity(session, user_id, cart_id, item_id, 5)
    second = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER)

    revoked_first = await session.get(OrderConfirmationORM, first.confirmation_id)
    assert revoked_first is not None
    assert revoked_first.revoked_at is not None

    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, first.raw_token, user_id, provider=PROVIDER)
    order_id = await redeem_confirmation(session, second.raw_token, user_id, provider=PROVIDER)
    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, second.raw_token, user_id, provider=PROVIDER)

    assert await session.scalar(select(OrderORM).where(OrderORM.id == order_id)) is not None
    assert await session.scalar(select(OrderORM)) is not None
    assert await session.scalar(select(CartItemORM).where(CartItemORM.cart_id == cart_id)) is None
    used = await session.get(OrderConfirmationORM, second.confirmation_id)
    assert used is not None and used.used_at is not None


async def test_expired_confirmation_is_rejected(
    session: AsyncSession,
) -> None:
    user, cart, _, _ = await _owned_cart_with_items(session)
    user_id, cart_id = user.id, cart.id
    confirmation_id = uuid.uuid4()
    now = datetime.now(UTC)
    raw_token = (
        f"v1.k1.{confirmation_id}."
        + base64.urlsafe_b64encode(b"z" * 32).rstrip(b"=").decode("ascii")
    )
    confirmation = OrderConfirmationORM(
        id=confirmation_id,
        user_id=user_id,
        cart_id=cart_id,
        restaurant_id=cart.restaurant_id,
        cart_version=cart.version,
        cart_fingerprint=await _cart_fingerprint(session, cart_id),
        total_amount=Decimal("100.00"),
        currency="INR",
        key_id="k1",
        token_hash=derive_token_hash(raw_token, "k1", PROVIDER),
        created_at=now - timedelta(minutes=20),
        expires_at=now - timedelta(minutes=10),
    )
    session.add(confirmation)
    await session.commit()

    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, raw_token, user_id, provider=PROVIDER)
    assert await session.scalar(select(OrderORM)) is None


async def test_redeem_rolls_back_when_catalog_changes(
    session: AsyncSession,
) -> None:
    user, cart, _, dishes = await _owned_cart_with_items(session)
    user_id, cart_id = user.id, cart.id
    await preview_cart(session, user_id, cart_id)
    issued = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER)

    await session.execute(
        text("UPDATE public.dishes SET price = :price WHERE id = :id"),
        {"price": dishes[0].price + 25, "id": dishes[0].id},
    )
    await session.commit()

    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, issued.raw_token, user_id, provider=PROVIDER)
    assert await session.scalar(select(OrderORM)) is None
    assert await session.scalar(select(OrderItemORM)) is None
    assert (
        await session.scalar(select(CartItemORM).where(CartItemORM.cart_id == cart_id)) is not None
    )
    confirmation = await session.get(OrderConfirmationORM, issued.confirmation_id)
    assert confirmation is not None and confirmation.used_at is None
    with pytest.raises(CatalogChangedError):
        await preview_cart(session, user_id, cart_id)


async def test_concurrent_redemption_is_single_use(
    engine: AsyncEngine, session: AsyncSession
) -> None:
    user, cart, _, _ = await _owned_cart_with_items(session)
    user_id, cart_id = user.id, cart.id
    issued = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER)

    async def attempt() -> uuid.UUID | BaseException:
        async with session_scope(engine=engine) as active_session:
            return await redeem_confirmation(
                active_session, issued.raw_token, user_id, provider=PROVIDER
            )

    outcomes = await asyncio.gather(
        attempt(),
        attempt(),
        attempt(),
        return_exceptions=True,
    )
    successes = [item for item in outcomes if isinstance(item, uuid.UUID)]
    failures = [item for item in outcomes if isinstance(item, ConfirmationInvalidError)]
    assert len(successes) == 1
    assert len(failures) == 2
    assert await session.scalar(select(OrderORM)) is not None


async def test_order_cancellation_and_ownership(
    session: AsyncSession,
) -> None:
    user, cart, _, _ = await _owned_cart_with_items(session)
    other = await _new_user(session)
    user_id, cart_id, other_id = user.id, cart.id, other.id
    issued = await issue_confirmation(session, user_id, cart_id, provider=PROVIDER)
    order_id = await redeem_confirmation(
        session, issued.raw_token, user_id, provider=PROVIDER
    )
    order = await get_order(session, user_id, order_id)
    assert order["status"] == "confirmed"
    assert len(order["items"]) == 2
    assert Decimal(order["total_amount"]) == sum(
        Decimal(str(item["line_total"])) for item in order["items"]
    )

    with pytest.raises(OrderNotFoundError):
        await get_order(session, other_id, order_id)
    with pytest.raises(OrderNotFoundError):
        await cancel_order(session, other_id, order_id)

    cancelled_at = datetime.now(UTC) + timedelta(seconds=1)
    await cancel_order(session, user_id, order_id, cancelled_at=cancelled_at)
    with pytest.raises(OrderAlreadyCancelledError):
        await cancel_order(session, user_id, order_id)
    assert (await get_order(session, user_id, order_id))["status"] == "cancelled"

    orm_order = await session.get(OrderORM, order_id)
    assert orm_order is not None
    with pytest.raises(Exception, match="order snapshot columns are immutable"):
        orm_order.total_amount = Decimal("1.00")
        await session.commit()
    await session.rollback()
    with pytest.raises(Exception, match="order items are immutable"):
        await session.delete(orm_order)
        await session.commit()
    await session.rollback()


async def test_cart_mutation_first_blocks_and_rejects_confirmation(
    engine: AsyncEngine, session: AsyncSession
) -> None:
    user, cart, items, _ = await _owned_cart_with_items(session)
    user_id, cart_id = user.id, cart.id
    original_version = cart.version
    loop = asyncio.get_running_loop()
    mutator_pid: asyncio.Future[int] = loop.create_future()
    waiter_pid: asyncio.Future[int] = loop.create_future()
    release_cart_lock = asyncio.Event()

    async def mutate_cart() -> None:
        async with engine.connect() as connection, connection.begin():
            mutator_pid.set_result(await _backend_pid(connection))
            await connection.execute(
                text("SELECT 1 FROM public.carts WHERE id = :cart_id FOR UPDATE"),
                {"cart_id": cart_id},
            )
            await connection.execute(
                text("DELETE FROM public.cart_items WHERE cart_id = :cart_id"),
                {"cart_id": cart_id},
            )
            await release_cart_lock.wait()

    async def attempt_confirmation() -> None:
        async with session_scope(engine=engine) as active_session:
            waiter_pid.set_result(await _backend_pid(active_session))
            await issue_confirmation(active_session, user_id, cart_id, provider=PROVIDER)

    mutation_task = asyncio.create_task(mutate_cart())
    blocker = await asyncio.wait_for(mutator_pid, timeout=5)
    await _wait_for_granted_relation_lock(
        engine, blocker, "public.carts", ("ROW_EXCLUSIVE", "SHARE_ROW_EXCLUSIVE")
    )
    confirmation_task = asyncio.create_task(attempt_confirmation())
    waiter = await asyncio.wait_for(waiter_pid, timeout=5)
    wait_state = await _wait_for_lock_wait(
        engine, waiter, expected_blocker_pid=blocker
    )
    assert wait_state["wait_event_type"] == "Lock"
    assert wait_state["has_ungranted_lock"] is True
    assert not confirmation_task.done()

    release_cart_lock.set()
    await mutation_task
    with pytest.raises(EmptyCartError):
        await confirmation_task

    async with session_scope(engine=engine) as verify:
        cart_state = (
            await verify.execute(
                text("SELECT version, restaurant_id FROM public.carts WHERE id = :cart_id"),
                {"cart_id": cart_id},
            )
        ).one()
        assert cart_state.version == original_version + len(items)
        assert cart_state.restaurant_id is None
        assert await verify.scalar(
            text("SELECT count(*) FROM public.cart_items WHERE cart_id = :cart_id"),
            {"cart_id": cart_id},
        ) == 0
        assert await verify.scalar(
            text("SELECT count(*) FROM public.order_confirmations WHERE cart_id = :cart_id"),
            {"cart_id": cart_id},
        ) == 0


async def test_confirmation_first_blocks_and_serializes_cart_mutation(
    engine: AsyncEngine, session: AsyncSession
) -> None:
    user, cart, items, _ = await _owned_cart_with_items(session)
    user_id, cart_id = user.id, cart.id
    original_version = cart.version
    original_fingerprint = await _cart_fingerprint(session, cart_id)
    confirmation_id = uuid.uuid4()
    issued_token = issue_token(confirmation_id, provider=PROVIDER, ttl_seconds=120)
    loop = asyncio.get_running_loop()
    issuer_pid: asyncio.Future[int] = loop.create_future()
    waiter_pid: asyncio.Future[int] = loop.create_future()
    release_confirmation = asyncio.Event()

    async def issue_first() -> None:
        async with session_scope(engine=engine) as issuer:
            issuer_pid.set_result(await _backend_pid(issuer))
            await issuer.execute(
                text(
                    "SELECT public.issue_confirmation("
                    ":p_confirmation_id, :p_user_id, :p_cart_id, "
                    ":p_token_hash, :p_key_id, :p_expires_at)"
                ),
                {
                    "p_confirmation_id": confirmation_id,
                    "p_user_id": user_id,
                    "p_cart_id": cart_id,
                    "p_token_hash": issued_token.token_hash,
                    "p_key_id": issued_token.key_id,
                    "p_expires_at": issued_token.expires_at,
                },
            )
            await release_confirmation.wait()
            await issuer.commit()

    async def mutate_after() -> None:
        async with session_scope(engine=engine) as mutator:
            waiter_pid.set_result(await _backend_pid(mutator))
            await clear_cart(mutator, user_id, cart_id)

    issuer_task = asyncio.create_task(issue_first())
    blocker = await asyncio.wait_for(issuer_pid, timeout=5)
    await _wait_for_granted_relation_lock(engine, blocker, "public.carts", ("ROW_SHARE",))
    mutation_task = asyncio.create_task(mutate_after())
    waiter = await asyncio.wait_for(waiter_pid, timeout=5)
    wait_state = await _wait_for_lock_wait(engine, waiter, expected_blocker_pid=blocker)
    assert wait_state["wait_event_type"] == "Lock"
    assert wait_state["has_ungranted_lock"] is True
    assert not mutation_task.done()

    release_confirmation.set()
    await issuer_task
    await mutation_task

    async with session_scope(engine=engine) as verify:
        confirmation = (
            await verify.execute(
                text(
                    "SELECT cart_version, cart_fingerprint, restaurant_id, used_at, revoked_at "
                    "  FROM public.order_confirmations WHERE id = :confirmation_id"
                ),
                {"confirmation_id": confirmation_id},
            )
        ).one()
        assert (confirmation.cart_version, confirmation.cart_fingerprint) == (
            original_version,
            original_fingerprint,
        )
        assert confirmation.restaurant_id == "R001"
        assert confirmation.used_at is None and confirmation.revoked_at is None
        cart_state = (
            await verify.execute(
                text("SELECT version, restaurant_id FROM public.carts WHERE id = :cart_id"),
                {"cart_id": cart_id},
            )
        ).one()
        assert cart_state.version == original_version + len(items)
        assert cart_state.restaurant_id is None
        assert await verify.scalar(
            text("SELECT count(*) FROM public.cart_items WHERE cart_id = :cart_id"),
            {"cart_id": cart_id},
        ) == 0
        assert await verify.scalar(text("SELECT count(*) FROM public.orders")) == 0

    with pytest.raises(ConfirmationInvalidError):
        await redeem_confirmation(session, issued_token.raw_token, user_id, provider=PROVIDER)
