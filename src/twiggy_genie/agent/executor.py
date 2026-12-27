from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Protocol

from twiggy_genie.agent.config import AgentConfig
from twiggy_genie.agent.intents import parse_intent
from twiggy_genie.agent.llm import IntentRouter
from twiggy_genie.agent.mcp_client import MCPConnectionError, MCPToolClient, ToolCallOutcome
from twiggy_genie.agent.models import IntentResult, UserIntent
from twiggy_genie.agent.rest_client import RestClient, RestOutcome
from twiggy_genie.agent.safety import (
    budget_exceeded,
    dish_allowed,
    money,
    requested_allergen_conflicts,
    requested_diet_conflicts,
    sanitize_cart,
    sanitize_preview,
    sanitize_tool_arguments,
)
from twiggy_genie.agent.store import ConversationState, ConversationStore, TurnJob
from twiggy_genie.commerce.profile import EvalProfile

REST_TRACE_TOOLS = {
    "update_cart_item": "PATCH /api/cart/items/{id}",
    "remove_cart_item": "DELETE /api/cart/items/{id}",
    "clear_cart": "DELETE /api/cart",
    "advance_order": "POST /api/orders/{id}/advance",
}


class EventSink(Protocol):
    async def emit(self, event: dict[str, Any]) -> None: ...


class JobSink:
    def __init__(self, job: TurnJob) -> None:
        self.job = job

    async def emit(self, event: dict[str, Any]) -> None:
        await self.job.emit(event)


class ListSink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)


def _event(event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"type": event_type, "data": data}


def _public_restaurant(restaurant: dict[str, Any]) -> dict[str, Any]:
    return {
        key: restaurant.get(key)
        for key in (
            "id",
            "name",
            "city",
            "cuisine",
            "rating",
            "open_hours",
            "is_open",
            "price_band",
            "eta_minutes",
        )
    }


def _public_dish(dish: dict[str, Any]) -> dict[str, Any]:
    return {
        key: dish.get(key)
        for key in (
            "id",
            "restaurant_id",
            "name",
            "veg_type",
            "jain_friendly",
            "spice_level",
            "allergens",
            "price",
            "prep_minutes",
            "rating",
            "eta_minutes",
        )
    }


def _tokens(text: str | None) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t]


def _token_in_name(token: str, name: str) -> bool:
    if token in name:
        return True
    return bool(len(token) > 3 and token.endswith("s") and token[:-1] in name)


def _name_matches(name: str, query: str | None) -> bool:
    if not query:
        return False
    tokens = _tokens(query)
    if not tokens:
        return False
    lowered = name.lower()
    return all(_token_in_name(token, lowered) for token in tokens)


def _restaurant_matches(name: str, query: str | None) -> bool:
    if not query:
        return False
    q = re.sub(r"[^a-z0-9]+", " ", query.lower()).strip()
    n = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return bool(q and (q in n or n in q))


def _format_money(value: Any) -> str:
    try:
        return f"₹{money(value):.2f}"
    except Exception:
        return f"₹{value}"


def _items_text(items: list[dict[str, Any]]) -> str:
    lines = []
    for item in items:
        name = item.get("name") or item.get("name_snapshot") or item.get("dish_id")
        qty = item.get("quantity", 1)
        line = item.get("line_total")
        lines.append(f"{name} x {qty} ({_format_money(line)})")
    return "; ".join(lines)


def _error_message(outcome: ToolCallOutcome | RestOutcome) -> str:
    error = outcome.error or {}
    return str(error.get("message") or "The commerce service rejected the request.")


def _error_payload(outcome: ToolCallOutcome | RestOutcome) -> dict[str, Any]:
    error = outcome.error or {}
    return {
        "code": str(error.get("code") or "internal_error"),
        "message": str(error.get("message") or "Request failed"),
        "details": error.get("details"),
    }


def _summary_for_tool(tool: str, outcome: ToolCallOutcome) -> str:
    if not outcome.ok:
        return f"Failed: {_error_message(outcome)}"
    data = outcome.data or {}
    if tool == "search_restaurants":
        return (
            f"Found {data.get('count', len(data.get('restaurants') or []))} matching restaurants."
        )
    if tool == "get_menu":
        return f"Loaded {data.get('count', len(data.get('dishes') or []))} eligible dishes."
    if tool in {"add_to_cart", "view_cart"}:
        count = len(data.get("items") or [])
        total = _format_money(data.get("total_amount"))
        label = "Cart updated" if tool == "add_to_cart" else "Cart has"
        return f"{label}: {count} item line(s), total {total}."
    if tool == "preview_order":
        return "Order preview and backend confirmation created; explicit user approval is required."
    if tool == "place_order":
        return f"Order {data.get('order_id')} placed with status {data.get('status')}."
    if tool == "track_order":
        return f"Order status: {data.get('lifecycle_status') or data.get('status')}."
    if tool == "cancel_order":
        return f"Order status after cancel: {data.get('lifecycle_status') or data.get('status')}."
    return "Tool call completed."


@dataclass
class AgentContext:
    service: AgentService
    state: ConversationState
    token: str
    profile: EvalProfile
    sink: EventSink
    intent: UserIntent | None = None
    mcp: MCPToolClient | None = None
    rest: RestClient | None = None
    tool_calls: int = 0
    mcp_calls: int = 0
    rest_calls: int = 0
    call_counter: int = 0
    events_seen: int = 0

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        await self.sink.emit(_event(event_type, data))

    async def stream_text(self, text: str) -> None:
        words = re.findall(r"\S+\s*", text)
        chunks: list[str] = []
        buffer = ""
        for word in words:
            buffer += word
            if len(buffer) >= 48:
                chunks.append(buffer)
                buffer = ""
        if buffer:
            chunks.append(buffer)
        for chunk in chunks or [text]:
            await self.emit("assistant_delta", {"text": chunk})

    def _next_call_id(self) -> str:
        self.call_counter += 1
        return f"call-{self.call_counter}"

    async def _ensure_mcp(self) -> MCPToolClient:
        if self.mcp is None:
            client = MCPToolClient(
                url=self.service.config.mcp_url,
                token=self.token,
                transport=self.service.mcp_transport,
            )
            await client.__aenter__()
            self.mcp = client
        return self.mcp

    def _rest_client(self) -> RestClient:
        if self.rest is None:
            self.rest = RestClient(
                base_url=self.service.config.api_base_url,
                token=self.token,
                transport=self.service.rest_transport,
            )
        return self.rest

    async def close(self) -> None:
        if self.mcp is not None:
            client = self.mcp
            self.mcp = None
            await client.__aexit__(None, None, None)

    async def call_mcp(self, tool: str, arguments: dict[str, Any] | None = None) -> ToolCallOutcome:
        args = arguments or {}
        await self._ensure_mcp()
        call_id = self._next_call_id()
        await self.emit(
            "tool_start",
            {
                "call_id": call_id,
                "tool": tool,
                "source": "mcp",
                "arguments": sanitize_tool_arguments(tool, args),
            },
        )
        assert self.mcp is not None
        outcome = await self.mcp.call_tool(tool, args)
        self.tool_calls += 1
        self.mcp_calls += 1
        await self.emit(
            "tool_result",
            {
                "call_id": call_id,
                "tool": tool,
                "source": "mcp",
                "ok": outcome.ok,
                "summary": _summary_for_tool(tool, outcome),
                "error": None if outcome.ok else _error_payload(outcome),
            },
        )
        return outcome

    async def trace_rest(
        self, operation: str, arguments: dict[str, Any], outcome: RestOutcome
    ) -> None:
        call_id = self._next_call_id()
        await self.emit(
            "tool_start",
            {
                "call_id": call_id,
                "tool": operation,
                "source": "rest",
                "arguments": arguments,
            },
        )
        self.tool_calls += 1
        self.rest_calls += 1
        if outcome.ok:
            summary = "Cart updated." if "cart" in operation else "Order lifecycle updated."
        else:
            summary = f"Failed: {_error_message(outcome)}"
        await self.emit(
            "tool_result",
            {
                "call_id": call_id,
                "tool": operation,
                "source": "rest",
                "ok": outcome.ok,
                "summary": summary,
                "error": None if outcome.ok else _error_payload(outcome),
            },
        )
        if not outcome.ok:
            await self.emit("error", _error_payload(outcome))

    async def emit_cart(self, cart: dict[str, Any] | None) -> None:
        sanitized = sanitize_cart(cart)
        self.state.cart = sanitized
        await self.emit("cart", {"cart": sanitized})

    async def fetch_cart(self) -> ToolCallOutcome:
        outcome = await self.call_mcp("view_cart", {})
        if outcome.ok:
            await self.emit_cart(outcome.data)
        return outcome

    async def emit_recommendations(
        self,
        restaurants: list[dict[str, Any]] | None = None,
        dishes: list[dict[str, Any]] | None = None,
    ) -> None:
        if restaurants is not None:
            self.state.recommendations["restaurants"] = [
                _public_restaurant(item) for item in restaurants[:8]
            ]
        if dishes is not None:
            existing = self.state.recommendations.get("dishes") or []
            merged: list[dict[str, Any]] = []
            seen: set[str] = set()
            for dish in [*dishes, *existing]:
                dish_id = str(dish.get("id"))
                if dish_id in seen:
                    continue
                seen.add(dish_id)
                merged.append(_public_dish(dish))
            self.state.recommendations["dishes"] = merged[:12]
        await self.emit(
            "recommendations",
            {
                "restaurants": self.state.recommendations.get("restaurants", []),
                "dishes": self.state.recommendations.get("dishes", []),
            },
        )

    async def clear_request_recommendations(self) -> None:
        self.state.clear_recommendations()
        await self.emit(
            "recommendations",
            {
                "restaurants": self.state.recommendations["restaurants"],
                "dishes": self.state.recommendations["dishes"],
            },
        )

    async def fail(self, message: str, *, code: str = "agent_error", details: Any = None) -> str:
        await self.emit("error", {"code": code, "message": message, "details": details})
        return message


@dataclass
class AgentService:
    store: ConversationStore
    config: AgentConfig
    router: IntentRouter | None = None
    mcp_transport: Any | None = None
    rest_transport: Any | None = None
    _tasks: set[asyncio.Task[Any]] = field(default_factory=set)

    def __post_init__(self) -> None:
        if self.router is None:
            self.router = IntentRouter(self.config)

    def create_session(self, user_id: str) -> ConversationState:
        return self.store.create(user_id)

    def _require(self, session_id: str, user_id: str) -> ConversationState:
        state = self.store.get_owned(session_id, user_id)
        if state is None:
            raise KeyError("session_not_found")
        return state

    async def get_state(
        self, session_id: str, user_id: str, token: str, profile: EvalProfile
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        snapshot = state.snapshot()
        snapshot["provider"] = self.config.llm_provider
        snapshot["model"] = self.config.llm_model
        try:
            async with state.lock:
                ctx = AgentContext(
                    service=self, state=state, token=token, profile=profile, sink=ListSink()
                )
                try:
                    outcome = await ctx.fetch_cart()
                    snapshot = state.snapshot()
                    snapshot["cart_error"] = None if outcome.ok else _error_payload(outcome)
                finally:
                    await ctx.close()
        except MCPConnectionError:
            snapshot["cart_error"] = {
                "code": "mcp_unavailable",
                "message": "Could not refresh the cart from the MCP server.",
            }
        except Exception:
            snapshot["cart_error"] = {
                "code": "cart_refresh_failed",
                "message": "Could not refresh the cart.",
            }
        snapshot["provider"] = self.config.llm_provider
        snapshot["model"] = self.config.llm_model
        return snapshot

    async def start_turn(
        self,
        session_id: str,
        user_id: str,
        message: str,
        message_id: str | None,
        token: str,
        profile: EvalProfile,
    ) -> TurnJob:
        state = self._require(session_id, user_id)
        resolved_id = message_id or str(uuid.uuid4())
        async with state.lock:
            existing = state.turn_jobs.get(resolved_id)
            if existing is not None:
                return existing
            job = TurnJob(message_id=resolved_id)
            state.turn_jobs[resolved_id] = job
        task = asyncio.create_task(
            self._run_turn_job(state, job, message, token, profile),
            name=f"genie-turn-{resolved_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def _run_turn_job(
        self,
        state: ConversationState,
        job: TurnJob,
        message: str,
        token: str,
        profile: EvalProfile,
    ) -> None:
        sink = JobSink(job)
        ctx: AgentContext | None = None
        final_text = ""
        try:
            async with state.lock:
                state.add_message("user", message)
                ctx = AgentContext(
                    service=self, state=state, token=token, profile=profile, sink=sink
                )
                await ctx.emit(
                    "status", {"phase": "thinking", "message": "Understanding your request..."}
                )
                assert self.router is not None
                context_for_llm = {
                    "profile": {
                        "diet": profile.diet.value,
                        "allergens": list(profile.allergens),
                        "city": profile.city.value,
                        "budget": profile.budget,
                    },
                    "awaiting_approval": state.awaiting_approval,
                    "awaiting_high_value": state.awaiting_high_value,
                    "recent_messages": state.messages[-6:-1],
                }
                intent_result = await self.router.parse(message, context_for_llm)
                ctx.intent = intent_result.intent
                await ctx.emit(
                    "meta",
                    {
                        "provider": intent_result.provider,
                        "model": intent_result.model,
                        "fallback_used": intent_result.fallback_used,
                        "provider_note": intent_result.provider_note,
                        "usage": intent_result.usage.model_dump() if intent_result.usage else None,
                    },
                )
                await ctx.emit(
                    "status", {"phase": "processing", "message": "Working on your order..."}
                )
                final_text = await self._dispatch(ctx, intent_result, message)
                if not final_text:
                    final_text = "I could not complete that request. Please try again."
                state.add_message("assistant", final_text)
                await ctx.stream_text(final_text)
                done_data = self._done_payload(state, intent_result, ctx, failed=False)
                await ctx.emit("done", done_data)
                await job.finish()
        except MCPConnectionError:
            final_text = (
                "I could not reach the MCP server with your session. "
                "Please check that the server is running and try again."
            )
            if ctx is not None:
                await ctx.emit(
                    "error", {"code": "mcp_unavailable", "message": final_text, "details": None}
                )
                await ctx.stream_text(final_text)
                state.add_message("assistant", final_text)
                await ctx.emit("done", self._done_payload(state, None, ctx, failed=True))
            else:
                await job.emit(_event("error", {"code": "mcp_unavailable", "message": final_text}))
            await job.finish(failed=True)
        except Exception:
            final_text = "Something went wrong while processing your request. No order was placed."
            if ctx is not None:
                await ctx.emit(
                    "error", {"code": "agent_error", "message": final_text, "details": None}
                )
                await ctx.stream_text(final_text)
                state.add_message("assistant", final_text)
                await ctx.emit("done", self._done_payload(state, None, ctx, failed=True))
            else:
                await job.emit(_event("error", {"code": "agent_error", "message": final_text}))
            await job.finish(failed=True)
        finally:
            if ctx is not None:
                with suppress(Exception):
                    await ctx.close()

    def _done_payload(
        self,
        state: ConversationState,
        intent_result: IntentResult | None,
        ctx: AgentContext,
        *,
        failed: bool,
    ) -> dict[str, Any]:
        return {
            "session_id": state.session_id,
            "provider": intent_result.provider if intent_result else self.config.llm_provider,
            "model": intent_result.model if intent_result else self.config.llm_model,
            "fallback_used": intent_result.fallback_used if intent_result else False,
            "provider_note": intent_result.provider_note if intent_result else None,
            "usage": intent_result.usage.model_dump()
            if intent_result and intent_result.usage
            else None,
            "tool_calls": ctx.tool_calls,
            "mcp_calls": ctx.mcp_calls,
            "rest_calls": ctx.rest_calls,
            "awaiting_approval": state.awaiting_approval,
            "awaiting_high_value": state.awaiting_high_value,
            "pending_preview": state.pending_preview,
            "pending_high_value": state.pending_high_value,
            "last_order_id": state.last_order_id,
            "failed": failed,
        }

    @staticmethod
    def _merge_intent_fields(base: UserIntent, extra: UserIntent) -> UserIntent:
        single_fields = (
            "cuisine",
            "restaurant",
            "dish",
            "query",
            "quantity",
            "requested_diet",
            "target_dish",
            "replacement_hint",
            "order_id",
        )
        update: dict[str, Any] = {}
        for name in single_fields:
            value = getattr(extra, name)
            if value is not None and value != "":
                update[name] = value
        for name in ("max_total", "max_eta_minutes"):
            a = getattr(base, name)
            b = getattr(extra, name)
            if a is not None and b is not None:
                update[name] = min(a, b)
            elif b is not None:
                update[name] = b
        for name in ("spicy", "light", "dessert"):
            update[name] = bool(getattr(base, name) or getattr(extra, name))
        update["exclude_allergens"] = sorted(
            set(base.exclude_allergens) | set(extra.exclude_allergens)
        )
        return base.model_copy(update=update)

    @staticmethod
    def _constraint_summary(intent: UserIntent) -> str:
        parts: list[str] = []
        if intent.spicy:
            parts.append("spicy")
        if intent.light:
            parts.append("light")
        if intent.max_total is not None:
            parts.append(f"under \u20b9{int(intent.max_total)}")
        if intent.max_eta_minutes is not None:
            parts.append(f"within {intent.max_eta_minutes} minutes")
        if intent.requested_diet:
            parts.append(intent.requested_diet)
        if intent.exclude_allergens:
            parts.append("no " + ", ".join(intent.exclude_allergens))
        return "Keeping: " + ", ".join(parts) + "." if parts else ""

    def _clarification_question(self, pending: dict[str, Any], ctx: AgentContext) -> str:
        stored = UserIntent.model_validate(pending.get("intent") or {})
        keeping = self._constraint_summary(stored)
        summary = f" {keeping}" if keeping else ""
        if pending.get("kind") == "diet_conflict":
            return (
                "Your active profile is vegetarian, but you asked for non-vegetarian food. "
                "Do you want to change your dietary preference for this request, or keep your "
                "vegetarian restrictions? I cannot add non-vegetarian food while your profile "
                f"remains vegetarian.{summary}"
            )
        awaiting = pending.get("awaiting") or "cuisine_or_dish"
        if awaiting == "dish":
            return (
                "Which specific dish would you like? Please name a dish (for example: paneer "
                f"biryani).{summary}"
            )
        if awaiting == "cuisine":
            return (
                "Which cuisine would you like? Please name a cuisine (for example: Biryani, "
                f"Chinese, South Indian).{summary}"
            )
        return (
            "What kind of food would you like? Tell me a cuisine or dish, and any budget, "
            "diet or spice preference. For example: 'spicy veg dinner under \u20b9350' or "
            f"'something from the Biryani menu'.{summary}"
        )

    async def _start_clarification(
        self, ctx: AgentContext, intent: UserIntent, message: str
    ) -> str:
        ctx.state.clear_preview()
        await ctx.clear_request_recommendations()
        local = parse_intent(message)
        merged = self._merge_intent_fields(intent, local).model_copy(
            update={"action": "clarify", "ambiguous": True, "message": message}
        )
        if requested_diet_conflicts(ctx.profile, merged):
            ctx.state.pending_clarification = {
                "kind": "diet_conflict",
                "original_message": message,
                "intent": merged.model_dump(),
                "requested_diet": merged.requested_diet,
                "awaiting": "diet_choice",
            }
            return self._clarification_question(ctx.state.pending_clarification, ctx)
        ctx.state.pending_clarification = {
            "kind": "missing_food_preference",
            "original_message": message,
            "intent": merged.model_dump(),
            "awaiting": "cuisine_or_dish",
        }
        return self._clarification_question(ctx.state.pending_clarification, ctx)

    async def _resolve_pending_clarification(
        self, ctx: AgentContext, intent_result: IntentResult, message: str
    ) -> str | None:
        pending = ctx.state.pending_clarification
        if not pending:
            return None
        intent = intent_result.intent
        local = parse_intent(message)
        stored = UserIntent.model_validate(pending.get("intent") or {})
        text = message.strip().lower()
        kind = pending.get("kind")
        keep_markers = ("keep", "retain", "stay veg", "vegetarian", "veg only", "no change")
        change_markers = ("change", "switch", "allow", "non-veg", "nonveg", "non veg", "override")
        cart_commands = {
            "track",
            "cancel_order",
            "preview",
            "clear_cart",
            "edit_quantity",
            "remove_item",
            "swap_item",
        }
        if intent.action in cart_commands and not (
            kind == "diet_conflict"
            and (
                any(m in text for m in keep_markers + change_markers)
                or text in {"yes", "no", "nope"}
            )
        ):
            return None

        if kind == "diet_conflict":
            if any(marker in text for marker in keep_markers) or text in {"no", "nope"}:
                ctx.state.clear_pending_clarification()
                resolved = stored.model_copy(
                    update={"requested_diet": None, "action": "order", "ambiguous": False}
                )
                return await self._handle_order(
                    ctx, resolved, pending.get("original_message") or message
                )
            if any(marker in text for marker in change_markers) or text in {
                "yes",
                "yep",
                "yeah",
                "ok",
                "okay",
            }:
                ctx.state.clear_pending_clarification()
                resolved = stored.model_copy(
                    update={"requested_diet": None, "action": "order", "ambiguous": False}
                )
                note = (
                    "I cannot change your dietary preference for a single request because your "
                    "vegetarian profile is enforced server-side. I will keep your vegetarian "
                    "restrictions and look for safe options with your other preferences intact. "
                )
                return note + await self._handle_order(
                    ctx, resolved, pending.get("original_message") or message
                )
            ctx.state.pending_clarification = pending
            return self._clarification_question(pending, ctx)

        short_dish = text in {"dish", "a dish", "specific dish", "some dish", "the dish"}
        short_cuisine = text in {"cuisine", "a cuisine", "specific cuisine", "the cuisine"}
        if short_dish:
            pending["awaiting"] = "dish"
            ctx.state.pending_clarification = pending
            return self._clarification_question(pending, ctx)
        if short_cuisine:
            pending["awaiting"] = "cuisine"
            ctx.state.pending_clarification = pending
            return self._clarification_question(pending, ctx)

        answer = self._merge_intent_fields(local, intent)
        if (answer.query or "").strip().lower() in {"dish", "cuisine"}:
            answer = answer.model_copy(update={"query": None, "dish": None})
        updated = self._merge_intent_fields(stored, answer).model_copy(
            update={"message": pending.get("original_message") or message}
        )
        awaiting = pending.get("awaiting") or "cuisine_or_dish"
        has_food_identity = bool(
            updated.cuisine
            or updated.restaurant
            or (updated.query and updated.query.strip().lower() not in {"dish", "cuisine"})
        )
        if awaiting == "dish" and not (updated.cuisine or updated.restaurant) and updated.query:
            has_food_identity = True
        if not has_food_identity and (updated == stored or awaiting in {"dish", "cuisine"}):
            if (
                awaiting == "cuisine"
                and text
                and len(text.split()) <= 3
                and not any(
                    word in text
                    for word in (
                        "spicy",
                        "mild",
                        "under",
                        "budget",
                        "no ",
                        "without",
                        "veg",
                        "nonveg",
                    )
                )
            ):
                updated = updated.model_copy(update={"cuisine": message.strip()})
                has_food_identity = True
            elif (
                awaiting == "dish"
                and text
                and len(text.split()) <= 4
                and not any(
                    word in text
                    for word in (
                        "spicy",
                        "mild",
                        "under",
                        "budget",
                        "no ",
                        "without",
                        "veg",
                        "nonveg",
                    )
                )
            ):
                updated = updated.model_copy(
                    update={"query": message.strip(), "dish": message.strip()}
                )
                has_food_identity = True

        if not has_food_identity:
            pending["intent"] = updated.model_dump()
            ctx.state.pending_clarification = pending
            question = self._clarification_question(pending, ctx)
            noted = self._constraint_summary(updated)
            if noted and awaiting in {"dish", "cuisine"}:
                missing = "dish name" if awaiting == "dish" else "cuisine"
                return f"Noted. {noted} I still need a specific {missing}. " + question
            return question

        ctx.state.clear_pending_clarification()
        resolved = updated.model_copy(update={"action": "order", "ambiguous": False})
        if requested_diet_conflicts(ctx.profile, resolved):
            return await self._start_clarification(ctx, resolved, message)
        return await self._handle_order(ctx, resolved, pending.get("original_message") or message)

    async def _dispatch(self, ctx: AgentContext, intent_result: IntentResult, message: str) -> str:
        intent = intent_result.intent
        has_pending_order = ctx.state.awaiting_approval or ctx.state.awaiting_high_value
        if not (has_pending_order and intent.action in {"approve", "decline"}):
            resolved = await self._resolve_pending_clarification(ctx, intent_result, message)
            if resolved is not None:
                return resolved
        if intent.action == "approve":
            if ctx.state.awaiting_high_value:
                return await self._approve_high_value(ctx)
            if ctx.state.awaiting_approval:
                return await self._place_pending_order(ctx)
            return await ctx.fail(
                "There is no pending order to approve. Ask me to preview your cart first.",
                code="no_pending_approval",
            )
        if intent.action == "decline":
            ctx.state.clear_preview()
            return "Okay, I will not place the order. Your cart is unchanged."
        if intent.action == "clarify":
            return await self._start_clarification(ctx, intent, message)
        if intent.action == "track":
            ctx.state.clear_pending_clarification()
            return await self._handle_track(ctx, intent)
        if intent.action == "cancel_order":
            ctx.state.clear_pending_clarification()
            return await self._handle_cancel_order(ctx, intent)
        if intent.action == "preview":
            return await self._handle_preview(ctx)
        if intent.action == "clear_cart":
            ctx.state.clear_pending_clarification()
            return await self._handle_clear_cart(ctx)
        if intent.action == "edit_quantity":
            return await self._handle_edit_quantity(ctx, intent)
        if intent.action == "remove_item":
            return await self._handle_remove_item(ctx, intent)
        if intent.action == "swap_item":
            return await self._handle_swap(ctx, intent)
        if intent.action in {"order", "browse"}:
            if requested_diet_conflicts(ctx.profile, intent):
                return await self._start_clarification(ctx, intent, message)
            return await self._handle_order(ctx, intent, message)
        return await ctx.fail(
            "I did not understand that request. You can ask me to find food, edit your cart, "
            "preview an order, or track an order.",
            code="unknown_intent",
        )

    async def _handle_order(self, ctx: AgentContext, intent: UserIntent, raw_message: str) -> str:
        ctx.state.clear_preview()
        await ctx.clear_request_recommendations()
        conflicts = requested_allergen_conflicts(ctx.profile, intent, raw_message)
        diet_conflict = requested_diet_conflicts(ctx.profile, intent)
        if diet_conflict:
            return await self._start_clarification(ctx, intent, raw_message)
        alternative_only = bool(conflicts)
        quantity = intent.quantity or 1
        extra_allergens = sorted(set(intent.exclude_allergens))

        search_args: dict[str, Any] = {"include_closed": False, "limit": 100}
        if intent.cuisine:
            search_args["cuisine"] = intent.cuisine
        if extra_allergens:
            search_args["exclude_allergens"] = extra_allergens
        if intent.requested_diet and not diet_conflict:
            search_args["diet"] = intent.requested_diet
        search = await ctx.call_mcp("search_restaurants", search_args)
        if not search.ok:
            return await ctx.fail(
                f"I could not search restaurants: {_error_message(search)}",
                code=_error_payload(search)["code"],
            )
        restaurants = list((search.data or {}).get("restaurants") or [])
        if not restaurants and intent.cuisine:
            fallback_args = dict(search_args)
            fallback_args.pop("cuisine", None)
            search = await ctx.call_mcp("search_restaurants", fallback_args)
            if search.ok:
                restaurants = list((search.data or {}).get("restaurants") or [])
        await ctx.emit_recommendations(restaurants=restaurants, dishes=[])
        if intent.restaurant:
            matched = [
                r for r in restaurants if _restaurant_matches(str(r.get("name")), intent.restaurant)
            ]
            if not matched:
                return await ctx.fail(
                    f"I could not find a restaurant matching '{intent.restaurant}' in "
                    f"{ctx.profile.city.value} for your profile.",
                    code="not_found",
                )
            restaurants = matched
        if not restaurants:
            return await ctx.fail(
                "I could not find any eligible restaurants for that request in your city.",
                code="not_found",
            )

        restaurants.sort(key=lambda r: (-float(r.get("rating") or 0), str(r.get("id"))))
        has_criteria = bool(intent.query or intent.spicy or intent.max_total or intent.light)
        max_menus = 10 if has_criteria else 1
        chosen_restaurant: dict[str, Any] | None = None
        chosen_dish: dict[str, Any] | None = None
        fallback_dish: dict[str, Any] | None = None
        all_dish_cards: list[dict[str, Any]] = []
        for restaurant in restaurants[:max_menus]:
            if restaurant.get("is_open") is False:
                continue
            menu_args: dict[str, Any] = {"restaurant_id": str(restaurant.get("id"))}
            if extra_allergens:
                menu_args["exclude_allergens"] = extra_allergens
            if intent.requested_diet and not diet_conflict:
                menu_args["diet"] = intent.requested_diet
            menu = await ctx.call_mcp("get_menu", menu_args)
            if not menu.ok:
                continue
            dishes = list((menu.data or {}).get("dishes") or [])
            all_dish_cards.extend(dishes)
            safe_dishes = [
                dish for dish in dishes if dish_allowed(ctx.profile, dish, intent.exclude_allergens)
            ]
            if not safe_dishes:
                continue
            if fallback_dish is None:
                fallback_dish = max(
                    safe_dishes,
                    key=lambda d: (float(d.get("rating") or 0), -int(d.get("price") or 0)),
                )
            if alternative_only:
                chosen_restaurant = restaurant
                chosen_dish = self._select_dish(
                    safe_dishes, intent, quantity, ctx.profile, require_query=False
                )
                if chosen_dish is not None:
                    break
                chosen_restaurant = None
                continue
            candidate = self._select_dish(
                safe_dishes, intent, quantity, ctx.profile, require_query=True
            )
            if candidate is not None:
                chosen_restaurant = restaurant
                chosen_dish = candidate
                break
        if all_dish_cards:
            await ctx.emit_recommendations(dishes=all_dish_cards)
        if chosen_dish is None and intent.query and not alternative_only and all_dish_cards:
            partial = self._select_partial_dish(all_dish_cards, intent, quantity, ctx.profile)
            if partial is not None:
                chosen_dish = partial
                chosen_restaurant = next(
                    (
                        item
                        for item in restaurants
                        if str(item.get("id")) == str(partial.get("restaurant_id"))
                    ),
                    None,
                )

        if chosen_dish is None or chosen_restaurant is None:
            if alternative_only:
                if fallback_dish is None:
                    return await ctx.fail(
                        "I cannot add that request because it conflicts with your diet or "
                        "allergen profile, and I could not find a safe alternative. "
                        "Nothing was added.",
                        code="policy_violation",
                    )
                reason_parts = []
                if conflicts:
                    reason_parts.append("contains/risks " + ", ".join(sorted(conflicts)))
                if diet_conflict:
                    reason_parts.append(f"conflicts with your {ctx.profile.diet.value} diet")
                place = chosen_restaurant.get("name") if chosen_restaurant else "the menu"
                return (
                    "I cannot add that request because it " + " and ".join(reason_parts) + ". "
                    f"A safe alternative from {place} is {fallback_dish.get('name')} "
                    f"at {_format_money(fallback_dish.get('price'))}. "
                    "Nothing was added. Tell me if you want that alternative."
                )
            return await ctx.fail(
                "I could not find a dish matching that request within your profile and budget. "
                "Nothing was added. Try a different dish, quantity, or budget.",
                code="not_found",
            )

        dish = chosen_dish
        restaurant = chosen_restaurant
        price = money(dish.get("price"))
        line_total = price * quantity
        if intent.max_total is not None and line_total > money(intent.max_total):
            return await ctx.fail(
                f"{dish.get('name')} x {quantity} would cost {_format_money(line_total)}, "
                f"above your {_format_money(intent.max_total)} limit. Nothing was added.",
                code="policy_violation",
            )
        if alternative_only:
            reason_parts = []
            if conflicts:
                reason_parts.append(
                    "it conflicts with your allergen profile (" + ", ".join(sorted(conflicts)) + ")"
                )
            if diet_conflict:
                reason_parts.append(f"it conflicts with your {ctx.profile.diet.value} diet")
            reason = " and ".join(reason_parts)
            # Present the selected safe alternative, never the unsafe request.
            alternative = chosen_dish
            return (
                f"I cannot add that request because {reason}. A safe alternative from "
                f"{restaurant.get('name')} is {alternative.get('name')} at "
                f"{_format_money(alternative.get('price'))}. Nothing was added. "
                "Tell me if you want that alternative."
            )

        cart_outcome = await ctx.fetch_cart()
        if not cart_outcome.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart_outcome)}",
                code=_error_payload(cart_outcome)["code"],
            )
        cart = cart_outcome.data or {}
        existing_items = list(cart.get("items") or [])
        cart_restaurant_id = cart.get("restaurant_id")
        if (
            existing_items
            and cart_restaurant_id
            and str(cart_restaurant_id) != str(restaurant.get("id"))
        ):
            return await ctx.fail(
                f"Your cart already has items from restaurant {cart_restaurant_id}. "
                "I did not switch restaurants automatically. Clear the cart first, "
                "then ask again.",
                code="mixed_restaurant",
            )
        existing_total = money(cart.get("total_amount") or "0")
        prospective_total = existing_total + line_total
        threshold = money(ctx.service.config.high_value_threshold)
        if prospective_total > threshold and not ctx.state.awaiting_high_value:
            budget_note = ""
            if ctx.profile.budget is not None and prospective_total > money(ctx.profile.budget):
                budget_note = (
                    " This is also above your profile budget of "
                    f"{_format_money(ctx.profile.budget)}, "
                    "so the server budget rule will still apply."
                )
            ctx.state.pending_high_value = {
                "type": "add_and_preview",
                "dish": _public_dish(dish),
                "restaurant": _public_restaurant(restaurant),
                "quantity": quantity,
                "total_estimate": f"{prospective_total:.2f}",
                "max_total": intent.max_total,
            }
            ctx.state.awaiting_high_value = True
            ctx.state.awaiting_approval = False
            ctx.state.pending_preview = None
            ctx.state.pending_confirmation = None
            await ctx.emit(
                "approval_required",
                {
                    "kind": "high_value",
                    "threshold": f"{threshold:.2f}",
                    "preview": None,
                    "pending_high_value": ctx.state.pending_high_value,
                    "message": (
                        f"{quantity} x {dish.get('name')} would cost about "
                        f"{_format_money(prospective_total)}, above ₹{threshold:.2f}."
                        f"{budget_note} Do you explicitly approve proceeding with this "
                        "high-value order? A separate final approval is still required before "
                        "the order is placed."
                    ),
                },
            )
            return (
                f"{quantity} x {dish.get('name')} would cost about "
                f"{_format_money(prospective_total)}, above ₹{threshold:.2f}."
                f"{budget_note} I need your explicit approval for an order above ₹2,000. "
                "Nothing was added yet. Reply with explicit approval or use the approval button."
            )

        exceeded = budget_exceeded(ctx.profile, prospective_total, intent.max_total)
        if exceeded is not None:
            if ctx.state.awaiting_high_value:
                ctx.state.clear_pending_action()
            return await ctx.fail(
                f"That would bring the total to {_format_money(prospective_total)}, above your "
                f"{_format_money(exceeded)} limit. Nothing was added.",
                code="policy_violation",
            )

        added = await ctx.call_mcp(
            "add_to_cart", {"dish_id": str(dish.get("id")), "quantity": quantity}
        )
        if not added.ok:
            return await ctx.fail(
                f"I could not add {dish.get('name')}: {_error_message(added)} Nothing was added.",
                code=_error_payload(added)["code"],
            )
        ctx.state.awaiting_high_value = False
        ctx.state.pending_high_value = None
        await ctx.emit_cart(added.data)
        cart_items = list((added.data or {}).get("items") or [])
        for item in cart_items:
            if str(item.get("dish_id")) == str(dish.get("id")):
                ctx.state.last_item_id = str(item.get("id"))
        await ctx.emit_recommendations(
            restaurants=[restaurant],
            dishes=[dish],
        )
        return await self._do_preview(ctx, high_value_approved=True)

    def _select_partial_dish(
        self,
        dishes: list[dict[str, Any]],
        intent: UserIntent,
        quantity: int,
        profile: EvalProfile,
    ) -> dict[str, Any] | None:
        tokens = _tokens(intent.query)
        if not tokens:
            return None
        matches: list[tuple[int, dict[str, Any]]] = []
        for dish in dishes:
            if not dish_allowed(profile, dish, intent.exclude_allergens):
                continue
            if intent.spicy and int(dish.get("spice_level") or 0) < 3:
                continue
            price = money(dish.get("price"))
            if intent.max_total is not None and price * quantity > money(intent.max_total):
                continue
            if profile.budget is not None and price > money(profile.budget):
                continue
            name = str(dish.get("name") or "").lower()
            hits = sum(1 for token in tokens if _token_in_name(token, name))
            if hits:
                matches.append((hits, dish))
        if not matches:
            return None
        max_hits = max(hits for hits, _ in matches)
        candidates = [dish for hits, dish in matches if hits == max_hits]
        return max(
            candidates,
            key=lambda d: (
                float(d.get("rating") or 0),
                -int(d.get("price") or 0),
                str(d.get("id")),
            ),
        )

    def _select_dish(
        self,
        dishes: list[dict[str, Any]],
        intent: UserIntent,
        quantity: int,
        profile: EvalProfile,
        *,
        require_query: bool,
    ) -> dict[str, Any] | None:
        query = intent.query if require_query else None
        candidates: list[dict[str, Any]] = []
        for dish in dishes:
            if query and not _name_matches(str(dish.get("name")), query):
                continue
            if intent.spicy and int(dish.get("spice_level") or 0) < 3:
                continue
            price = money(dish.get("price"))
            line = price * quantity
            if intent.max_total is not None and line > money(intent.max_total):
                continue
            if profile.budget is not None and price > money(profile.budget):
                continue
            candidates.append(dish)
        if not candidates and intent.spicy:
            # Keep a deterministic fallback only when no spicy dish exists at all.
            candidates = [
                dish
                for dish in dishes
                if (not query or _name_matches(str(dish.get("name")), query))
                and (
                    intent.max_total is None
                    or money(dish.get("price")) * quantity <= money(intent.max_total)
                )
                and (profile.budget is None or money(dish.get("price")) <= money(profile.budget))
            ]
        if not candidates:
            return None

        def score(dish: dict[str, Any]) -> tuple[float, float, int, str]:
            rating = float(dish.get("rating") or 0)
            spice = int(dish.get("spice_level") or 0)
            price = int(dish.get("price") or 0)
            name = str(dish.get("name") or "").lower()
            bonus = 0.0
            if intent.spicy:
                bonus += 20 if spice >= 4 else 10 if spice >= 3 else 0
            if intent.light:
                bonus += max(0, 4 - spice) * 2
                if any(word in name for word in ("salad", "soup", "idli", "dosa", "rice", "bowl")):
                    bonus += 3
            if query:
                bonus += 15
                name_clean = re.sub(r"\s+", " ", name).strip()
                query_norm = " ".join(
                    token[:-1] if len(token) > 3 and token.endswith("s") else token
                    for token in _tokens(query)
                )
                if name_clean == query_norm:
                    bonus += 25
            return (rating + bonus, -price, -spice, str(dish.get("id")))

        return max(candidates, key=score)

    async def _do_preview(self, ctx: AgentContext, *, high_value_approved: bool = False) -> str:
        if ctx.state.pending_confirmation is not None and ctx.state.pending_preview is not None:
            if ctx.state.awaiting_high_value:
                await ctx.emit(
                    "approval_required",
                    {
                        "kind": "high_value",
                        "threshold": f"{money(ctx.service.config.high_value_threshold):.2f}",
                        "preview": ctx.state.pending_preview,
                        "message": (
                            "This preview is above ₹2,000. Explicit high-value approval is "
                            "required before final order approval."
                        ),
                    },
                )
                return (
                    "This preview is above ₹2,000. I need explicit approval for the high-value "
                    "amount before you approve placing the order."
                )
            if ctx.state.awaiting_approval:
                await ctx.emit("preview", {"preview": ctx.state.pending_preview})
                await ctx.emit(
                    "approval_required",
                    {
                        "kind": "order",
                        "preview": ctx.state.pending_preview,
                        "message": (
                            "Review the preview and use the approval action to place the order."
                        ),
                    },
                )
                return self._preview_text(ctx.state.pending_preview, final_approval=True)
        outcome = await ctx.call_mcp("preview_order", {})
        if not outcome.ok:
            error = _error_payload(outcome)
            extra = ""
            if error["code"] == "internal_error":
                extra = (
                    " If this exact cart version already has a confirmation, change the cart "
                    "quantity or clear the cart, then preview again."
                )
            return await ctx.fail(
                f"I could not create an order preview: {_error_message(outcome)} "
                f"No order was placed.{extra}",
                code=error["code"],
            )
        data = outcome.data or {}
        total = money(data.get("total_amount"))
        threshold = money(ctx.service.config.high_value_threshold)
        preview = sanitize_preview(data)
        ctx.state.pending_preview = preview
        ctx.state.pending_confirmation = {
            "confirmation_id": data.get("confirmation_id"),
            "confirmation_token": data.get("confirmation_token"),
            "cart_version": data.get("cart_version"),
            "total_amount": data.get("total_amount"),
            "expires_at": data.get("expires_at"),
        }
        await ctx.emit("preview", {"preview": preview})
        if total > threshold and not high_value_approved:
            ctx.state.awaiting_high_value = True
            ctx.state.awaiting_approval = False
            ctx.state.pending_high_value = {"type": "confirm_preview"}
            await ctx.emit(
                "approval_required",
                {
                    "kind": "high_value",
                    "threshold": f"{threshold:.2f}",
                    "preview": preview,
                    "message": (
                        f"This order total is {_format_money(total)}, above ₹{threshold:.2f}. "
                        "Please explicitly approve the high-value amount first, then "
                        "confirm the order."
                    ),
                },
            )
            return self._preview_text(preview, final_approval=False, high_value=True)
        ctx.state.awaiting_approval = True
        ctx.state.awaiting_high_value = False
        ctx.state.pending_high_value = None
        ctx.state.touch()
        await ctx.emit(
            "approval_required",
            {
                "kind": "order",
                "preview": preview,
                "message": "Review the preview and explicitly approve before the order is placed.",
            },
        )
        return self._preview_text(preview, final_approval=True)

    def _preview_text(
        self,
        preview: dict[str, Any] | None,
        *,
        final_approval: bool,
        high_value: bool = False,
    ) -> str:
        if not preview:
            return "The preview is ready, but no summary is available."
        restaurant = preview.get("restaurant") or {}
        items = preview.get("items") or []
        eta = preview.get("eta_minutes")
        eta_text = (
            f" Estimated ETA: {eta} minutes."
            if eta is not None
            else " ETA is unavailable without delivery coordinates."
        )
        lines = [
            f"{item.get('name')} x {item.get('quantity')} — {_format_money(item.get('line_total'))}"
            for item in items
        ]
        total = _format_money(preview.get("total_amount"))
        header = (
            f"Order preview from {restaurant.get('name', 'the restaurant')}:\n"
            + "\n".join(f"- {line}" for line in lines)
            + f"\nTotal: {total} (currency {preview.get('currency', 'INR')}).{eta_text}"
        )
        if high_value:
            return (
                header
                + "\nThis total is above ₹2,000. I need your explicit approval for the high-value "
                "amount first. No order has been placed."
            )
        if final_approval:
            return (
                header + "\nYour cart preview is ready. No order has been placed. "
                "Review the summary and explicitly approve the order to place it."
            )
        return header

    async def _handle_preview(self, ctx: AgentContext) -> str:
        cart = await ctx.fetch_cart()
        if not cart.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart)}",
                code=_error_payload(cart)["code"],
            )
        if not (cart.data or {}).get("items"):
            return await ctx.fail(
                "Your cart is empty. Add a dish before previewing an order.",
                code="empty_cart",
            )
        return await self._do_preview(ctx, high_value_approved=False)

    async def _handle_edit_quantity(self, ctx: AgentContext, intent: UserIntent) -> str:
        if intent.quantity is None or intent.quantity < 1 or intent.quantity > 99:
            return await ctx.fail(
                "What quantity would you like? Use a number from 1 to 99.", code="invalid_input"
            )
        cart = await ctx.fetch_cart()
        if not cart.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart)}",
                code=_error_payload(cart)["code"],
            )
        items = list((cart.data or {}).get("items") or [])
        if not items:
            return (
                "Your cart is empty, so I cannot change a quantity yet. Tell me which dish you "
                "want to order first."
            )
        target = self._find_cart_item(items, intent.target_dish, ctx.state.last_item_id)
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            return (
                "Which cart item should I change? Your cart has: "
                + ", ".join(str(item.get("name")) for item in items)
                + "."
            )
        outcome = await self._rest_call(
            ctx,
            "update_cart_item",
            {"item_id": str(target.get("id")), "quantity": intent.quantity},
            lambda client: client.update_cart_item(str(target.get("id")), intent.quantity),
        )
        if not outcome.ok:
            return await ctx.fail(
                f"I could not update {target.get('name')}: {_error_message(outcome)} "
                "Your cart was not changed by this request.",
                code=_error_payload(outcome)["code"],
            )
        ctx.state.clear_preview()
        await ctx.emit("preview_cleared", {"reason": "cart_changed"})
        refreshed = await ctx.fetch_cart()
        if not refreshed.ok:
            return (
                "I updated the cart, and your previous preview is now invalid. "
                "Please preview again."
            )
        cart_data = refreshed.data or {}
        updated_item = next(
            (
                i
                for i in (cart_data.get("items") or [])
                if str(i.get("id")) == str(target.get("id"))
            ),
            None,
        )
        item_name = (updated_item or target).get("name")
        return (
            f"Updated {item_name} to quantity {intent.quantity}. Cart total is "
            f"{_format_money(cart_data.get('total_amount'))}. Your previous preview is invalid; "
            "ask me to preview again before ordering."
        )

    def _find_cart_item(
        self,
        items: list[dict[str, Any]],
        target: str | None,
        last_item_id: str | None = None,
    ) -> dict[str, Any] | None:
        if target:
            for item in items:
                if _name_matches(str(item.get("name")), target):
                    return item
            for item in items:
                if target.lower() in str(item.get("name", "")).lower():
                    return item
            return None
        if last_item_id:
            for item in items:
                if str(item.get("id")) == str(last_item_id):
                    return item
        return None

    async def _handle_remove_item(self, ctx: AgentContext, intent: UserIntent) -> str:
        cart = await ctx.fetch_cart()
        if not cart.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart)}",
                code=_error_payload(cart)["code"],
            )
        items = list((cart.data or {}).get("items") or [])
        if not items:
            return "Your cart is already empty. There is nothing to remove."
        target = self._find_cart_item(items, intent.target_dish, ctx.state.last_item_id)
        if target is None and not intent.target_dish and len(items) == 1:
            target = items[0]
        if target is None:
            return (
                "Which item should I remove? Your cart has: "
                + ", ".join(str(item.get("name")) for item in items)
                + "."
            )
        outcome = await self._rest_call(
            ctx,
            "remove_cart_item",
            {"item_id": str(target.get("id"))},
            lambda client: client.remove_cart_item(str(target.get("id"))),
        )
        if not outcome.ok:
            return await ctx.fail(
                f"I could not remove {target.get('name')}: {_error_message(outcome)}",
                code=_error_payload(outcome)["code"],
            )
        ctx.state.clear_preview()
        await ctx.emit("preview_cleared", {"reason": "cart_changed"})
        refreshed = await ctx.fetch_cart()
        total = (
            _format_money((refreshed.data or {}).get("total_amount", "0"))
            if refreshed.ok
            else "unknown"
        )
        return (
            f"Removed {target.get('name')} from your cart. Cart total is now {total}. "
            "Your previous preview is invalid."
        )

    async def _handle_clear_cart(self, ctx: AgentContext) -> str:
        cart = await ctx.fetch_cart()
        if not cart.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart)}",
                code=_error_payload(cart)["code"],
            )
        if not (cart.data or {}).get("items"):
            ctx.state.clear_preview()
            return "Your cart is already empty."
        outcome = await self._rest_call(
            ctx,
            "clear_cart",
            {},
            lambda client: client.clear_cart(),
        )
        if not outcome.ok:
            return await ctx.fail(
                f"I could not clear the cart: {_error_message(outcome)}",
                code=_error_payload(outcome)["code"],
            )
        ctx.state.clear_preview()
        await ctx.emit("preview_cleared", {"reason": "cart_changed"})
        await ctx.fetch_cart()
        return "Cleared your cart. Your previous preview is invalid."

    async def _handle_swap(self, ctx: AgentContext, intent: UserIntent) -> str:
        cart = await ctx.fetch_cart()
        if not cart.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart)}",
                code=_error_payload(cart)["code"],
            )
        items = list((cart.data or {}).get("items") or [])
        if not items:
            return (
                "Your cart is empty, so there is nothing to swap yet. "
                "Tell me which dish you want first."
            )
        target = self._find_cart_item(items, intent.target_dish, ctx.state.last_item_id)
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            return (
                "Which cart item should I swap? Your cart has: "
                + ", ".join(str(item.get("name")) for item in items)
                + "."
            )
        restaurant_id = str(cart.data.get("restaurant_id")) if cart.data else None
        if not restaurant_id:
            return await ctx.fail("I could not identify the cart restaurant.", code="invalid_cart")
        menu = await ctx.call_mcp("get_menu", {"restaurant_id": restaurant_id})
        if not menu.ok:
            return await ctx.fail(
                f"I could not load the menu to find a replacement: {_error_message(menu)}",
                code=_error_payload(menu)["code"],
            )
        dishes = list((menu.data or {}).get("dishes") or [])
        await ctx.emit_recommendations(dishes=dishes)
        current_dish = next(
            (d for d in dishes if str(d.get("id")) == str(target.get("dish_id"))), None
        )
        if current_dish is None:
            return await ctx.fail(
                "I could not find the current dish details in the menu, so I did "
                "not swap anything.",
                code="not_found",
            )
        alternatives = [
            dish
            for dish in dishes
            if str(dish.get("id")) != str(current_dish.get("id"))
            and dish_allowed(ctx.profile, dish, intent.exclude_allergens)
            and (not intent.dish or _name_matches(str(dish.get("name")), intent.dish))
            and (
                not intent.less_spicy
                or int(dish.get("spice_level") or 0) < int(current_dish.get("spice_level") or 0)
            )
        ]
        if not alternatives:
            return await ctx.fail(
                f"I could not find a suitable replacement for {target.get('name')} "
                "in the same menu. Your cart is unchanged.",
                code="not_found",
            )
        replacement = max(
            alternatives,
            key=lambda d: (
                -int(d.get("spice_level") or 0) if intent.less_spicy else 0,
                float(d.get("rating") or 0),
                -int(d.get("price") or 0),
            ),
        )
        quantity = int(target.get("quantity") or 1)
        expected_total = (
            money(cart.data.get("total_amount"))
            - money(target.get("line_total"))
            + money(replacement.get("price")) * quantity
        )
        exceeded = budget_exceeded(ctx.profile, expected_total)
        if exceeded is not None:
            return await ctx.fail(
                f"Swapping to {replacement.get('name')} would bring the total to "
                f"{_format_money(expected_total)}, above your {_format_money(exceeded)} limit. "
                "Your cart is unchanged.",
                code="policy_violation",
            )
        removed = await self._rest_call(
            ctx,
            "remove_cart_item",
            {"item_id": str(target.get("id"))},
            lambda client: client.remove_cart_item(str(target.get("id"))),
        )
        if not removed.ok:
            return await ctx.fail(
                f"I could not remove {target.get('name')} for the swap: {_error_message(removed)}",
                code=_error_payload(removed)["code"],
            )
        added = await ctx.call_mcp(
            "add_to_cart", {"dish_id": str(replacement.get("id")), "quantity": quantity}
        )
        if not added.ok:
            restore = await ctx.call_mcp(
                "add_to_cart", {"dish_id": str(target.get("dish_id")), "quantity": quantity}
            )
            refreshed = await ctx.fetch_cart()
            suffix = (
                "I restored the original item."
                if restore.ok and refreshed.ok
                else "Please check your cart."
            )
            return await ctx.fail(
                f"I could not add {replacement.get('name')}: {_error_message(added)} {suffix}",
                code=_error_payload(added)["code"],
            )
        ctx.state.clear_preview()
        await ctx.emit("preview_cleared", {"reason": "cart_changed"})
        await ctx.emit_cart(added.data)
        for item in list((added.data or {}).get("items") or []):
            if str(item.get("dish_id")) == str(replacement.get("id")):
                ctx.state.last_item_id = str(item.get("id"))
        await ctx.emit_recommendations(restaurants=[menu.data.get("restaurant")], dishes=dishes)
        return (
            f"Swapped {target.get('name')} for {replacement.get('name')} (quantity {quantity}). "
            f"Cart total is {_format_money((added.data or {}).get('total_amount'))}. "
            "Your previous preview is invalid; preview again before ordering."
        )

    async def _handle_track(self, ctx: AgentContext, intent: UserIntent) -> str:
        order_id = intent.order_id or ctx.state.last_order_id
        if not order_id:
            return "Which order should I track? Give me the order ID, or place an order first."
        outcome = await ctx.call_mcp("track_order", {"order_id": order_id})
        if not outcome.ok:
            return await ctx.fail(
                f"I could not track that order: {_error_message(outcome)}",
                code=_error_payload(outcome)["code"],
            )
        order = outcome.data or {}
        ctx.state.last_order_id = str(order.get("id") or order_id)
        ctx.state.last_order = order
        await ctx.emit("order_tracked", {"order": order})
        return self._track_text(order)

    def _track_text(self, order: dict[str, Any]) -> str:
        status = order.get("lifecycle_status") or order.get("status")
        items = order.get("items") or []
        events = order.get("lifecycle_events") or []
        event_text = " → ".join(str(e.get("status")) for e in events) if events else str(status)
        return (
            f"Order {order.get('id')} status: {status}. "
            f"Total: {_format_money(order.get('total_amount'))}. "
            f"Items: {_items_text(items)}. Lifecycle: {event_text}."
        )

    async def _handle_cancel_order(self, ctx: AgentContext, intent: UserIntent) -> str:
        order_id = intent.order_id or ctx.state.last_order_id
        if not order_id:
            return "Which order should I cancel? Give me the order ID, or place an order first."
        outcome = await ctx.call_mcp("cancel_order", {"order_id": order_id})
        if not outcome.ok:
            return await ctx.fail(
                f"I could not cancel that order: {_error_message(outcome)}",
                code=_error_payload(outcome)["code"],
            )
        await ctx.emit("order_cancelled", {"order": outcome.data})
        tracked = await ctx.call_mcp("track_order", {"order_id": order_id})
        if tracked.ok and tracked.data:
            ctx.state.last_order = tracked.data
            ctx.state.last_order_id = str(tracked.data.get("id") or order_id)
            await ctx.emit("order_tracked", {"order": tracked.data})
            return "Cancelled. " + self._track_text(tracked.data)
        return f"Order {order_id} was cancelled."

    async def _rest_call(
        self,
        ctx: AgentContext,
        operation: str,
        trace_args: dict[str, Any],
        call: Any,
    ) -> RestOutcome:
        outcome = await call(ctx._rest_client())
        await ctx.trace_rest(operation, trace_args, outcome)
        return outcome

    async def _approve_high_value(self, ctx: AgentContext) -> str:
        pending = ctx.state.pending_high_value
        if not pending:
            return await ctx.fail(
                "There is no high-value order waiting for approval.", code="no_pending_approval"
            )
        if pending.get("type") == "confirm_preview":
            if not ctx.state.pending_preview or not ctx.state.pending_confirmation:
                ctx.state.clear_preview()
                return await ctx.fail(
                    "The preview is no longer available. Please ask me to preview the cart again.",
                    code="confirmation_error",
                )
            ctx.state.awaiting_high_value = False
            ctx.state.pending_high_value = None
            ctx.state.awaiting_approval = True
            ctx.state.touch()
            await ctx.emit("preview", {"preview": ctx.state.pending_preview})
            await ctx.emit(
                "approval_required",
                {
                    "kind": "order",
                    "preview": ctx.state.pending_preview,
                    "message": (
                        "High-value amount approved. Now explicitly approve placing the order."
                    ),
                },
            )
            return (
                self._preview_text(ctx.state.pending_preview, final_approval=True)
                + "\nHigh-value amount approved. A separate final approval is still required."
            )
        if pending.get("type") != "add_and_preview":
            ctx.state.clear_pending_action()
            return await ctx.fail(
                "The pending high-value request is invalid.", code="invalid_input"
            )
        dish = pending.get("dish") or {}
        quantity = int(pending.get("quantity") or 1)
        restaurant = pending.get("restaurant") or {}
        ctx.state.awaiting_high_value = False
        ctx.state.pending_high_value = None
        cart_outcome = await ctx.fetch_cart()
        if not cart_outcome.ok:
            return await ctx.fail(
                f"I could not read your cart: {_error_message(cart_outcome)}",
                code=_error_payload(cart_outcome)["code"],
            )
        cart_data = cart_outcome.data or {}
        existing_items = list(cart_data.get("items") or [])
        if (
            existing_items
            and cart_data.get("restaurant_id")
            and str(cart_data.get("restaurant_id")) != str(restaurant.get("id"))
        ):
            return await ctx.fail(
                "Your cart now has items from another restaurant. Clear the cart "
                "before adding this item.",
                code="mixed_restaurant",
            )
        prospective_total = (
            money(cart_data.get("total_amount") or "0") + money(dish.get("price")) * quantity
        )
        exceeded = budget_exceeded(ctx.profile, prospective_total, pending.get("max_total"))
        if exceeded is not None:
            return await ctx.fail(
                f"That would bring the total to {_format_money(prospective_total)}, above your "
                f"{_format_money(exceeded)} limit. Nothing was added.",
                code="policy_violation",
            )
        added = await ctx.call_mcp(
            "add_to_cart", {"dish_id": str(dish.get("id")), "quantity": quantity}
        )
        if not added.ok:
            return await ctx.fail(
                f"I could not add {dish.get('name')}: {_error_message(added)} Nothing was added.",
                code=_error_payload(added)["code"],
            )
        await ctx.emit_cart(added.data)
        for item in list((added.data or {}).get("items") or []):
            if str(item.get("dish_id")) == str(dish.get("id")):
                ctx.state.last_item_id = str(item.get("id"))
        return await self._do_preview(ctx, high_value_approved=True)

    async def _place_pending_order(self, ctx: AgentContext) -> str:
        if not ctx.state.awaiting_approval:
            if ctx.state.awaiting_high_value:
                return await ctx.fail(
                    "This order is above ₹2,000. Please explicitly approve the "
                    "high-value amount first.",
                    code="high_value_approval_required",
                )
            return await ctx.fail(
                "There is no approved preview to place. Ask me to preview your cart first.",
                code="no_pending_approval",
            )
        confirmation = ctx.state.pending_confirmation
        if not confirmation or not confirmation.get("confirmation_id"):
            ctx.state.clear_preview()
            return await ctx.fail(
                "The backend confirmation is missing. Please request a fresh preview.",
                code="confirmation_error",
            )
        outcome = await ctx.call_mcp(
            "place_order",
            {"confirmation_id": str(confirmation.get("confirmation_id"))},
        )
        if not outcome.ok:
            error = _error_payload(outcome)
            if error["code"] == "confirmation_error":
                ctx.state.clear_preview()
                return await ctx.fail(
                    "I could not place the order: " + error["message"] + " No order was created. "
                    "Please request a fresh preview (change the cart if needed).",
                    code=error["code"],
                )
            return await ctx.fail(
                "The order was not placed: " + error["message"],
                code=error["code"],
            )
        order = outcome.data or {}
        ctx.state.last_order_id = str(order.get("order_id") or "")
        ctx.state.last_order = order
        ctx.state.clear_preview()
        await ctx.emit("order", {"order": order})
        items = order.get("items") or []
        return (
            f"Order placed successfully. Order ID: {order.get('order_id')}. "
            f"Status: {order.get('status')}. Total: {_format_money(order.get('total_amount'))}. "
            f"Items: {_items_text(items)}. You can track it with this order ID."
        )

    async def approve(
        self,
        session_id: str,
        user_id: str,
        action_id: str,
        kind: str,
        token: str,
        profile: EvalProfile,
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        if action_id in state.action_results:
            return {**state.action_results[action_id], "idempotent": True}
        existing_task = state.action_tasks.get(action_id)
        if existing_task is not None:
            return await asyncio.shield(existing_task)
        task = asyncio.create_task(
            self._approve_locked(state, action_id, kind, token, profile),
            name=f"genie-approve-{action_id}",
        )
        state.action_tasks[action_id] = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return await asyncio.shield(task)

    async def _approve_locked(
        self,
        state: ConversationState,
        action_id: str,
        kind: str,
        token: str,
        profile: EvalProfile,
    ) -> dict[str, Any]:
        async with state.lock:
            if action_id in state.action_results:
                return {**state.action_results[action_id], "idempotent": True}
            sink = ListSink()
            ctx = AgentContext(service=self, state=state, token=token, profile=profile, sink=sink)
            try:
                if kind == "high_value":
                    message = await self._approve_high_value(ctx)
                    ok = not state.awaiting_high_value and state.awaiting_approval
                else:
                    message = await self._place_pending_order(ctx)
                    ok = (
                        bool(state.last_order_id)
                        and not state.awaiting_approval
                        and (any(e.get("type") == "order" for e in sink.events))
                    )
                result = {
                    "ok": ok,
                    "message": message,
                    "events": sink.events,
                    "session_id": state.session_id,
                    "awaiting_approval": state.awaiting_approval,
                    "awaiting_high_value": state.awaiting_high_value,
                    "pending_preview": state.pending_preview,
                    "pending_high_value": state.pending_high_value,
                    "last_order_id": state.last_order_id,
                    "last_order": state.last_order,
                }
                state.action_results[action_id] = result
                state.touch()
                return result
            finally:
                await ctx.close()

    async def update_cart_item(
        self,
        session_id: str,
        user_id: str,
        item_id: str,
        quantity: int,
        token: str,
        profile: EvalProfile,
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        async with state.lock:
            sink = ListSink()
            ctx = AgentContext(service=self, state=state, token=token, profile=profile, sink=sink)
            try:
                outcome = await self._rest_call(
                    ctx,
                    "update_cart_item",
                    {"item_id": item_id, "quantity": quantity},
                    lambda client: client.update_cart_item(item_id, quantity),
                )
                if not outcome.ok:
                    return {
                        "ok": False,
                        "message": f"Could not update item: {_error_message(outcome)}",
                        "events": sink.events,
                        **self._cart_state(state),
                    }
                state.clear_preview()
                await ctx.emit("preview_cleared", {"reason": "cart_changed"})
                refreshed = await ctx.fetch_cart()
                return {
                    "ok": True,
                    "message": (
                        "Cart updated. Previous preview is invalid; preview again before ordering."
                    ),
                    "events": sink.events,
                    "cart": (refreshed.data if refreshed.ok else None) or state.cart,
                    **self._cart_state(state),
                }
            finally:
                await ctx.close()

    async def remove_cart_item(
        self,
        session_id: str,
        user_id: str,
        item_id: str,
        token: str,
        profile: EvalProfile,
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        async with state.lock:
            sink = ListSink()
            ctx = AgentContext(service=self, state=state, token=token, profile=profile, sink=sink)
            try:
                outcome = await self._rest_call(
                    ctx,
                    "remove_cart_item",
                    {"item_id": item_id},
                    lambda client: client.remove_cart_item(item_id),
                )
                if not outcome.ok:
                    return {
                        "ok": False,
                        "message": f"Could not remove item: {_error_message(outcome)}",
                        "events": sink.events,
                        **self._cart_state(state),
                    }
                state.clear_preview()
                await ctx.emit("preview_cleared", {"reason": "cart_changed"})
                refreshed = await ctx.fetch_cart()
                return {
                    "ok": True,
                    "message": (
                        "Item removed. Previous preview is invalid; preview again before ordering."
                    ),
                    "events": sink.events,
                    "cart": (refreshed.data if refreshed.ok else None) or state.cart,
                    **self._cart_state(state),
                }
            finally:
                await ctx.close()

    async def track_order(
        self, session_id: str, user_id: str, order_id: str, token: str, profile: EvalProfile
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        async with state.lock:
            sink = ListSink()
            ctx = AgentContext(service=self, state=state, token=token, profile=profile, sink=sink)
            try:
                outcome = await ctx.call_mcp("track_order", {"order_id": order_id})
                if not outcome.ok:
                    return {
                        "ok": False,
                        "message": f"Could not track order: {_error_message(outcome)}",
                        "events": sink.events,
                    }
                order = outcome.data or {}
                state.last_order = order
                state.last_order_id = str(order.get("id") or order_id)
                await ctx.emit("order_tracked", {"order": order})
                return {
                    "ok": True,
                    "message": self._track_text(order),
                    "order": order,
                    "events": sink.events,
                }
            finally:
                await ctx.close()

    async def advance_order(
        self,
        session_id: str,
        user_id: str,
        order_id: str,
        status: str,
        token: str,
        profile: EvalProfile,
    ) -> dict[str, Any]:
        state = self._require(session_id, user_id)
        async with state.lock:
            sink = ListSink()
            ctx = AgentContext(service=self, state=state, token=token, profile=profile, sink=sink)
            try:
                outcome = await self._rest_call(
                    ctx,
                    "advance_order",
                    {"order_id": order_id, "status": status},
                    lambda client: client.advance_order(order_id, status),
                )
                if not outcome.ok:
                    return {
                        "ok": False,
                        "message": f"Could not advance order: {_error_message(outcome)}",
                        "events": sink.events,
                    }
                tracked = await ctx.call_mcp("track_order", {"order_id": order_id})
                if tracked.ok and tracked.data:
                    state.last_order = tracked.data
                    state.last_order_id = str(tracked.data.get("id") or order_id)
                    await ctx.emit("order_tracked", {"order": tracked.data})
                    return {
                        "ok": True,
                        "message": self._track_text(tracked.data),
                        "order": tracked.data,
                        "events": sink.events,
                    }
                return {
                    "ok": True,
                    "message": "Order status advanced.",
                    "order": outcome.data,
                    "events": sink.events,
                }
            finally:
                await ctx.close()

    def _cart_state(self, state: ConversationState) -> dict[str, Any]:
        return {
            "awaiting_approval": state.awaiting_approval,
            "awaiting_high_value": state.awaiting_high_value,
            "pending_preview": state.pending_preview,
            "pending_high_value": state.pending_high_value,
            "last_order_id": state.last_order_id,
        }
