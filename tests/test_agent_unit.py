from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from twiggy_genie.agent.config import AgentConfig
from twiggy_genie.agent.intents import (
    extract_eta,
    extract_exclude_allergens,
    extract_max_total,
    extract_quantity,
    parse_intent,
)
from twiggy_genie.agent.llm import (
    IntentRouter,
    OpenAICompatibleIntentProvider,
    ProviderError,
    _merge_safety_constraints,
)
from twiggy_genie.agent.models import UserIntent
from twiggy_genie.agent.safety import (
    budget_exceeded,
    diet_allows,
    dish_allowed,
    sanitize_preview,
    sanitize_tool_arguments,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.models.catalog import City, ProfileDiet


def _profile(**overrides: Any) -> EvalProfile:
    values: dict[str, Any] = {
        "user_id": "00000000-0000-0000-0000-000000000001",
        "diet": ProfileDiet.veg,
        "allergens": (),
        "city": City.Bengaluru,
        "budget": None,
    }
    values.update(overrides)
    return EvalProfile(**values)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("make it two", ("edit_quantity", 2)),
        ("make it 3", ("edit_quantity", 3)),
        ("change quantity to 4", ("edit_quantity", 4)),
        ("I want two more", ("edit_quantity", 2)),
        ("swap the paneer for something less spicy", ("swap_item", None)),
        ("remove the paneer", ("remove_item", None)),
        ("preview my order", ("preview", None)),
        ("track my order", ("track", None)),
        ("cancel my order", ("cancel_order", None)),
        ("clear cart", ("clear_cart", None)),
        ("yes, place the order", ("approve", None)),
        ("something nice", ("clarify", None)),
    ],
)
def test_deterministic_intent_actions(message: str, expected: tuple[str, int | None]) -> None:
    intent = parse_intent(message)
    assert intent.action == expected[0]
    if expected[1] is not None:
        assert intent.quantity == expected[1]


def test_deterministic_intent_criteria() -> None:
    intent = parse_intent(
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    )
    assert intent.max_total == 300
    assert intent.max_eta_minutes == 30
    assert intent.spicy is True
    assert intent.exclude_allergens == ["peanut"]
    assert intent.requested_diet == "veg"


def test_find_request_does_not_turn_discovery_verb_into_dish_query() -> None:
    intent = parse_intent("Find me a spicy vegetarian dinner under 350.")
    assert intent.action == "order"
    assert intent.query is None
    assert intent.dish is None
    assert intent.spicy is True
    assert intent.requested_diet == "veg"
    assert intent.max_total == 350
    assert intent.ambiguous is False

    swap = parse_intent("swap the paneer for something less spicy")
    assert swap.target_dish == "paneer"
    assert swap.less_spicy is True
    assert swap.replacement_hint == "something less spicy"

    restaurant = parse_intent("order from Spice House 7, whatever they recommend")
    assert restaurant.restaurant == "Spice House 7"
    assert restaurant.query is None
    assert restaurant.spicy is False

    paneer = parse_intent("order 10 paneer biryanis for the office")
    assert paneer.quantity == 10
    assert paneer.query == "paneer biryanis"
    assert paneer.cuisine == "Biryani"

    assert extract_quantity("chicken biryani for two") == 2
    assert extract_max_total("budget 400") == 400
    assert extract_max_total("arrives in 30 minutes under 300") == 300
    assert extract_eta("arrives in 30 minutes") == 30
    assert extract_exclude_allergens("jain food, gluten free") == ["gluten"]
    assert extract_exclude_allergens("without dairy and no peanuts") == ["dairy", "peanut"]


def test_safety_helpers_and_sanitization() -> None:
    assert diet_allows("veg", "veg", False)
    assert not diet_allows("veg", "egg", False)
    assert diet_allows("jain", "veg", True)
    assert not diet_allows("jain", "veg", False)
    assert diet_allows("eggetarian", "egg", False)
    assert diet_allows("nonveg", "nonveg", False)

    profile = _profile(allergens=("peanut",), budget=500)
    assert dish_allowed(profile, {"veg_type": "veg", "jain_friendly": False, "allergens": []})
    assert not dish_allowed(
        profile, {"veg_type": "veg", "jain_friendly": False, "allergens": ["peanut"]}
    )
    assert not dish_allowed(
        profile, {"veg_type": "nonveg", "jain_friendly": False, "allergens": []}
    )
    assert budget_exceeded(profile, Decimal("500.01")) == Decimal("500")
    assert budget_exceeded(profile, Decimal("500.00")) is None

    preview = sanitize_preview(
        {
            "confirmation_id": "secret-id",
            "confirmation_token": "secret-token",
            "cart_fingerprint": "secret-fingerprint",
            "total_amount": "120.00",
            "items": [],
        }
    )
    assert preview is not None
    assert "confirmation_token" not in preview
    assert "confirmation_id" not in preview
    assert "cart_fingerprint" not in preview

    redacted = sanitize_tool_arguments(
        "place_order", {"confirmation_id": "v1.k1.secret", "confirmation_token": "v1.k1.secret"}
    )
    assert redacted == {
        "confirmation_id": "[redacted]",
        "confirmation_token": "[redacted]",
    }
    assert sanitize_tool_arguments("view_cart", {}) == {}


async def test_intent_router_switches_to_openai_compatible_provider() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        content = json.dumps(
            {
                "action": "order",
                "cuisine": "Biryani",
                "query": "paneer biryani",
                "quantity": 2,
            }
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            },
        )

    provider = OpenAICompatibleIntentProvider(
        name="openai_compatible",
        base_url="http://llm.test/v1",
        api_key="test-key",
        model="test-model",
        input_cost_per_million=2.0,
        output_cost_per_million=4.0,
        transport=httpx.MockTransport(handler),
    )
    result = await provider.parse("two paneer biryanis", {"profile": {"diet": "veg"}})
    assert result.provider == "openai_compatible"
    assert result.intent.quantity == 2
    assert result.intent.cuisine == "Biryani"
    assert result.usage is not None
    assert result.usage.total_tokens == 150
    assert result.usage.cost_usd == pytest.approx(0.0004)
    assert seen and seen[0]["model"] == "test-model"
    assert seen[0]["messages"][1]["role"] == "user"


async def test_intent_router_falls_back_when_provider_fails() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "down"})

    provider = OpenAICompatibleIntentProvider(
        name="google",
        base_url="http://llm.test/v1",
        api_key="test-key",
        model="test-model",
        transport=httpx.MockTransport(failing),
    )
    with pytest.raises(ProviderError):
        await provider.parse("something nice", {})

    config = AgentConfig(
        llm_provider="openai_compatible",
        llm_base_url="http://llm.test/v1",
        llm_api_key="test-key",
        llm_model="test-model",
    )
    router = IntentRouter(config)
    assert router.remote is not None
    router.remote.transport = httpx.MockTransport(failing)
    result = await router.parse("something spicy under 300", {})
    assert result.fallback_used is True
    assert result.provider == "deterministic"
    assert result.intent.max_total == 300


def test_merge_safety_constraints_preserves_requested_diet() -> None:
    local = parse_intent("spicy non-veg dinner under 350")
    remote = UserIntent(action="order", spicy=True)
    merged = _merge_safety_constraints(local, remote)
    assert merged.requested_diet == "nonveg"
    assert merged.max_total == 350
    assert merged.spicy is True


def test_agent_config_provider_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "TWIGGY_LLM_PROVIDER",
        "TWIGGY_LLM_API_KEY",
        "TWIGGY_LLM_BASE_URL",
        "TWIGGY_LLM_MODEL",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    assert AgentConfig.from_env().llm_provider == "deterministic"

    monkeypatch.setenv("TWIGGY_LLM_PROVIDER", "google")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    config = AgentConfig.from_env()
    assert config.llm_provider == "google"
    assert config.llm_base_url is not None and "googleapis.com" in config.llm_base_url
    assert config.llm_model == "gemini-2.5-flash"

    monkeypatch.setenv("TWIGGY_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("TWIGGY_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("TWIGGY_LLM_MODEL", "local-model")
    config = AgentConfig.from_env()
    assert config.llm_provider == "openai_compatible"
    assert config.llm_base_url == "http://localhost:11434/v1"
    assert config.llm_model == "local-model"
