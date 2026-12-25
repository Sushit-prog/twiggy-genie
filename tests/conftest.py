from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from twiggy_genie.config import DEFAULT_DATA_DIR
from twiggy_genie.data.loader import DatasetBundle, load_dataset

Mutation = Callable[[Path], None]
JsonMutation = Callable[[list[object]], None]


@pytest.fixture
def dataset_root() -> Path:
    return DEFAULT_DATA_DIR


@pytest.fixture
def bundle(dataset_root: Path) -> DatasetBundle:
    return load_dataset(dataset_root)


@pytest.fixture
def dataset_copy(tmp_path: Path, dataset_root: Path) -> Callable[[Mutation], Path]:
    def make_copy(mutate: Mutation | None = None) -> Path:
        target = tmp_path / "dataset"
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
