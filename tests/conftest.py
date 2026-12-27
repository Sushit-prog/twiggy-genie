from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from tests.test_db_integration import (  # noqa: F401
    app_database_url,
    app_engine,
    configured_test_url,
    engine,
    migrated_database,
    session,
)

from twiggy_genie.api.app import create_app
from twiggy_genie.config import DEFAULT_DATA_DIR
from twiggy_genie.data.loader import DatasetBundle, load_dataset
from twiggy_genie.db.seed import seed_catalog
from twiggy_genie.services.confirmation_tokens import get_key_provider, parse_token

Mutation = Callable[[Path], None]


def confirmation_uuid(payload: dict[str, Any]) -> uuid.UUID:
    return parse_token(payload["confirmation_id"], get_key_provider()).confirmation_id
JsonMutation = Callable[[list[object]], None]

_AUTH_SECRET = "test-auth-secret-at-least-32-chars-long"
_PEPPERS = {"k1": "phase2-test-pepper-k1-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}


@pytest.fixture(autouse=True)
def _commerce_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TWIGGY_AUTH_SECRET", _AUTH_SECRET)
    monkeypatch.setenv("TWIGGY_CONFIRMATION_PEPPERS", json.dumps(_PEPPERS))
    monkeypatch.setenv("TWIGGY_ACTIVE_CONFIRMATION_KEY_ID", "k1")
    monkeypatch.setenv("TWIGGY_AUTH_TOKEN_TTL_SECONDS", "5")


@pytest.fixture
def dataset_root() -> Path:
    return DEFAULT_DATA_DIR


@pytest.fixture
def bundle(dataset_root: Path) -> DatasetBundle:
    return load_dataset(dataset_root)


@pytest.fixture
def dataset_copy(tmp_path: Path, dataset_root: Path) -> Callable[[Mutation], Path]:
    def make_copy(mutate: Mutation | None = None) -> Path:
        target = tmp_path / f"dataset_{uuid.uuid4().hex[:10]}"
        shutil.copytree(dataset_root, target)
        if mutate is not None:
            mutate(target)
        return target

    return make_copy


@pytest.fixture
def mutate_json() -> Callable[[Path, str, JsonMutation], None]:
    def apply(root: Path, filename: str, mutate: JsonMutation) -> None:
        path = root / filename
        payload = json.loads(path.read_text(encoding="utf-8"))
        mutate(payload)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return apply


@pytest_asyncio.fixture
async def seeded(session: Any) -> Any:  # noqa: F811
    await seed_catalog(session)
    return session


@pytest_asyncio.fixture
async def client(app_engine: AsyncEngine) -> Any:  # noqa: F811
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    application = create_app(session_factory=factory)
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest_asyncio.fixture
async def app_session(app_engine: AsyncEngine) -> Any:  # noqa: F811
    factory = async_sessionmaker(app_engine, expire_on_commit=False)
    async with factory() as active_session:
        yield active_session
