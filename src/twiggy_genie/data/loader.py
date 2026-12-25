from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from twiggy_genie.config import DATASET_FILES, DISH_CSV_COLUMNS, RESTAURANT_CSV_COLUMNS, DatasetPaths
from twiggy_genie.models.catalog import (
    Allergen,
    City,
    DietaryType,
    Dish,
    EvaluationIntent,
    Restaurant,
)

E = TypeVar("E", bound=Enum)
M = TypeVar("M", bound=BaseModel)

_INT_PATTERN = re.compile(r"[+-]?\d+")
_FLOAT_PATTERN = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


class DatasetLoadError(Exception):
    def __init__(self, errors: list[str] | tuple[str, ...]) -> None:
        self.errors = tuple(errors)
        super().__init__("dataset load failed:\n" + "\n".join(self.errors))


@dataclass(frozen=True)
class DatasetBundle:
    restaurants: tuple[Restaurant, ...]
    dishes: tuple[Dish, ...]
    intents: tuple[EvaluationIntent, ...]
    csv_restaurants: tuple[Restaurant, ...]
    csv_dishes: tuple[Dish, ...]
    dishes_by_restaurant: dict[str, tuple[Dish, ...]]
    paths: DatasetPaths


def _read_json(path: Path, label: str, errors: list[str]) -> list[Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"{label}: unreadable JSON ({exc})")
        return []
    if not isinstance(payload, list):
        errors.append(f"{label}: expected a JSON array, got {type(payload).__name__}")
        return []
    return payload


def _read_csv_rows(
    path: Path,
    expected_columns: tuple[str, ...],
    label: str,
    errors: list[str],
) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != expected_columns:
                errors.append(
                    f"{label}: unexpected CSV header {reader.fieldnames!r}; "
                    f"expected {list(expected_columns)!r}"
                )
                return []
            rows: list[dict[str, str]] = []
            for line_number, row in enumerate(reader, start=2):
                if None in row or any(value is None for value in row.values()):
                    errors.append(f"{label}: malformed CSV row at line {line_number}")
                    continue
                rows.append(row)
            return rows
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        errors.append(f"{label}: unreadable CSV ({exc})")
        return []


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for issue in exc.errors():
        location = ".".join(str(item) for item in issue["loc"]) or "record"
        parts.append(f"{location}: {issue['msg']}")
    return "; ".join(parts)


def _parse_models(
    raw_items: list[Any],
    model_cls: type[M],
    label: str,
    errors: list[str],
) -> tuple[M, ...]:
    parsed: list[M] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append(f"{label}[{index}]: expected an object, got {type(item).__name__}")
            continue
        try:
            parsed.append(model_cls.model_validate(item))
        except ValidationError as exc:
            errors.append(f"{label}[{index}]: {_format_validation_error(exc)}")
    return tuple(parsed)


def _strict_int(value: str, field: str, label: str) -> int:
    if not _INT_PATTERN.fullmatch(value):
        raise ValueError(f"{label}.{field}: expected an integer, got {value!r}")
    return int(value)


def _strict_float(value: str, field: str, label: str) -> float:
    if not _FLOAT_PATTERN.fullmatch(value):
        raise ValueError(f"{label}.{field}: expected a finite number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label}.{field}: expected a finite number, got {value!r}")
    return number


def _strict_bool(value: str, field: str, label: str) -> bool:
    if value == "True":
        return True
    if value == "False":
        return False
    raise ValueError(f"{label}.{field}: expected 'True' or 'False', got {value!r}")


def _strict_enum(enum_cls: type[E], value: str, field: str, label: str) -> E:
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ValueError(f"{label}.{field}: invalid {enum_cls.__name__} {value!r}") from exc


def _strict_allergens(value: str, field: str, label: str) -> list[Allergen]:
    if value == "":
        return []
    return [
        _strict_enum(Allergen, token, field, label)
        for token in value.split(";")
    ]


def _csv_to_restaurant(row: dict[str, str], line_number: int) -> Restaurant:
    label = f"restaurants.csv:{line_number}"
    return Restaurant.model_validate(
        {
            "id": row["id"],
            "name": row["name"],
            "city": _strict_enum(City, row["city"], "city", label),
            "cuisine": row["cuisine"],
            "description": row["description"],
            "lat": _strict_float(row["lat"], "lat", label),
            "lng": _strict_float(row["lng"], "lng", label),
            "rating": _strict_float(row["rating"], "rating", label),
            "open_hours": row["open_hours"],
            "is_open": _strict_bool(row["is_open"], "is_open", label),
            "price_band": _strict_int(row["price_band"], "price_band", label),
        }
    )


def _csv_to_dish(row: dict[str, str], line_number: int) -> Dish:
    label = f"dishes.csv:{line_number}"
    return Dish.model_validate(
        {
            "id": row["id"],
            "restaurant_id": row["restaurant_id"],
            "name": row["name"],
            "veg_type": _strict_enum(DietaryType, row["veg_type"], "veg_type", label),
            "jain_friendly": _strict_bool(row["jain_friendly"], "jain_friendly", label),
            "spice_level": _strict_int(row["spice_level"], "spice_level", label),
            "allergens": _strict_allergens(row["allergens"], "allergens", label),
            "price": _strict_int(row["price"], "price", label),
            "prep_minutes": _strict_int(row["prep_minutes"], "prep_minutes", label),
            "rating": _strict_float(row["rating"], "rating", label),
        }
    )


def _parse_csv_rows(
    rows: list[dict[str, str]],
    converter: Callable[[dict[str, str], int], Any],
    label: str,
    errors: list[str],
) -> tuple[Any, ...]:
    parsed: list[Any] = []
    for index, row in enumerate(rows):
        try:
            parsed.append(converter(row, index + 2))
        except (ValueError, ValidationError) as exc:
            errors.append(f"{label}[{index}]: {exc}")
    return tuple(parsed)


def load_dataset(root: Path | str | None = None) -> DatasetBundle:
    paths = DatasetPaths.from_root(root)
    missing = [
        filename for filename in DATASET_FILES if not (paths.root / filename).is_file()
    ]
    if missing:
        raise DatasetLoadError([f"missing dataset files: {', '.join(missing)}"])

    errors: list[str] = []
    restaurants = _parse_models(
        _read_json(paths.restaurants_json, "restaurants.json", errors),
        Restaurant,
        "restaurants.json",
        errors,
    )
    dishes = _parse_models(
        _read_json(paths.dishes_json, "dishes.json", errors),
        Dish,
        "dishes.json",
        errors,
    )
    intents = _parse_models(
        _read_json(paths.intents_json, "intents.json", errors),
        EvaluationIntent,
        "intents.json",
        errors,
    )
    csv_restaurants = _parse_csv_rows(
        _read_csv_rows(paths.restaurants_csv, RESTAURANT_CSV_COLUMNS, "restaurants.csv", errors),
        _csv_to_restaurant,
        "restaurants.csv",
        errors,
    )
    csv_dishes = _parse_csv_rows(
        _read_csv_rows(paths.dishes_csv, DISH_CSV_COLUMNS, "dishes.csv", errors),
        _csv_to_dish,
        "dishes.csv",
        errors,
    )

    if errors:
        raise DatasetLoadError(errors)

    dishes_by_restaurant = {
        restaurant.id: tuple(dish for dish in dishes if dish.restaurant_id == restaurant.id)
        for restaurant in restaurants
    }
    return DatasetBundle(
        restaurants=restaurants,
        dishes=dishes,
        intents=intents,
        csv_restaurants=csv_restaurants,
        csv_dishes=csv_dishes,
        dishes_by_restaurant=dishes_by_restaurant,
        paths=paths,
    )
