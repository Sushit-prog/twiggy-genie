from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from twiggy_genie.config import DATASET_FILES
from twiggy_genie.data.loader import DatasetBundle, load_dataset
from twiggy_genie.data.validation import DatasetValidationError, run_validation, validate_dataset


def _failed_checks(bundle: DatasetBundle) -> set[str]:
    return {check.name for check in validate_dataset(bundle) if not check.passed}


@pytest.mark.parametrize(
    ("mutation", "expected_check"),
    [
        (lambda b: replace(b, restaurants=b.restaurants[:-1]), "restaurant_count"),
        (lambda b: replace(b, dishes=b.dishes[:-1]), "dish_count"),
        (lambda b: replace(b, intents=b.intents[:-1]), "intent_count"),
        (
            lambda b: replace(b, restaurants=(*b.restaurants, b.restaurants[0].model_copy())),
            "unique_restaurant_ids",
        ),
        (
            lambda b: replace(b, dishes=(*b.dishes, b.dishes[0].model_copy())),
            "unique_dish_ids",
        ),
        (
            lambda b: replace(b, intents=(*b.intents, b.intents[0].model_copy())),
            "unique_intent_ids",
        ),
        (
            lambda b: replace(
                b,
                dishes=(
                    b.dishes[0].model_copy(update={"restaurant_id": "R002"}),
                    *b.dishes[1:],
                ),
            ),
            "dishes_per_restaurant",
        ),
        (
            lambda b: replace(
                b,
                dishes=(
                    b.dishes[0].model_copy(update={"restaurant_id": "R999"}),
                    *b.dishes[1:],
                ),
            ),
            "dish_restaurant_references_exist",
        ),
        (
            lambda b: replace(
                b,
                restaurants=(
                    b.restaurants[0].model_copy(update={"id": "X001"}),
                    *b.restaurants[1:],
                ),
            ),
            "id_patterns_preserved",
        ),
        (
            lambda b: replace(
                b,
                restaurants=(
                    b.restaurants[0].model_copy(update={"lat": 95.0}),
                    *b.restaurants[1:],
                ),
                dishes=(
                    b.dishes[0].model_copy(update={"veg_type": "fish", "allergens": ["unknown"]}),
                    *b.dishes[1:],
                ),
            ),
            "valid_dietary_allergen_and_numeric_fields",
        ),
        (lambda b: replace(b, csv_dishes=b.csv_dishes[:-1]), "json_csv_parity"),
    ],
)
def test_invalid_datasets_fail_specific_integrity_check(
    bundle: DatasetBundle,
    mutation: Callable[[DatasetBundle], DatasetBundle],
    expected_check: str,
) -> None:
    invalid = mutation(bundle)
    failed = _failed_checks(invalid)
    assert expected_check in failed
    with pytest.raises(DatasetValidationError) as exc_info:
        run_validation(invalid)
    assert expected_check in {check.name for check in exc_info.value.checks if not check.passed}


def test_supplied_dataset_passes_all_checks(bundle: DatasetBundle) -> None:
    checks = run_validation(bundle)
    assert len(checks) == 11
    assert all(check.passed for check in checks)


def test_validation_does_not_modify_source_files(dataset_root: Path) -> None:
    before = {
        name: (dataset_root / name).read_bytes()
        for name in DATASET_FILES
    }
    bundle = load_dataset(dataset_root)
    run_validation(bundle)
    after = {
        name: (dataset_root / name).read_bytes()
        for name in DATASET_FILES
    }
    assert before == after
