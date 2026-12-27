from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tests.test_commerce_lifecycle import _place_order

from twiggy_genie.api.app import create_app
from twiggy_genie.commerce import simulator
from twiggy_genie.commerce.lifecycle_service import list_lifecycle_events

pytestmark = pytest.mark.integration


async def _statuses(session: Any, user_id: uuid.UUID, order_id: uuid.UUID) -> list[str]:
    events = await list_lifecycle_events(session, user_id, order_id)
    return [str(event["status"]) for event in events]


async def test_simulator_one_step_advances_and_skips_cancelled(
    client: httpx.AsyncClient,
    seeded: Any,
    app_engine: AsyncEngine,
    app_session: Any,
) -> None:
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    provisioned = (
        await client.post(
            "/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"}
        )
    ).json()
    headers = {"Authorization": f"Bearer {provisioned['token']}"}
    user_id = uuid.UUID(provisioned["user_id"])
    active_id = await _place_order(client, seeded, headers)
    cancelled_id = await _place_order(client, seeded, headers)
    cancelled = await client.post(f"/api/orders/{cancelled_id}/cancel", headers=headers)
    assert cancelled.status_code == 200

    assert await simulator.simulate_one_step(factory) == 1
    assert await _statuses(app_session, user_id, active_id) == ["PLACED", "ACCEPTED"]
    assert await _statuses(app_session, user_id, cancelled_id) == ["PLACED"]

    for _ in range(3):
        assert await simulator.simulate_one_step(factory) == 1
    assert await _statuses(app_session, user_id, active_id) == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    assert await _statuses(app_session, user_id, cancelled_id) == ["PLACED"]
    assert await simulator.simulate_one_step(factory) == 0


async def test_simulator_survives_errors_and_resumes_after_restart(
    client: httpx.AsyncClient,
    seeded: Any,
    app_engine: AsyncEngine,
    app_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    provisioned = (
        await client.post(
            "/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Bengaluru"}
        )
    ).json()
    headers = {"Authorization": f"Bearer {provisioned['token']}"}
    user_id = uuid.UUID(provisioned["user_id"])
    order_id = await _place_order(client, seeded, headers)

    original = simulator.advance_order_lifecycle

    async def failing_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("transient simulator failure")

    monkeypatch.setattr(simulator, "advance_order_lifecycle", failing_once)
    assert await simulator.simulate_one_step(factory) == 0
    assert await _statuses(app_session, user_id, order_id) == ["PLACED"]

    monkeypatch.setattr(simulator, "advance_order_lifecycle", original)
    restarted_factory = async_sessionmaker(app_engine, expire_on_commit=False)
    assert await simulator.simulate_one_step(restarted_factory) == 1
    assert await _statuses(app_session, user_id, order_id) == ["PLACED", "ACCEPTED"]


async def test_simulator_runs_in_lifespan_and_stops_cleanly(
    app_engine: AsyncEngine,
    seeded: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TWIGGY_SIM_STEP_SECONDS", "0.05")
    monkeypatch.setenv("TWIGGY_AUTH_TOKEN_TTL_SECONDS", "60")
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    application = create_app(session_factory=factory)

    def sim_tasks() -> list[asyncio.Task[Any]]:
        return [
            task for task in asyncio.all_tasks() if "run_order_simulator" in repr(task.get_coro())
        ]

    async with application.router.lifespan_context(application):
        assert sim_tasks()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://testserver"
        ) as http_client:
            provisioned = (
                await http_client.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru"},
                )
            ).json()
            headers = {"Authorization": f"Bearer {provisioned['token']}"}
            user_id = uuid.UUID(provisioned["user_id"])
            order_id = await _place_order(http_client, seeded, headers)

            async with factory() as session:
                async def reached_delivered() -> bool:
                    return await _statuses(session, user_id, order_id) == [
                        "PLACED",
                        "ACCEPTED",
                        "PREPARING",
                        "OUT_FOR_DELIVERY",
                        "DELIVERED",
                    ]

                await asyncio.wait_for(_poll(reached_delivered), timeout=5.0)

    assert not sim_tasks()


async def _poll(predicate: Any) -> None:
    while True:
        if await predicate():
            return
        await asyncio.sleep(0.02)
