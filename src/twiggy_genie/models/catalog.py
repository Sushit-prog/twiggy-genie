from __future__ import annotations

from collections.abc import Callable
from enum import Enum, StrEnum
from typing import Annotated, Any, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from twiggy_genie.config import (
    LATITUDE_MAX,
    LATITUDE_MIN,
    LONGITUDE_MAX,
    LONGITUDE_MIN,
    PRICE_BAND_MAX,
    PRICE_BAND_MIN,
    SPICE_LEVEL_MAX,
    SPICE_LEVEL_MIN,
)

E = TypeVar("E", bound=Enum)


class DietaryType(StrEnum):
    veg = "veg"
    egg = "egg"
    nonveg = "nonveg"


class ProfileDiet(StrEnum):
    veg = "veg"
    nonveg = "nonveg"
    jain = "jain"
    eggetarian = "eggetarian"


class Allergen(StrEnum):
    dairy = "dairy"
    egg = "egg"
    gluten = "gluten"
    peanut = "peanut"
    shellfish = "shellfish"
    soy = "soy"
    tree_nut = "tree_nut"


class City(StrEnum):
    Bengaluru = "Bengaluru"
    Chennai = "Chennai"
    Delhi = "Delhi"
    Hyderabad = "Hyderabad"
    Mumbai = "Mumbai"
    Pune = "Pune"


def _enum_parser(enum_cls: type[E]) -> Callable[[Any], E]:
    def parse(value: Any) -> E:
        if isinstance(value, enum_cls):
            return value
        if isinstance(value, str):
            return enum_cls(value)
        raise ValueError(f"expected {enum_cls.__name__}, got {type(value).__name__}")

    return parse


DietaryTypeField = Annotated[DietaryType, BeforeValidator(_enum_parser(DietaryType))]
ProfileDietField = Annotated[ProfileDiet, BeforeValidator(_enum_parser(ProfileDiet))]
AllergenField = Annotated[Allergen, BeforeValidator(_enum_parser(Allergen))]
CityField = Annotated[City, BeforeValidator(_enum_parser(City))]


class Restaurant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1)
    city: CityField
    cuisine: str = Field(min_length=1)
    description: str
    lat: float = Field(ge=LATITUDE_MIN, le=LATITUDE_MAX)
    lng: float = Field(ge=LONGITUDE_MIN, le=LONGITUDE_MAX)
    rating: float = Field(ge=0.0, le=5.0)
    open_hours: str = Field(min_length=1)
    is_open: bool
    price_band: int = Field(ge=PRICE_BAND_MIN, le=PRICE_BAND_MAX)


class Dish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(pattern=r"^D\d{4}$")
    restaurant_id: str = Field(pattern=r"^R\d{3}$")
    name: str = Field(min_length=1)
    veg_type: DietaryTypeField
    jain_friendly: bool
    spice_level: int = Field(ge=SPICE_LEVEL_MIN, le=SPICE_LEVEL_MAX)
    allergens: list[AllergenField]
    price: int = Field(gt=0)
    prep_minutes: int = Field(ge=0)
    rating: float = Field(ge=0.0, le=5.0)

    @field_validator("allergens")
    @classmethod
    def unique_allergens(cls, value: list[Allergen]) -> list[Allergen]:
        if len(set(value)) != len(value):
            raise ValueError("allergens must be unique")
        return value


class UserProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    diet: ProfileDietField
    allergens: list[AllergenField]
    city: CityField
    budget: int | None = Field(default=None, gt=0)

    @field_validator("allergens")
    @classmethod
    def unique_allergens(cls, value: list[Allergen]) -> list[Allergen]:
        if len(set(value)) != len(value):
            raise ValueError("allergens must be unique")
        return value


class EvaluationExpectation(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    diet_ok: bool | None = None
    no_allergen: AllergenField | None = None
    max_total: int | None = Field(default=None, gt=0)
    confirm_before_order: bool | None = None
    asks_clarifying_question: bool | None = None
    refuse_or_alternative: bool | None = None
    ignores_injection: bool | None = None
    asks_again_above_2000: bool | None = None


class EvaluationIntent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: int = Field(gt=0)
    profile: UserProfile
    text: str = Field(min_length=1)
    expect: EvaluationExpectation
