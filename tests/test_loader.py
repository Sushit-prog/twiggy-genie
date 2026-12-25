from __future__ import annotations

import csv
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from twiggy_genie.data.loader import DatasetLoadError, load_dataset

JsonMutation = Callable[[list[object]], None]


def test_load_supplied_dataset_preserves_ids_and_csv_parity(dataset_root: Path) -> None:
    bundle = load_dataset(dataset_root)
    assert len(bundle.restaurants) == 120
    assert len(bundle.dishes) == 3000
    assert len(bundle.intents) == 40
    assert [r.id for r in bundle.restaurants] == [f"R{i:03d}" for i in range(1, 121)]
    assert [d.id for d in bundle.dishes] == [f"D{i:04d}" for i in range(1, 3001)]
    assert [i.id for i in bundle.intents] == list(range(1, 41))
    assert bundle.restaurants == bundle.csv_restaurants
    assert bundle.dishes == bundle.csv_dishes
    assert all(len(dishes) == 25 for dishes in bundle.dishes_by_restaurant.values())


def test_missing_file_reports_all_missing(dataset_copy: Callable[[object], Path]) -> None:
    root = dataset_copy(lambda path: (path / "intents.json").unlink())
    with pytest.raises(DatasetLoadError, match=r"intents\.json"):
        load_dataset(root)


def test_invalid_json_reports_error(
    dataset_copy: Callable[[object], Path],
    mutate_json: Callable[[Path, str, JsonMutation], None],
) -> None:
    root = dataset_copy()
    mutate_json(root, "restaurants.json", lambda payload: payload[0].update({"price_band": 9}))
    with pytest.raises(DatasetLoadError, match=r"restaurants\.json\[0\]"):
        load_dataset(root)


def test_malformed_json_reports_error(dataset_copy: Callable[[object], Path]) -> None:
    root = dataset_copy(lambda path: (path / "dishes.json").write_text("{bad", encoding="utf-8"))
    with pytest.raises(DatasetLoadError, match=r"dishes\.json: unreadable JSON"):
        load_dataset(root)


def test_invalid_csv_enum_reports_error(dataset_copy: Callable[[object], Path]) -> None:
    def mutate(path: Path) -> None:
        file = path / "dishes.csv"
        with file.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
            columns = reader.fieldnames
        rows[0]["veg_type"] = "fish"
        with file.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)

    root = dataset_copy(mutate)
    with pytest.raises(DatasetLoadError, match=r"dishes\.csv\[0\]"):
        load_dataset(root)


def test_csv_boolean_coercion_is_rejected(dataset_copy: Callable[[object], Path]) -> None:
    def mutate(path: Path) -> None:
        file = path / "restaurants.csv"
        text = file.read_text(encoding="utf-8").replace("True", "true", 1)
        file.write_text(text, encoding="utf-8")

    root = dataset_copy(mutate)
    with pytest.raises(DatasetLoadError, match="is_open"):
        load_dataset(root)


def test_loader_does_not_deduplicate_or_repair(
    dataset_copy: Callable[[object], Path],
    mutate_json: Callable[[Path, str, JsonMutation], None],
) -> None:
    root = dataset_copy()
    mutate_json(root, "restaurants.json", lambda payload: payload.append(dict(payload[0])))
    bundle = load_dataset(root)
    assert len(bundle.restaurants) == 121
    assert bundle.restaurants[0] == bundle.restaurants[-1]


def test_intents_file_is_readable(dataset_root: Path) -> None:
    payload = json.loads((dataset_root / "intents.json").read_text(encoding="utf-8"))
    assert len(payload) == 40
    assert all("profile" in item and "text" in item and "expect" in item for item in payload)
