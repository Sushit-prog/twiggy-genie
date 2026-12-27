from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AgentAction = Literal[
    "order",
    "browse",
    "edit_quantity",
    "remove_item",
    "swap_item",
    "clear_cart",
    "preview",
    "approve",
    "decline",
    "track",
    "cancel_order",
    "clarify",
    "unknown",
]


class UserIntent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: AgentAction = "order"
    message: str = ""
    cuisine: str | None = None
    restaurant: str | None = None
    dish: str | None = None
    query: str | None = None
    quantity: int | None = Field(default=None, ge=1, le=99)
    max_total: float | None = Field(default=None, gt=0)
    max_eta_minutes: int | None = Field(default=None, ge=0, le=600)
    spicy: bool | None = None
    light: bool | None = None
    dessert: bool | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    requested_diet: str | None = None
    target_dish: str | None = None
    replacement_hint: str | None = None
    less_spicy: bool | None = None
    order_id: str | None = None
    ambiguous: bool = False


class TokenUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None


class IntentResult(BaseModel):
    intent: UserIntent
    provider: str
    model: str | None = None
    usage: TokenUsage | None = None
    fallback_used: bool = False
    provider_note: str | None = None


class ChatMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    message_id: str | None = Field(default=None, max_length=128)


class ApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128)
    kind: Literal["order", "high_value"] = "order"


class CartQuantityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(gt=0, le=99)


class AdvanceOrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(min_length=1, max_length=32)
