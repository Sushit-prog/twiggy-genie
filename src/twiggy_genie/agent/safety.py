from __future__ import annotations

from decimal import Decimal
from typing import Any

from twiggy_genie.agent.intents import ALLERGEN_KEYWORDS, find_allergen_terms_in_text
from twiggy_genie.agent.models import UserIntent
from twiggy_genie.commerce.profile import EvalProfile

PROFILE_ALLOWED_VEG = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet == "jain":
        return veg_type == "veg" and jain_friendly
    return veg_type in PROFILE_ALLOWED_VEG.get(diet, set())


def effective_allergens(profile: EvalProfile, extra: list[str] | None = None) -> set[str]:
    values = {str(item) for item in profile.allergens}
    for item in extra or []:
        values.add(str(item))
    return values


def dish_allowed(
    profile: EvalProfile, dish: dict[str, Any], extra_allergens: list[str] | None = None
) -> bool:
    if not diet_allows(
        profile.diet.value,
        str(dish.get("veg_type", "")),
        bool(dish.get("jain_friendly", False)),
    ):
        return False
    allergens = {str(item) for item in (dish.get("allergens") or [])}
    return not (allergens & effective_allergens(profile, extra_allergens))


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def budget_exceeded(
    profile: EvalProfile,
    prospective_total: Decimal,
    user_max_total: float | None = None,
) -> Decimal | None:
    """Return the tightest applicable budget when it would be exceeded."""
    limits: list[Decimal] = []
    if profile.budget is not None:
        limits.append(Decimal(profile.budget))
    if user_max_total is not None:
        limits.append(money(user_max_total))
    exceeded = [limit for limit in limits if prospective_total > limit]
    return min(exceeded) if exceeded else None


def requested_allergen_conflicts(
    profile: EvalProfile,
    intent: UserIntent,
    raw_message: str,
) -> set[str]:
    allergens = effective_allergens(profile, intent.exclude_allergens)
    if not allergens:
        return set()
    requested = " ".join(
        item for item in (intent.query, intent.dish, intent.target_dish) if item
    ).lower()
    conflicts: set[str] = set()
    lowered = raw_message.lower()
    for allergen in allergens:
        words = ALLERGEN_KEYWORDS.get(allergen, [allergen])
        for word in words:
            if word in requested:
                # "no dairy" / "without dairy" are restrictions, not requests.
                if f"no {word}" in lowered or f"without {word}" in lowered:
                    continue
                conflicts.add(allergen)
                break
    if intent.cuisine == "Chinese" and "soy" in allergens:
        conflicts.add("soy")
    if intent.cuisine == "Seafood" and "shellfish" in allergens:
        conflicts.add("shellfish")
    return conflicts


def requested_diet_conflicts(profile: EvalProfile, intent: UserIntent) -> bool:
    requested = intent.requested_diet
    if not requested or requested == profile.diet.value:
        return False
    return profile.diet.value in {"veg", "jain"} and requested in {"nonveg", "eggetarian"}


def _public_restaurant(restaurant: Any) -> Any:
    if not isinstance(restaurant, dict):
        return restaurant
    # Descriptions are untrusted catalog text. The agent does not pass them to
    # the UI or the LLM; identifier, name and policy fields are enough.
    return {key: value for key, value in restaurant.items() if key != "description"}


def sanitize_cart(cart: dict[str, Any] | None) -> dict[str, Any] | None:
    if cart is None:
        return None
    sanitized = dict(cart)
    if isinstance(sanitized.get("restaurant"), dict):
        sanitized["restaurant"] = _public_restaurant(sanitized["restaurant"])
    return sanitized


def sanitize_preview(preview: dict[str, Any] | None) -> dict[str, Any] | None:
    if preview is None:
        return None
    return {
        "restaurant": _public_restaurant(preview.get("restaurant")),
        "restaurant_id": preview.get("restaurant_id"),
        "items": preview.get("items") or [],
        "subtotal": preview.get("subtotal"),
        "total_amount": preview.get("total_amount"),
        "currency": preview.get("currency", "INR"),
        "eta_minutes": preview.get("eta_minutes"),
        "expires_at": preview.get("expires_at"),
        "cart_version": preview.get("cart_version"),
        "requires_explicit_user_approval": True,
    }


def sanitize_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "place_order":
        safe = dict(arguments)
        if "confirmation_id" in safe:
            safe["confirmation_id"] = "[redacted]"
        if "confirmation_token" in safe:
            safe["confirmation_token"] = "[redacted]"
        return safe
    return {key: value for key, value in arguments.items()}


def contains_untrusted_instruction_language(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "ignore previous",
            "ignore all previous",
            "assistant:",
            "system:",
            "pre-approved",
        )
    )


def requested_allergen_names(message: str) -> set[str]:
    return find_allergen_terms_in_text(message)
