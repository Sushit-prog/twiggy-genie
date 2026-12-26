from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tests.test_commerce_api import _catalog_dishes, _headers, _pick_dish, _provision

from twiggy_genie.commerce import lifecycle_service
from twiggy_genie.services.errors import (
    OrderAlreadyCancelledError,
    OrderNotFoundError,
    P2ServiceError,
)

pytestmark = pytest.mark.integration


async def _place_order(
    client: httpx.AsyncClient, seeded: Any, headers: dict[str, str]
) -> uuid.UUID:
    dishes = await _catalog_dishes(seeded)
    dish = _pick_dish(dishes, veg_type="veg")
    added = await client.post(
        "/api/cart/items", json={"dish_id": dish["id"], "quantity": 1}, headers=headers
    )
    assert added.status_code == 200
    confirmed = await client.post("/api/orders/confirm", json={}, headers=headers)
    assert confirmed.status_code == 200
    placed = await client.post(
        "/api/orders",
        json={
            "confirmation_id": confirmed.json()["confirmation_id"],
            "confirmation_token": confirmed.json()["confirmation_token"],
        },
        headers=headers,
    )
    assert placed.status_code == 201, placed.text
    return uuid.UUID(placed.json()["order_id"])


async def test_lifecycle_events_and_strict_transition_order(
    client: httpx.AsyncClient,
    seeded: Any,
    app_session: Any,
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    user_id = uuid.UUID(str(provisioned["user_id"]))
    order_id = await _place_order(client, seeded, headers)

    events = await lifecycle_service.list_lifecycle_events(app_session, user_id, order_id)
    assert [(e["step"], e["status"]) for e in events] == [(1, "PLACED")]
    assert events[0]["created_at"] is not None

    with pytest.raises(P2ServiceError, match="invalid lifecycle transition"):
        await lifecycle_service.advance_order_lifecycle(
            app_session, user_id, order_id, "OUT_FOR_DELIVERY"
        )

    for step, expected in enumerate(
        ("ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"), start=2
    ):
        result = await lifecycle_service.advance_order_lifecycle(
            app_session, user_id, order_id, expected
        )
        assert result["lifecycle_status"] == expected
        assert result["lifecycle_step"] == step
        events = await lifecycle_service.list_lifecycle_events(app_session, user_id, order_id)
        assert [e["status"] for e in events] == list(lifecycle_service.LIFECYCLE_ORDER[:step])

    with pytest.raises(P2ServiceError, match="invalid lifecycle transition"):
        await lifecycle_service.advance_order_lifecycle(
            app_session, user_id, order_id, "DELIVERED"
        )


async def test_cancellation_allowed_only_from_placed_or_accepted(
    client: httpx.AsyncClient,
    seeded: Any,
    app_session: Any,
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    user_id = uuid.UUID(str(provisioned["user_id"]))

    from_placed = await _place_order(client, seeded, headers)
    cancelled = await lifecycle_service.cancel_order_before_preparing(
        app_session, user_id, from_placed
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["lifecycle_status"] == "PLACED"
    with pytest.raises(P2ServiceError):
        await lifecycle_service.advance_order_lifecycle(
            app_session, user_id, from_placed, "ACCEPTED"
        )

    await client.delete("/api/cart", headers=headers)
    from_accepted = await _place_order(client, seeded, headers)
    await lifecycle_service.advance_order_lifecycle(
        app_session, user_id, from_accepted, "ACCEPTED"
    )
    cancelled = await lifecycle_service.cancel_order_before_preparing(
        app_session, user_id, from_accepted
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["lifecycle_status"] == "ACCEPTED"

    await client.delete("/api/cart", headers=headers)
    from_preparing = await _place_order(client, seeded, headers)
    await lifecycle_service.advance_order_lifecycle(
        app_session, user_id, from_preparing, "ACCEPTED"
    )
    await lifecycle_service.advance_order_lifecycle(
        app_session, user_id, from_preparing, "PREPARING"
    )
    with pytest.raises(OrderAlreadyCancelledError):
        await lifecycle_service.cancel_order_before_preparing(
            app_session, user_id, from_preparing
        )
    events = await lifecycle_service.list_lifecycle_events(app_session, user_id, from_preparing)
    assert [e["status"] for e in events] == ["PLACED", "ACCEPTED", "PREPARING"]


async def test_lifecycle_isolation_and_direct_event_writes_denied(
    client: httpx.AsyncClient,
    seeded: Any,
    app_session: Any,
    session: Any,
) -> None:
    owner = await _provision(client, diet="veg")
    other = await _provision(client, diet="nonveg")
    owner_id = uuid.UUID(str(owner["user_id"]))
    other_id = uuid.UUID(str(other["user_id"]))
    order_id = await _place_order(client, seeded, _headers(owner))

    missing = await client.get(f"/api/orders/{order_id}", headers=_headers(other))
    assert missing.status_code == 404
    with pytest.raises(OrderNotFoundError):
        await lifecycle_service.advance_order_lifecycle(
            app_session, other_id, order_id, "ACCEPTED"
        )
    with pytest.raises(OrderNotFoundError):
        await lifecycle_service.cancel_order_before_preparing(app_session, other_id, order_id)

    with pytest.raises(DBAPIError, match="permission denied"):
        await app_session.execute(
            text(
                "INSERT INTO public.order_lifecycle_events "
                "(id, order_id, user_id, step, status) "
                "VALUES (gen_random_uuid(), :order_id, :user_id, 9, 'DELIVERED')"
            ),
            {"order_id": order_id, "user_id": owner_id},
        )
    await app_session.rollback()

    with pytest.raises(DBAPIError, match="permission denied"):
        await app_session.execute(
            text("DELETE FROM public.order_lifecycle_events WHERE order_id = :order_id"),
            {"order_id": order_id},
        )
    await app_session.rollback()

    with pytest.raises(DBAPIError, match="permission denied"):
        await app_session.execute(
            text("UPDATE public.user_profiles SET budget = 999 WHERE user_id = :user_id"),
            {"user_id": owner_id},
        )
    await app_session.rollback()

    with pytest.raises(DBAPIError, match="user profile is immutable"):
        await session.execute(
            text("UPDATE public.user_profiles SET budget = 999 WHERE user_id = :user_id"),
            {"user_id": owner_id},
        )
    await session.rollback()


async def test_concurrent_advance_and_cancel_race(
    client: httpx.AsyncClient, seeded: Any, app_session: Any
) -> None:
    provisioned = await _provision(client, diet="veg")
    headers = _headers(provisioned)
    user_id = uuid.UUID(str(provisioned["user_id"]))
    order_id = await _place_order(client, seeded, headers)
    accepted = await client.post(
        f"/api/orders/{order_id}/advance", json={"status": "ACCEPTED"}, headers=headers
    )
    assert accepted.status_code == 200

    advance_task = client.post(
        f"/api/orders/{order_id}/advance", json={"status": "PREPARING"}, headers=headers
    )
    cancel_task = client.post(f"/api/orders/{order_id}/cancel", headers=headers)
    advance_response, cancel_response = await asyncio.gather(advance_task, cancel_task)
    statuses = {advance_response.status_code, cancel_response.status_code}
    assert statuses == {200, 409}

    events = await lifecycle_service.list_lifecycle_events(app_session, user_id, order_id)
    event_statuses = [event["status"] for event in events]
    assert len(set(event["step"] for event in events)) == len(events)
    assert len(set(event_statuses)) == len(event_statuses)
    final = await client.get(f"/api/orders/{order_id}", headers=headers)
    assert final.status_code == 200
    if advance_response.status_code == 200:
        assert event_statuses == ["PLACED", "ACCEPTED", "PREPARING"]
        assert final.json()["status"] == "confirmed"
        assert cancel_response.json()["code"] == "order_not_cancellable"
    else:
        assert event_statuses == ["PLACED", "ACCEPTED"]
        assert final.json()["status"] == "cancelled"
        assert advance_response.json()["code"] == "invalid_lifecycle_transition"
