from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class TurnJob:
    message_id: str
    events: list[dict[str, Any]] = field(default_factory=list)
    done: bool = False
    failed: bool = False
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)

    async def emit(self, event: dict[str, Any]) -> None:
        async with self.changed:
            self.events.append(event)
            self.changed.notify_all()

    async def finish(self, *, failed: bool = False) -> None:
        async with self.changed:
            self.done = True
            self.failed = failed
            self.changed.notify_all()

    async def stream(self) -> Any:
        index = 0
        while True:
            async with self.changed:
                while index >= len(self.events) and not self.done:
                    await self.changed.wait()
                events = self.events[index:]
                index = len(self.events)
                done = self.done
            for event in events:
                yield event
            if done:
                break


@dataclass
class ConversationState:
    session_id: str
    user_id: str
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    messages: list[dict[str, Any]] = field(default_factory=list)
    cart: dict[str, Any] | None = None
    recommendations: dict[str, Any] = field(
        default_factory=lambda: {"restaurants": [], "dishes": []}
    )
    pending_preview: dict[str, Any] | None = None
    pending_confirmation: dict[str, Any] | None = None
    awaiting_approval: bool = False
    awaiting_high_value: bool = False
    pending_high_value: dict[str, Any] | None = None
    pending_clarification: dict[str, Any] | None = None
    last_order_id: str | None = None
    last_order: dict[str, Any] | None = None
    last_item_id: str | None = None
    turn_jobs: dict[str, TurnJob] = field(default_factory=dict)
    action_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    action_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def touch(self) -> None:
        self.updated_at = _now()

    def add_message(self, role: str, content: str) -> None:
        self.messages.append({"role": role, "content": content, "created_at": _now()})
        if len(self.messages) > 100:
            self.messages = self.messages[-100:]
        self.touch()

    def clear_preview(self) -> None:
        self.pending_preview = None
        self.pending_confirmation = None
        self.awaiting_approval = False
        self.awaiting_high_value = False
        self.pending_high_value = None
        self.touch()

    def clear_pending_action(self) -> None:
        self.awaiting_high_value = False
        self.pending_high_value = None
        self.touch()

    def clear_pending_clarification(self) -> None:
        self.pending_clarification = None
        self.touch()

    def clear_recommendations(self) -> None:
        self.recommendations = {"restaurants": [], "dishes": []}
        self.touch()

    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "messages": self.messages,
            "cart": self.cart,
            "recommendations": self.recommendations,
            "pending_preview": self.pending_preview,
            "awaiting_approval": self.awaiting_approval,
            "awaiting_high_value": self.awaiting_high_value,
            "pending_high_value": self.pending_high_value,
            "pending_clarification": self.pending_clarification,
            "last_order_id": self.last_order_id,
            "last_order": self.last_order,
            "last_item_id": self.last_item_id,
        }


class ConversationStore:
    def __init__(self) -> None:
        self._sessions: dict[str, ConversationState] = {}

    def create(self, user_id: str) -> ConversationState:
        session_id = str(uuid.uuid4())
        state = ConversationState(session_id=session_id, user_id=user_id)
        self._sessions[session_id] = state
        return state

    def get_owned(self, session_id: str, user_id: str) -> ConversationState | None:
        state = self._sessions.get(session_id)
        if state is None or state.user_id != user_id:
            return None
        return state

    def count(self) -> int:
        return len(self._sessions)
