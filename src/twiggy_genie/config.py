from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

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


SUPPORTED_POSTGRES_MAJOR_VERSION = 16
_POSTGRES_URL_SCHEMES = ("postgresql+asyncpg", "postgresql", "postgres")


class ConfigurationError(ValueError, RuntimeError):
    """Invalid or missing runtime configuration; never a caller input error."""


def data_dir(override: Path | str | None = None) -> Path:
    if override is not None:
        return Path(override)
    env_value = os.environ.get("TWIGGY_DATA_DIR")
    return Path(env_value) if env_value else DEFAULT_DATA_DIR


def _normalize_postgres_url(env_var: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    url = value.strip()
    scheme = urlsplit(url).scheme
    if scheme not in _POSTGRES_URL_SCHEMES:
        raise ConfigurationError(
            f"{env_var} must use a PostgreSQL URL (postgresql+asyncpg://...); got {scheme!r}"
        )
    if scheme != "postgresql+asyncpg":
        url = f"postgresql+asyncpg://{url[len(scheme) + 3 :]}"
    return url


def get_database_url(explicit: str | None = None) -> str:
    value = explicit if explicit is not None else os.environ.get("DATABASE_URL")
    url = _normalize_postgres_url("DATABASE_URL", value)
    if url is None:
        raise ConfigurationError(
            "DATABASE_URL is not set; configure a PostgreSQL 16 async connection string."
        )
    return url


def get_test_database_url(explicit: str | None = None) -> str | None:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_TEST_DATABASE_URL")
    return _normalize_postgres_url("TWIGGY_TEST_DATABASE_URL", value)


def get_app_database_url(explicit: str | None = None) -> str:
    value = explicit if explicit is not None else os.environ.get("APP_DATABASE_URL")
    url = _normalize_postgres_url("APP_DATABASE_URL", value)
    if url is None:
        raise ConfigurationError(
            "APP_DATABASE_URL is not set; configure the twiggy_app PostgreSQL connection string."
        )
    return url


def get_test_app_database_url(explicit: str | None = None) -> str | None:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_TEST_APP_DATABASE_URL")
    return _normalize_postgres_url("TWIGGY_TEST_APP_DATABASE_URL", value)


AUTH_SECRET_MIN_LENGTH = 32
AUTH_TOKEN_TTL_DEFAULT_SECONDS = 24 * 60 * 60


def get_auth_secret(explicit: str | None = None) -> str:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_AUTH_SECRET")
    if not value or len(value) < AUTH_SECRET_MIN_LENGTH:
        raise ConfigurationError(
            "TWIGGY_AUTH_SECRET is not set or too short; "
            f"configure at least {AUTH_SECRET_MIN_LENGTH} secret characters."
        )
    return value


def get_auth_token_ttl_seconds(explicit: int | str | None = None) -> int:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_AUTH_TOKEN_TTL_SECONDS")
    try:
        ttl = AUTH_TOKEN_TTL_DEFAULT_SECONDS if value is None or value == "" else int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("TWIGGY_AUTH_TOKEN_TTL_SECONDS must be an integer") from exc
    if ttl < 1:
        raise ConfigurationError("auth token TTL must be positive")
    return ttl


CONFIRMATION_TTL_DEFAULT_SECONDS = 600
CONFIRMATION_TTL_MAX_SECONDS = 900
CONFIRMATION_PEPPER_MIN_LENGTH = 32


def get_confirmation_peppers(explicit: str | None = None) -> dict[str, str]:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_CONFIRMATION_PEPPERS")
    if not value or not value.strip():
        raise ConfigurationError(
            "TWIGGY_CONFIRMATION_PEPPERS is not set; "
            "configure HMAC pepper keys outside the database."
        )
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ConfigurationError("TWIGGY_CONFIRMATION_PEPPERS must contain a JSON object") from exc
    if not isinstance(parsed, dict) or not parsed:
        raise ConfigurationError("TWIGGY_CONFIRMATION_PEPPERS must be a non-empty JSON object")
    peppers: dict[str, str] = {}
    for key_id, pepper in parsed.items():
        if not isinstance(key_id, str) or not isinstance(pepper, str):
            raise ConfigurationError("TWIGGY_CONFIRMATION_PEPPERS keys and values must be strings")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id):
            raise ConfigurationError(f"invalid confirmation key id: {key_id!r}")
        if len(pepper) < CONFIRMATION_PEPPER_MIN_LENGTH:
            raise ConfigurationError(f"confirmation pepper for key {key_id!r} is too short")
        peppers[key_id] = pepper
    return peppers


def get_active_confirmation_key_id(
    peppers: dict[str, str], explicit: str | None = None
) -> str:
    key_id = (
        explicit if explicit is not None else os.environ.get("TWIGGY_ACTIVE_CONFIRMATION_KEY_ID")
    )
    if not key_id:
        if len(peppers) == 1:
            return next(iter(peppers))
        raise ConfigurationError(
            "TWIGGY_ACTIVE_CONFIRMATION_KEY_ID is required when multiple peppers are configured."
        )
    if key_id not in peppers:
        raise ConfigurationError(f"active confirmation key id {key_id!r} is not configured")
    return key_id


def get_confirmation_ttl_seconds(explicit: int | str | None = None) -> int:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_CONFIRMATION_TTL_SECONDS")
    try:
        ttl = CONFIRMATION_TTL_DEFAULT_SECONDS if value is None or value == "" else int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("TWIGGY_CONFIRMATION_TTL_SECONDS must be an integer") from exc
    if ttl < 1 or ttl > CONFIRMATION_TTL_MAX_SECONDS:
        raise ConfigurationError(
            "confirmation TTL must be between 1 and "
            f"{CONFIRMATION_TTL_MAX_SECONDS} seconds"
        )
    return ttl


SIM_STEP_DEFAULT_SECONDS = 20.0
SIM_STEP_MIN_SECONDS = 0.05


def get_sim_step_seconds(explicit: int | float | str | None = None) -> float:
    value = explicit if explicit is not None else os.environ.get("TWIGGY_SIM_STEP_SECONDS")
    try:
        step = SIM_STEP_DEFAULT_SECONDS if value is None or value == "" else float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("TWIGGY_SIM_STEP_SECONDS must be a number") from exc
    if not math.isfinite(step) or step < SIM_STEP_MIN_SECONDS:
        raise ConfigurationError(
            f"TWIGGY_SIM_STEP_SECONDS must be at least {SIM_STEP_MIN_SECONDS} seconds"
        )
    return step


def validate_startup_config(*, require_database_urls: bool = True) -> None:
    if require_database_urls:
        get_database_url()
        get_app_database_url()
    get_auth_secret()
    get_auth_token_ttl_seconds()
    peppers = get_confirmation_peppers()
    get_active_confirmation_key_id(peppers)
    get_confirmation_ttl_seconds()
    get_sim_step_seconds()
    provider = (os.environ.get("TWIGGY_LLM_PROVIDER") or "deterministic").strip().lower()
    if provider in {"google", "gemini"} and not (
        os.environ.get("TWIGGY_LLM_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
    ):
        raise ConfigurationError("TWIGGY_LLM_PROVIDER=google requires an LLM API key")
    if provider == "openai" and not (
        os.environ.get("TWIGGY_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    ):
        raise ConfigurationError("TWIGGY_LLM_PROVIDER=openai requires an LLM API key")
