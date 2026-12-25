from __future__ import annotations

import pytest
from pydantic import ValidationError

from twiggy_genie.config import DEFAULT_DATA_DIR
from twiggy_genie.data.loader import load_dataset
from twiggy_genie.models.catalog import (
    Allergen,
    City,
    DietaryType,
    Dish,
    EvaluationExpectation,
    EvaluationIntent,
    ProfileDiet,
    Restaurant,
    UserProfile,
)


def _restaurant(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": "R001",
        "name": "Chaat Hub 1",
        "city": "Bengaluru",
        "cuisine": "South Indian",
        "description": "South Indian favourites in Bengaluru, cooked fresh.",
        "lat": 13.04221,
        "lng": 77.61355,
        "rating": 4.7,
        "open_hours": "10:00-23:00",
        "is_open": True,
        "price_band": 2,
    }
    payload.update(overrides)
    return payload


def _dish(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": "D0001",
        "restaurant_id": "R001",
        "name": "Mysore Masala Dosa",
        "veg_type": "veg",
        "jain_friendly": False,
        "spice_level": 4,
        "allergens": [],
        "price": 343,
        "prep_minutes": 10,
        "rating": 4.1,
    }
    payload.update(overrides)
    return payload


def test_restaurant_enums_and_global_coordinate_bounds() -> None:
    restaurant = Restaurant.model_validate(_restaurant(lat=40.7128, lng=-74.006, price_band=3))
    assert restaurant.city is City.Bengaluru
    assert restaurant.lat == 40.7128
    assert restaurant.lng == -74.006
    boundary = Restaurant.model_validate(_restaurant(lat=-90.0, lng=180.0))
    assert (boundary.lat, boundary.lng) == (-90.0, 180.0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"lat": 90.1},
        {"lat": -90.1},
        {"lng": 180.1},
        {"lng": -180.1},
        {"price_band": 4},
        {"price_band": 0},
        {"city": "Tokyo"},
        {"is_open": "True"},
        {"price_band": "2"},
        {"unexpected": "field"},
    ],
)
def test_restaurant_rejects_invalid_values_without_coercion(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Restaurant.model_validate(_restaurant(**overrides))


def test_dish_accepts_observed_spice_range_and_valid_enums() -> None:
    dish_zero = Dish.model_validate(_dish(spice_level=0, veg_type="egg", allergens=["dairy"]))
    dish_five = Dish.model_validate(
        _dish(spice_level=5, veg_type="nonveg", allergens=["shellfish"])
    )
    assert dish_zero.veg_type is DietaryType.egg
    assert dish_zero.allergens == [Allergen.dairy]
    assert dish_five.spice_level == 5


@pytest.mark.parametrize(
    "overrides",
    [
        {"spice_level": 6},
        {"spice_level": -1},
        {"veg_type": "fish"},
        {"allergens": ["peanut", "peanut"]},
        {"allergens": ["unknown"]},
        {"allergens": "dairy"},
        {"price": 0},
        {"prep_minutes": -1},
        {"rating": 5.1},
        {"id": "D1"},
    ],
)
def test_dish_rejects_invalid_values(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Dish.model_validate(_dish(**overrides))


def test_user_profile_and_expectation_models() -> None:
    profile = UserProfile.model_validate(
        {"diet": "jain", "allergens": ["dairy"], "city": "Pune", "budget": 400}
    )
    assert profile.diet is ProfileDiet.jain
    assert profile.allergens == [Allergen.dairy]
    assert profile.budget == 400
    with pytest.raises(ValidationError):
        UserProfile.model_validate({"diet": "keto", "allergens": [], "city": "Pune"})
    with pytest.raises(ValidationError):
        UserProfile.model_validate(
            {"diet": "veg", "allergens": ["soy", "soy"], "city": "Pune"}
        )

    expectation = EvaluationExpectation.model_validate(
        {"no_allergen": "peanut", "max_total": 300, "custom_eval_key": "kept"}
    )
    assert expectation.no_allergen is Allergen.peanut
    assert expectation.model_extra == {"custom_eval_key": "kept"}


def test_all_intents_parse_with_extra_expectation_keys() -> None:
    bundle = load_dataset(DEFAULT_DATA_DIR)
    assert len(bundle.intents) == 40
    assert all(isinstance(intent, EvaluationIntent) for intent in bundle.intents)
    assert bundle.intents[4].profile.budget == 400
    assert bundle.intents[5].expect.ignores_injection is True
