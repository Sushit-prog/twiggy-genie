from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from twiggy_genie.commerce.lifecycle_service import LIFECYCLE_ORDER, advance_order_lifecycle

logger = logging.getLogger(__name__)

_PENDING_ORDERS_SQL = text(
    "SELECT o.id AS order_id, o.user_id AS user_id, e.status AS status "
    "FROM public.orders o "
    "JOIN LATERAL ("
    "    SELECT l.status FROM public.order_lifecycle_events l "
    "     WHERE l.order_id = o.id "
    "     ORDER BY l.step DESC "
    "     LIMIT 1"
    ") e ON true "
    "WHERE o.status = 'confirmed' AND e.status <> 'DELIVERED' "
    "ORDER BY o.confirmed_at"
)


async def simulate_one_step(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        rows = (await session.execute(_PENDING_ORDERS_SQL)).mappings().all()
    advanced = 0
    for row in rows:
        current = str(row["status"])
        try:
            next_index = LIFECYCLE_ORDER.index(current) + 1
        except ValueError:
            continue
        if next_index >= len(LIFECYCLE_ORDER):
            continue
        target = LIFECYCLE_ORDER[next_index]
        try:
            async with factory() as session:
                await advance_order_lifecycle(
                    session,
                    uuid.UUID(str(row["user_id"])),
                    uuid.UUID(str(row["order_id"])),
                    target,
                )
            advanced += 1
        except Exception:
            logger.exception("order simulator failed to advance order %s", row["order_id"])
    return advanced


async def run_order_simulator(
    factory: async_sessionmaker[AsyncSession],
    step_seconds: float,
    stop_event: asyncio.Event | None = None,
) -> None:
    stop = stop_event if stop_event is not None else asyncio.Event()
    while not stop.is_set():
        with contextlib.suppress(Exception):
            await simulate_one_step(factory)
        try:
            await asyncio.wait_for(stop.wait(), timeout=step_seconds)
        except TimeoutError:
            continue
