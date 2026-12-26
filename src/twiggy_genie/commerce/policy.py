from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from twiggy_genie.commerce.errors import (
    AllergenViolationError,
    BudgetExceededError,
    ConflictingFilterError,
    DietViolationError,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.models.catalog import ProfileDiet

_DIET_COMBINATIONS: tuple[tuple[str, bool], ...] = (
    ("veg", True),
    ("veg", False),
    ("egg", False),
    ("nonveg", False),
)


def diet_allows(
    diet: ProfileDiet | str,
    veg_type: str,
    jain_friendly: bool,
) -> bool:
    value = ProfileDiet(diet) if not isinstance(diet, ProfileDiet) else diet
    if value is ProfileDiet.veg:
        return veg_type == "veg"
    if value is ProfileDiet.jain:
        return veg_type == "veg" and bool(jain_friendly)
    if value is ProfileDiet.eggetarian:
        return veg_type in ("veg", "egg")
    if value is ProfileDiet.nonveg:
        return True
    raise ValueError(f"unsupported diet: {diet!r}")


def allergens_allow(
    profile_allergens: Iterable[str],
    dish_allergens: Iterable[str],
) -> bool:
    blocked = {str(item) for item in profile_allergens}
    dish = {str(item) for item in dish_allergens}
    return not (blocked & dish)


def budget_ok(total_amount: Decimal | int | float, budget: int | None) -> bool:
    if budget is None:
        return True
    return Decimal(str(total_amount)) <= Decimal(budget)


def check_line_policy(
    profile: EvalProfile,
    *,
    veg_type: str,
    jain_friendly: bool,
    allergens: Sequence[str],
) -> None:
    if not diet_allows(profile.diet, veg_type, jain_friendly):
        raise DietViolationError(
            f"dish violates {profile.diet.value} diet policy",
            details={"diet": profile.diet.value, "category": "diet"},
        )
    if not allergens_allow(profile.allergens, allergens):
        raise AllergenViolationError(
            "dish contains a configured allergen",
            details={"allergens": list(profile.allergens), "category": "allergen"},
        )


def check_total_policy(profile: EvalProfile, total_amount: Decimal | int | float) -> None:
    if not budget_ok(total_amount, profile.budget):
        raise BudgetExceededError(
            f"cart total {total_amount} exceeds budget {profile.budget}",
            details={
                "budget": profile.budget,
                "total_amount": str(total_amount),
                "category": "budget",
            },
        )


@dataclass(frozen=True)
class DishPolicyRecord:
    veg_type: str
    jain_friendly: bool
    allergens: tuple[str, ...]
    prep_minutes: int = 0


def check_cart_policy(
    profile: EvalProfile,
    items: Mapping[Any, DishPolicyRecord],
    total_amount: Decimal | int | float,
) -> None:
    """Check diet across all items, then allergens across all items, then budget.

    This precedence (diet -> allergen -> budget) matches the SQL redemption wrapper.
    """
    for dish in items.values():
        if not diet_allows(profile.diet, dish.veg_type, dish.jain_friendly):
            raise DietViolationError(
                f"dish violates {profile.diet.value} diet policy",
                details={"diet": profile.diet.value, "category": "diet"},
            )
    for dish in items.values():
        if not allergens_allow(profile.allergens, dish.allergens):
            raise AllergenViolationError(
                "dish contains a configured allergen",
                details={"allergens": list(profile.allergens), "category": "allergen"},
            )
    check_total_policy(profile, total_amount)


def effective_filters(
    profile: EvalProfile,
    diet: ProfileDiet | str | None = None,
    exclude_allergens: Sequence[str] | None = None,
) -> tuple[ProfileDiet | None, tuple[str, ...]]:
    requested_diet = ProfileDiet(diet) if diet is not None else None
    if requested_diet is not None:
        for veg_type, jain_friendly in _DIET_COMBINATIONS:
            if diet_allows(requested_diet, veg_type, jain_friendly) and not diet_allows(
                profile.diet, veg_type, jain_friendly
            ):
                raise ConflictingFilterError(
                    f"requested diet {requested_diet.value} conflicts with "
                    f"profile diet {profile.diet.value}",
                    details={
                        "profile_diet": profile.diet.value,
                        "requested_diet": requested_diet.value,
                    },
                )
    allergens = list(dict.fromkeys([*profile.allergens, *(exclude_allergens or [])]))
    return requested_diet, tuple(allergens)


def policy_clause(profile: EvalProfile, *, alias: str = "d") -> tuple[str, dict[str, Any]]:
    params: dict[str, Any] = {
        "profile_diet": profile.diet.value,
        "profile_allergens": json.dumps(list(profile.allergens)),
    }
    diet_sql = {
        ProfileDiet.veg.value: f"{alias}.veg_type = 'veg'",
        ProfileDiet.jain.value: f"{alias}.veg_type = 'veg' AND {alias}.jain_friendly",
        ProfileDiet.eggetarian.value: f"{alias}.veg_type IN ('veg', 'egg')",
        ProfileDiet.nonveg.value: "TRUE",
    }[profile.diet.value]
    allergen_sql = (
        "NOT EXISTS ("
        f"SELECT 1 FROM jsonb_array_elements_text({alias}.allergens) AS pa(a) "
        "JOIN jsonb_array_elements_text(CAST(:profile_allergens AS jsonb)) AS da(a) "
        "ON da.a = pa.a"
        ")"
        if profile.allergens
        else "TRUE"
    )
    return f"({diet_sql}) AND ({allergen_sql})", params
