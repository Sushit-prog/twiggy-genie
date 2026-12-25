from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "twiggy_genie_v1"
DEFAULT_REPORT_PATH = PROJECT_ROOT / "reports" / "dataset_audit.json"

EXPECTED_RESTAURANTS = 120
EXPECTED_DISHES = 3000
EXPECTED_DISHES_PER_RESTAURANT = 25
EXPECTED_INTENTS = 40

PRICE_BAND_MIN = 1
PRICE_BAND_MAX = 3
SPICE_LEVEL_MIN = 0
SPICE_LEVEL_MAX = 5

LATITUDE_MIN = -90.0
LATITUDE_MAX = 90.0
LONGITUDE_MIN = -180.0
LONGITUDE_MAX = 180.0

DATASET_FILES = (
    "README.md",
    "dishes.csv",
    "dishes.json",
    "intents.json",
    "restaurants.csv",
    "restaurants.json",
)

RESTAURANT_CSV_COLUMNS = (
    "id",
    "name",
    "city",
    "cuisine",
    "description",
    "lat",
    "lng",
    "rating",
    "open_hours",
    "is_open",
    "price_band",
)

DISH_CSV_COLUMNS = (
    "id",
    "restaurant_id",
    "name",
    "veg_type",
    "jain_friendly",
    "spice_level",
    "allergens",
    "price",
    "prep_minutes",
    "rating",
)


@dataclass(frozen=True)
class DatasetPaths:
    root: Path
    readme: Path
    restaurants_json: Path
    restaurants_csv: Path
    dishes_json: Path
    dishes_csv: Path
    intents_json: Path

    @classmethod
    def from_root(cls, root: Path | str | None = None) -> DatasetPaths:
        resolved = data_dir(root)
        return cls(
            root=resolved,
            readme=resolved / "README.md",
            restaurants_json=resolved / "restaurants.json",
            restaurants_csv=resolved / "restaurants.csv",
            dishes_json=resolved / "dishes.json",
            dishes_csv=resolved / "dishes.csv",
            intents_json=resolved / "intents.json",
        )


def data_dir(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env_value = os.environ.get("TWIGGY_DATA_DIR")
    return Path(env_value) if env_value else DEFAULT_DATA_DIR
