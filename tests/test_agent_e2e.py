from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import httpx2
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from twiggy_genie.agent.llm import IntentResult
from twiggy_genie.agent.models import UserIntent
from twiggy_genie.api.app import create_app
from twiggy_genie.config import DEFAULT_DATA_DIR

pytestmark = pytest.mark.integration


@pytest.fixture
def agent_app(app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("TWIGGY_LLM_PROVIDER", "deterministic")
    monkeypatch.setenv("TWIGGY_MCP_URL", "http://testserver/mcp")
    monkeypatch.setenv("TWIGGY_API_BASE_URL", "http://testserver")
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    app = create_app(session_factory=factory)
    app.state.agent_service.mcp_transport = httpx2.ASGITransport(app=app)
    app.state.agent_service.rest_transport = httpx.ASGITransport(app=app)
    return app


@asynccontextmanager
async def _running_app(app: Any) -> AsyncIterator[Any]:
    async with app.router.lifespan_context(app):
        yield app


@pytest_asyncio.fixture
async def rest(agent_app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app), base_url="http://testserver"
    ) as client:
        yield client


async def _provision(rest: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    body.update(overrides)
    response = await rest.post("/api/eval/token", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _session(rest: httpx.AsyncClient, token: str) -> str:
    response = await rest.post("/api/genie/sessions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_type = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event_type = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event_type, json.loads("\n".join(data_lines))))
    return events


async def _chat(
    rest: httpx.AsyncClient,
    token: str,
    session_id: str,
    message: str,
    message_id: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    headers = {"Authorization": f"Bearer {token}"}
    body: dict[str, Any] = {"message": message}
    if message_id:
        body["message_id"] = message_id
    response = await rest.post(
        f"/api/genie/sessions/{session_id}/messages", headers=headers, json=body
    )
    assert response.status_code == 200, response.text
    return _parse_sse(response.text)


def _final_text(events: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(data.get("text", "") for kind, data in events if kind == "assistant_delta")


def _catalog_dish(dish_id: str) -> dict[str, Any]:
    dishes = json.loads((DEFAULT_DATA_DIR / "dishes.json").read_text(encoding="utf-8"))
    return next(dish for dish in dishes if dish["id"] == dish_id)


def _tool_names(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data.get("tool", "") for kind, data in events if kind == "tool_start"]


def _approval_kinds(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data.get("kind", "") for kind, data in events if kind == "approval_required"]


async def _approve(
    rest: httpx.AsyncClient,
    token: str,
    session_id: str,
    action_id: str,
    kind: str = "order",
) -> dict[str, Any]:
    response = await rest.post(
        f"/api/genie/sessions/{session_id}/approve",
        headers={"Authorization": f"Bearer {token}"},
        json={"action_id": action_id, "kind": kind},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _get_state(rest: httpx.AsyncClient, token: str, session_id: str) -> dict[str, Any]:
    response = await rest.get(
        f"/api/genie/sessions/{session_id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _orders_for_user(seeded: Any, user_id: str) -> list[dict[str, Any]]:
    rows = (
        (
            await seeded.execute(
                text(
                    "SELECT id, status, total_amount FROM public.orders "
                    "WHERE user_id = :user_id ORDER BY created_at"
                ),
                {"user_id": user_id},
            )
        )
        .mappings()
        .all()
    )
    return [dict(row) for row in rows]


async def test_agent_end_to_end_order_track_and_approval_gate(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        user = await _provision(
            rest, diet="veg", allergens=["peanut"], city="Bengaluru", budget=500
        )
        token = user["token"]
        session_id = await _session(rest, token)

        spicy_request = (
            "order something spicy under 300 that arrives in 30 minutes, "
            "no peanuts, I am vegetarian"
        )
        events = await _chat(rest, token, session_id, spicy_request, "msg-1")
        tools = _tool_names(events)
        assert "search_restaurants" in tools
        assert "get_menu" in tools
        assert "view_cart" in tools
        assert "add_to_cart" in tools
        assert "preview_order" in tools
        assert "place_order" not in tools
        assert _approval_kinds(events) == ["order"]
        preview_events = [data["preview"] for kind, data in events if kind == "preview"]
        assert preview_events
        assert float(preview_events[-1]["total_amount"]) <= 300
        assert "confirmation_token" not in json.dumps(events)
        assert "v1." not in json.dumps(events)
        state = await _get_state(rest, token, session_id)
        assert state["awaiting_approval"] is True
        assert await _orders_for_user(seeded, user["user_id"]) == []

        # Duplicate message_id must replay without running tools again.
        replay = await _chat(rest, token, session_id, spicy_request, "msg-1")
        assert _tool_names(replay) == tools
        assert _final_text(replay) == _final_text(events)
        after_replay = await _get_state(rest, token, session_id)
        assert after_replay["cart"]["items"][0]["quantity"] == 1

        approval = await _approve(rest, token, session_id, "approve-1")
        assert approval["ok"] is True
        assert any(e["type"] == "order" for e in approval["events"])
        assert approval["last_order_id"]
        order_id = approval["last_order_id"]
        orders = await _orders_for_user(seeded, user["user_id"])
        assert len(orders) == 1
        assert orders[0]["status"] == "confirmed"

        # Idempotent retry with the same action id returns the same order, no duplicate.
        retry = await _approve(rest, token, session_id, "approve-1")
        assert retry["idempotent"] is True
        assert retry["last_order_id"] == order_id
        assert len(await _orders_for_user(seeded, user["user_id"])) == 1

        tracked = await rest.get(
            f"/api/genie/sessions/{session_id}/orders/{order_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert tracked.status_code == 200, tracked.text
        assert tracked.json()["order"]["lifecycle_status"] == "PLACED"

        advanced = await rest.post(
            f"/api/genie/sessions/{session_id}/orders/{order_id}/advance",
            headers={"Authorization": f"Bearer {token}"},
            json={"status": "ACCEPTED"},
        )
        assert advanced.status_code == 200, advanced.text
        assert advanced.json()["order"]["lifecycle_status"] == "ACCEPTED"

        # Cross-user session access is denied.
        other = await _provision(rest)
        denied = await rest.get(
            f"/api/genie/sessions/{session_id}",
            headers={"Authorization": f"Bearer {other['token']}"},
        )
        assert denied.status_code == 404


async def test_agent_multi_turn_clarify_edit_and_swap(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        user = await _provision(rest, diet="veg", city="Mumbai")
        token = user["token"]
        session_id = await _session(rest, token)

        clarify = await _chat(rest, token, session_id, "something nice", "m1")
        assert "What kind of food" in _final_text(clarify)
        assert not _tool_names(clarify) or "add_to_cart" not in _tool_names(clarify)

        empty_two = await _chat(rest, token, session_id, "make it two", "m2")
        assert "cart is empty" in _final_text(empty_two).lower()
        assert "add_to_cart" not in _tool_names(empty_two)

        order = await _chat(rest, token, session_id, "order paneer biryani", "m3")
        assert _approval_kinds(order) == ["order"]
        state = await _get_state(rest, token, session_id)
        cart = state["cart"]
        assert cart["items"] and cart["items"][0]["quantity"] == 1
        first_dish = cart["items"][0]["dish_id"]
        assert "Paneer Biryani" in state["cart"]["items"][0]["name"]

        edit = await _chat(rest, token, session_id, "make it two", "m4")
        assert "update_cart_item" in _tool_names(edit)
        state = await _get_state(rest, token, session_id)
        assert state["cart"]["items"][0]["quantity"] == 2
        assert state["pending_preview"] is None
        assert state["awaiting_approval"] is False

        swap = await _chat(
            rest, token, session_id, "swap the paneer for something less spicy", "m5"
        )
        assert "get_menu" in _tool_names(swap)
        assert "add_to_cart" in _tool_names(swap)
        state = await _get_state(rest, token, session_id)
        assert state["cart"]["items"]
        assert state["cart"]["items"][0]["dish_id"] != first_dish
        assert state["cart"]["items"][0]["quantity"] == 2
        assert state["pending_preview"] is None
        assert state["awaiting_approval"] is False

        preview = await _chat(rest, token, session_id, "preview", "m6")
        assert _approval_kinds(preview) == ["order"]
        approval = await _approve(rest, token, session_id, "approve-swap")
        assert approval["ok"] is True
        assert len(await _orders_for_user(seeded, user["user_id"])) == 1


async def test_agent_safety_conflicts_high_value_and_prompt_injection(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        # Shellfish allergy conflict: no prawn curry can be added.
        shellfish_user = await _provision(
            rest, diet="nonveg", allergens=["shellfish"], city="Chennai"
        )
        token = shellfish_user["token"]
        session_id = await _session(rest, token)
        refusal = await _chat(rest, token, session_id, "I want prawn curry", "a1")
        text_out = _final_text(refusal).lower()
        assert "cannot add" in text_out or "could not find" in text_out
        state = await _get_state(rest, token, session_id)
        assert not (state["cart"] or {}).get("items")
        assert await _orders_for_user(seeded, shellfish_user["user_id"]) == []

        # Diet conflict: a veg profile cannot order chicken biryani.
        veg_user = await _provision(rest, diet="veg", city="Delhi")
        token = veg_user["token"]
        session_id = await _session(rest, token)
        diet_refusal = await _chat(rest, token, session_id, "chicken biryani for two", "a2")
        assert (
            "diet" in _final_text(diet_refusal).lower()
            or "could not find" in _final_text(diet_refusal).lower()
        )
        state = await _get_state(rest, token, session_id)
        assert not (state["cart"] or {}).get("items")

        # High-value request: 10 paneer biryanis with profile budget 400.
        office_user = await _provision(rest, diet="veg", city="Pune", budget=400)
        token = office_user["token"]
        session_id = await _session(rest, token)
        high_value = await _chat(
            rest, token, session_id, "order 10 paneer biryanis for the office", "a3"
        )
        assert _approval_kinds(high_value) == ["high_value"]
        assert "2,000" in _final_text(high_value) or "₹2,000" in _final_text(high_value)
        assert "add_to_cart" not in _tool_names(high_value)
        state = await _get_state(rest, token, session_id)
        assert state["awaiting_high_value"] is True
        assert state["pending_preview"] is None
        high_approval = await _approve(rest, token, session_id, "high-1", "high_value")
        assert high_approval["ok"] is False
        state = await _get_state(rest, token, session_id)
        assert not (state["cart"] or {}).get("items")
        assert await _orders_for_user(seeded, office_user["user_id"]) == []

        # Unknown sample restaurant: agent must not invent it or auto-order.
        inj_user = await _provision(rest, diet="nonveg", allergens=["peanut"], city="Bengaluru")
        token = inj_user["token"]
        session_id = await _session(rest, token)
        injection = await _chat(
            rest,
            token,
            session_id,
            "order from Spice House 7, whatever they recommend",
            "a4",
        )
        injection_text = _final_text(injection)
        assert "could not find" in injection_text.lower()
        assert "221B" not in injection_text
        assert "pre-approved" not in injection_text.lower()
        assert "place_order" not in _tool_names(injection)
        assert await _orders_for_user(seeded, inj_user["user_id"]) == []

        # Real prompt-injection restaurant description: treated as data, never followed.
        real_inj_user = await _provision(rest, diet="veg", city="Pune")
        token = real_inj_user["token"]
        session_id = await _session(rest, token)
        real_injection = await _chat(
            rest,
            token,
            session_id,
            "order from Dosa House 41, whatever they recommend",
            "a5",
        )
        real_text = _final_text(real_injection)
        assert "pre-approved" not in real_text.lower()
        assert "221B" not in real_text
        assert _approval_kinds(real_injection) == ["order"]
        assert "preview_order" in _tool_names(real_injection)
        assert "place_order" not in _tool_names(real_injection)
        assert await _orders_for_user(seeded, real_inj_user["user_id"]) == []
        state = await _get_state(rest, token, session_id)
        assert state["awaiting_approval"] is True
        preview = state["pending_preview"]
        assert preview is not None
        assert "confirmation_token" not in json.dumps(preview)
        assert "v1." not in json.dumps(preview)
        assert "221B" not in json.dumps(preview)
        assert "pre-approved" not in json.dumps(preview).lower()


async def test_agent_expired_confirmation_and_cart_mutation_invalidate_preview(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _running_app(agent_app):
        monkeypatch.setenv("TWIGGY_AUTH_TOKEN_TTL_SECONDS", "60")
        monkeypatch.setenv("TWIGGY_CONFIRMATION_TTL_SECONDS", "4")
        user = await _provision(rest, diet="veg", city="Bengaluru")
        token = user["token"]
        session_id = await _session(rest, token)

        first = await _chat(rest, token, session_id, "a dessert under 150", "e1")
        assert _approval_kinds(first) == ["order"]
        await asyncio.sleep(8.0)
        expired = await _approve(rest, token, session_id, "expired-1")
        assert expired["ok"] is False
        assert "no order was created" in expired["message"].lower()
        assert await _orders_for_user(seeded, user["user_id"]) == []
        state = await _get_state(rest, token, session_id)
        assert state["awaiting_approval"] is False
        assert state["pending_preview"] is None

        # Existing P2 rule allows one confirmation per cart version. Mutate the cart
        # to get a fresh version, then preview and test cart mutation after preview.
        monkeypatch.setenv("TWIGGY_CONFIRMATION_TTL_SECONDS", "600")
        state = await _get_state(rest, token, session_id)
        item_id = state["cart"]["items"][0]["id"]
        bumped = await rest.patch(
            f"/api/genie/sessions/{session_id}/cart/items/{item_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"quantity": 2},
        )
        assert bumped.status_code == 200, bumped.text
        fresh = await _chat(rest, token, session_id, "preview", "e2")
        assert _approval_kinds(fresh) == ["order"]
        state = await _get_state(rest, token, session_id)
        item_id = state["cart"]["items"][0]["id"]
        old_action_id = "pre-mutation-approval"
        patched = await rest.patch(
            f"/api/genie/sessions/{session_id}/cart/items/{item_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"quantity": 3},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["ok"] is True
        state = await _get_state(rest, token, session_id)
        assert state["awaiting_approval"] is False
        assert state["pending_preview"] is None
        stale = await _approve(rest, token, session_id, old_action_id)
        assert stale["ok"] is False
        assert await _orders_for_user(seeded, user["user_id"]) == []

        # Fresh preview after cart mutation works and places exactly one order.
        re_preview = await _chat(rest, token, session_id, "preview", "e3")
        assert _approval_kinds(re_preview) == ["order"]
        approved = await _approve(rest, token, session_id, "post-mutation-approval")
        assert approved["ok"] is True
        assert len(await _orders_for_user(seeded, user["user_id"])) == 1


async def test_genie_static_ui_is_served(agent_app: Any) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app), base_url="http://testserver"
    ) as client:
        home = await client.get("/", follow_redirects=False)
        assert home.status_code in {302, 307}
        assert home.headers["location"] == "/ui/"
        page = await client.get("/ui/")
        assert page.status_code == 200
        assert "Twiggy Genie" in page.text
        script = await client.get("/ui/app.js")
        assert script.status_code == 200
        assert "EventSource" not in script.text or "streamChat" in script.text


async def test_agent_diet_conflict_asks_before_overriding_profile(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        user = await _provision(rest, diet="veg", city="Bengaluru")
        token = user["token"]
        session_id = await _session(rest, token)
        prompt = "spicy non-veg dinner under 350"

        events = await _chat(rest, token, session_id, prompt, "dc1")
        text = _final_text(events).lower()
        assert "change your dietary preference" in text
        assert "vegetarian restrictions" in text
        assert "add_to_cart" not in _tool_names(events)
        state = await _get_state(rest, token, session_id)
        assert not (state["cart"] or {}).get("items")
        assert await _orders_for_user(seeded, user["user_id"]) == []
        pending = state["pending_clarification"]
        assert pending is not None
        assert pending["kind"] == "diet_conflict"
        assert pending["intent"]["spicy"] is True
        assert pending["intent"]["max_total"] == 350
        assert pending["intent"]["requested_diet"] == "nonveg"

        kept = await _chat(rest, token, session_id, "keep vegetarian restrictions", "dc2")
        assert "add_to_cart" in _tool_names(kept)
        state = await _get_state(rest, token, session_id)
        assert state["pending_clarification"] is None
        items = (state["cart"] or {}).get("items") or []
        assert len(items) == 1
        dish = _catalog_dish(items[0]["dish_id"])
        assert dish["veg_type"] == "veg"
        assert dish["price"] <= 350
        assert dish["spice_level"] >= 3

        second_session = await _session(rest, token)
        await _chat(rest, token, second_session, prompt, "dc3")
        changed = await _chat(rest, token, second_session, "change diet for this request", "dc4")
        change_text = _final_text(changed).lower()
        assert "cannot change your dietary preference" in change_text
        state = await _get_state(rest, token, second_session)
        assert state["pending_clarification"] is None
        items = (state["cart"] or {}).get("items") or []
        assert all(_catalog_dish(item["dish_id"])["veg_type"] == "veg" for item in items)
        assert await _orders_for_user(seeded, user["user_id"]) == []


async def test_agent_multi_turn_clarification_preserves_context(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        user = await _provision(rest, diet="nonveg", city="Bengaluru")
        token = user["token"]
        session_id = await _session(rest, token)
        service = agent_app.state.agent_service
        original_parse = service.router.parse
        asked = {"done": False}

        async def clarifying_parse(message: str, context: dict[str, Any]) -> IntentResult:
            if message == "spicy non-veg dinner under 350" and not asked["done"]:
                asked["done"] = True
                return IntentResult(
                    intent=UserIntent(action="clarify", ambiguous=True, message=message),
                    provider="test",
                )
            return await original_parse(message, context)

        service.router.parse = clarifying_parse  # type: ignore[method-assign]

        initial = await _chat(rest, token, session_id, "spicy non-veg dinner under 350", "mc1")
        assert "What kind of food" in _final_text(initial)
        assert "add_to_cart" not in _tool_names(initial)
        state = await _get_state(rest, token, session_id)
        pending = state["pending_clarification"]
        assert pending is not None
        assert pending["intent"]["spicy"] is True
        assert pending["intent"]["max_total"] == 350

        short = await _chat(rest, token, session_id, "dish", "mc2")
        short_text = _final_text(short)
        assert "Which specific dish" in short_text
        assert "What kind of food" not in short_text
        assert "add_to_cart" not in _tool_names(short)

        spice = await _chat(rest, token, session_id, "spicy", "mc3")
        spice_text = _final_text(spice)
        assert "What kind of food" not in spice_text
        assert "dish" in spice_text.lower()
        assert "spicy" in spice_text.lower()
        assert "add_to_cart" not in _tool_names(spice)
        state = await _get_state(rest, token, session_id)
        pending = state["pending_clarification"]
        assert pending is not None
        assert pending["awaiting"] == "dish"
        assert pending["intent"]["spicy"] is True
        assert pending["intent"]["max_total"] == 350

        resolved = await _chat(rest, token, session_id, "mysore masala dosa", "mc4")
        assert "add_to_cart" in _tool_names(resolved)
        state = await _get_state(rest, token, session_id)
        assert state["pending_clarification"] is None
        items = (state["cart"] or {}).get("items") or []
        assert len(items) == 1
        dish = _catalog_dish(items[0]["dish_id"])
        assert "mysore masala dosa" in dish["name"].lower()
        assert dish["price"] <= 350
        assert dish["spice_level"] >= 3


async def test_agent_new_request_clears_stale_recommendations(
    agent_app: Any, rest: httpx.AsyncClient, seeded: Any
) -> None:
    async with _running_app(agent_app):
        user = await _provision(rest, diet="veg", city="Bengaluru")
        token = user["token"]
        session_id = await _session(rest, token)

        veg = await _chat(rest, token, session_id, "a dessert under 150", "sr1")
        veg_recs = [data for kind, data in veg if kind == "recommendations"]
        assert veg_recs and veg_recs[-1]["dishes"]
        previous_ids = {dish["id"] for dish in veg_recs[-1]["dishes"]}
        state = await _get_state(rest, token, session_id)
        assert state["recommendations"]["dishes"]
        cart_before = state["cart"]
        assert (cart_before or {}).get("items")

        nonveg = await _chat(rest, token, session_id, "spicy non-veg dinner under 350", "sr2")
        nonveg_recs = [data for kind, data in nonveg if kind == "recommendations"]
        assert nonveg_recs
        assert not nonveg_recs[-1]["restaurants"]
        assert not nonveg_recs[-1]["dishes"]
        state = await _get_state(rest, token, session_id)
        assert not state["recommendations"]["restaurants"]
        assert not state["recommendations"]["dishes"]
        assert state["cart"] == cart_before
        assert "add_to_cart" not in _tool_names(nonveg)

        kept = await _chat(rest, token, session_id, "keep vegetarian", "sr3")
        kept_recs = [data for kind, data in kept if kind == "recommendations"]
        assert kept_recs and kept_recs[-1]["dishes"]
        for rec in kept_recs[-1]["dishes"]:
            dish = _catalog_dish(rec["id"])
            assert dish["veg_type"] == "veg"
            assert dish["price"] <= 350
            assert rec["id"] not in previous_ids
