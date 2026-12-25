from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

from twiggy_genie.config import (
    EXPECTED_DISHES,
    EXPECTED_DISHES_PER_RESTAURANT,
    EXPECTED_INTENTS,
    EXPECTED_RESTAURANTS,
    LATITUDE_MAX,
    LATITUDE_MIN,
    LONGITUDE_MAX,
    LONGITUDE_MIN,
    PRICE_BAND_MAX,
    PRICE_BAND_MIN,
    SPICE_LEVEL_MAX,
    SPICE_LEVEL_MIN,
)
from twiggy_genie.data.loader import DatasetBundle
from twiggy_genie.models.audit import CheckResult
from twiggy_genie.models.catalog import Allergen, DietaryType

_RESTAURANT_ID = re.compile(r"^R\d{3}$")
_DISH_ID = re.compile(r"^D\d{4}$")


class DatasetValidationError(Exception):
    def __init__(self, checks: Sequence[CheckResult]) -> None:
        self.checks = tuple(checks)
        failed = [f"{check.name}: {check.detail}" for check in checks if not check.passed]
        super().__init__("dataset validation failed:\n" + "\n".join(failed))


def _count_check(name: str, actual: int, expected: int) -> CheckResult:
    return CheckResult(
        name=name,
        passed=actual == expected,
        detail=f"expected {expected}, found {actual}",
    )


def _unique_ids_check(name: str, ids: Sequence[str]) -> CheckResult:
    duplicates = sorted(item for item, count in Counter(ids).items() if count > 1)
    return CheckResult(
        name=name,
        passed=not duplicates,
        detail="all ids unique" if not duplicates else f"duplicate ids: {', '.join(duplicates)}",
    )


def _field_validity_check(bundle: DatasetBundle) -> CheckResult:
    violations: set[str] = set()
    for restaurant in bundle.restaurants:
        if not isinstance(restaurant.city, str):
            violations.add(f"{restaurant.id}: invalid city")
        if not (
            LATITUDE_MIN <= restaurant.lat <= LATITUDE_MAX
            and LONGITUDE_MIN <= restaurant.lng <= LONGITUDE_MAX
        ):
            violations.add(f"{restaurant.id}: coordinates outside global bounds")
        if not (0.0 <= restaurant.rating <= 5.0):
            violations.add(f"{restaurant.id}: rating outside 0..5")
        if not (PRICE_BAND_MIN <= restaurant.price_band <= PRICE_BAND_MAX):
            violations.add(f"{restaurant.id}: price_band outside {PRICE_BAND_MIN}..{PRICE_BAND_MAX}")
    for dish in bundle.dishes:
        if dish.veg_type not in DietaryType:
            violations.add(f"{dish.id}: invalid veg_type {dish.veg_type!r}")
        if any(allergen not in Allergen for allergen in dish.allergens):
            violations.add(f"{dish.id}: invalid allergen in {dish.allergens!r}")
        if len(set(dish.allergens)) != len(dish.allergens):
            violations.add(f"{dish.id}: duplicate allergens")
        if not (SPICE_LEVEL_MIN <= dish.spice_level <= SPICE_LEVEL_MAX):
            violations.add(f"{dish.id}: spice_level outside {SPICE_LEVEL_MIN}..{SPICE_LEVEL_MAX}")
        if dish.price <= 0 or dish.prep_minutes < 0 or not (0.0 <= dish.rating <= 5.0):
            violations.add(f"{dish.id}: invalid price, prep_minutes, or rating")
    ordered = sorted(violations)
    if not ordered:
        return CheckResult(
            name="valid_dietary_allergen_and_numeric_fields",
            passed=True,
            detail="all dietary types, allergens, coordinates, and numeric fields valid",
        )
    preview = "; ".join(ordered[:10])
    suffix = f" (+{len(ordered) - 10} more)" if len(ordered) > 10 else ""
    return CheckResult(
        name="valid_dietary_allergen_and_numeric_fields",
        passed=False,
        detail=f"{len(ordered)} violations: {preview}{suffix}",
    )


def validate_dataset(bundle: DatasetBundle) -> list[CheckResult]:
    restaurant_ids = [restaurant.id for restaurant in bundle.restaurants]
    dish_ids = [dish.id for dish in bundle.dishes]
    intent_ids = [intent.id for intent in bundle.intents]
    restaurant_id_set = set(restaurant_ids)
    dish_counts = Counter(dish.restaurant_id for dish in bundle.dishes)
    per_restaurant_violations = [
        f"{restaurant.id}:{dish_counts[restaurant.id]}"
        for restaurant in bundle.restaurants
        if dish_counts[restaurant.id] != EXPECTED_DISHES_PER_RESTAURANT
    ]
    orphan_restaurant_ids = sorted(
        {dish.restaurant_id for dish in bundle.dishes if dish.restaurant_id not in restaurant_id_set}
    )
    invalid_ids = sorted(
        [restaurant_id for restaurant_id in restaurant_ids if not _RESTAURANT_ID.fullmatch(restaurant_id)]
        + [dish_id for dish_id in dish_ids if not _DISH_ID.fullmatch(dish_id)]
        + [f"intent:{intent_id}" for intent_id in intent_ids if intent_id <= 0]
    )
    parity_mismatches: list[str] = []
    if bundle.restaurants != bundle.csv_restaurants:
        parity_mismatches.append("restaurants")
    if bundle.dishes != bundle.csv_dishes:
        parity_mismatches.append("dishes")

    return [
        _count_check("restaurant_count", len(bundle.restaurants), EXPECTED_RESTAURANTS),
        _count_check("dish_count", len(bundle.dishes), EXPECTED_DISHES),
        _count_check("intent_count", len(bundle.intents), EXPECTED_INTENTS),
        _unique_ids_check("unique_restaurant_ids", restaurant_ids),
        _unique_ids_check("unique_dish_ids", dish_ids),
        _unique_ids_check("unique_intent_ids", [str(item) for item in intent_ids]),
        CheckResult(
            name="dishes_per_restaurant",
            passed=not per_restaurant_violations,
            detail=(
                f"every restaurant has {EXPECTED_DISHES_PER_RESTAURANT} dishes"
                if not per_restaurant_violations
                else f"violations: {', '.join(per_restaurant_violations)}"
            ),
        ),
        CheckResult(
            name="dish_restaurant_references_exist",
            passed=not orphan_restaurant_ids,
            detail=(
                "all dish restaurant_id values reference existing restaurants"
                if not orphan_restaurant_ids
                else f"unknown restaurant ids: {', '.join(orphan_restaurant_ids)}"
            ),
        ),
        CheckResult(
            name="id_patterns_preserved",
            passed=not invalid_ids,
            detail=(
                "all ids match original patterns"
                if not invalid_ids
                else f"invalid ids: {', '.join(invalid_ids)}"
            ),
        ),
        _field_validity_check(bundle),
        CheckResult(
            name="json_csv_parity",
            passed=not parity_mismatches,
            detail=(
                "JSON and CSV records are semantically identical"
                if not parity_mismatches
                else f"mismatched collections: {', '.join(parity_mismatches)}"
            ),
        ),
    ]


def run_validation(bundle: DatasetBundle) -> list[CheckResult]:
    checks = validate_dataset(bundle)
    if any(not check.passed for check in checks):
        raise DatasetValidationError(checks)
    return checks
