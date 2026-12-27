from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from tests.conftest import _AUTH_SECRET, _PEPPERS

from twiggy_genie.agent.config import AgentConfig
from twiggy_genie.api.app import create_app
from twiggy_genie.config import (
    DATASET_FILES,
    ConfigurationError,
    validate_startup_config,
)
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


def test_startup_config_validation_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql+asyncpg://app:p@localhost:5432/db")
    monkeypatch.setenv("TWIGGY_AUTH_SECRET", _AUTH_SECRET)
    monkeypatch.setenv("TWIGGY_CONFIRMATION_PEPPERS", '"{"k1": "bad"}"')
    monkeypatch.setenv("TWIGGY_ACTIVE_CONFIRMATION_KEY_ID", "k1")

    with pytest.raises(ConfigurationError, match="TWIGGY_CONFIRMATION_PEPPERS"):
        validate_startup_config()

    monkeypatch.setenv("TWIGGY_CONFIRMATION_PEPPERS", json.dumps(_PEPPERS))
    validate_startup_config()

    monkeypatch.delenv("APP_DATABASE_URL")
    with pytest.raises(ConfigurationError, match="APP_DATABASE_URL"):
        validate_startup_config()
    validate_startup_config(require_database_urls=False)


def test_agent_urls_default_to_current_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TWIGGY_MCP_URL", raising=False)
    monkeypatch.delenv("TWIGGY_API_BASE_URL", raising=False)
    monkeypatch.setenv("PORT", "10000")
    config = AgentConfig.from_env()
    assert config.mcp_url == "http://127.0.0.1:10000/mcp"
    assert config.api_base_url == "http://127.0.0.1:10000"


async def test_health_endpoint() -> None:
    application = create_app(session_factory=None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://testserver"
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
