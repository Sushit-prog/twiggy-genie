from __future__ import annotations

import json
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from tests.conftest import _PEPPERS

from twiggy_genie.commerce.errors import (
    AllergenViolationError,
    BudgetExceededError,
    ConflictingFilterError,
    DietViolationError,
    PolicyViolationError,
)
from twiggy_genie.commerce.order_service import redeem_confirmation_with_policy
from twiggy_genie.commerce.policy import (
    DishPolicyRecord,
    allergens_allow,
    budget_ok,
    check_cart_policy,
    check_line_policy,
    check_total_policy,
    diet_allows,
    effective_filters,
    policy_clause,
)
from twiggy_genie.commerce.profile import EvalProfile
from twiggy_genie.models.catalog import City, ProfileDiet
from twiggy_genie.services import cart_service as p2_cart
from twiggy_genie.services import confirmation_service as p2_confirm
from twiggy_genie.services.confirmation_tokens import EnvConfirmationKeyProvider, parse_token
from twiggy_genie.services.errors import P2ServiceError


def _profile(
    diet: ProfileDiet = ProfileDiet.veg,
    allergens: tuple[str, ...] = (),
    budget: int | None = None,
) -> EvalProfile:
    return EvalProfile(
        user_id=uuid.uuid4(),
        diet=diet,
        allergens=allergens,
        city=City.Bengaluru,
        budget=budget,
    )


@pytest.mark.parametrize(
    ("diet", "veg_type", "jain_friendly", "expected"),
    [
        ("veg", "veg", True, True),
        ("veg", "veg", False, True),
        ("veg", "egg", False, False),
        ("veg", "nonveg", False, False),
        ("jain", "veg", True, True),
        ("jain", "veg", False, False),
        ("jain", "egg", False, False),
        ("eggetarian", "veg", False, True),
        ("eggetarian", "egg", False, True),
        ("eggetarian", "nonveg", False, False),
        ("nonveg", "veg", False, True),
        ("nonveg", "egg", False, True),
        ("nonveg", "nonveg", False, True),
    ],
)
def test_diet_allows_matrix(diet: str, veg_type: str, jain_friendly: bool, expected: bool) -> None:
    assert diet_allows(diet, veg_type, jain_friendly) is expected


def test_allergens_and_budget() -> None:
    assert allergens_allow(("dairy",), ())
    assert allergens_allow(("dairy",), ("egg", "gluten"))
    assert not allergens_allow(("dairy", "egg"), ("egg",))
    assert budget_ok(Decimal("499.99"), 500)
    assert not budget_ok(Decimal("500.01"), 500)
    assert budget_ok(Decimal("99999.99"), None)


def test_check_line_policy_error_categories() -> None:
    profile = _profile(ProfileDiet.jain, ("peanut",))
    with pytest.raises(DietViolationError) as diet_err:
        check_line_policy(profile, veg_type="veg", jain_friendly=False, allergens=("peanut",))
    assert diet_err.value.category == "diet"
    with pytest.raises(AllergenViolationError) as allergen_err:
        check_line_policy(profile, veg_type="veg", jain_friendly=True, allergens=("peanut",))
    assert allergen_err.value.category == "allergen"


def test_check_total_policy_error_category() -> None:
    with pytest.raises(BudgetExceededError) as err:
        check_total_policy(_profile(budget=100), Decimal("100.01"))
    assert err.value.category == "budget"


def test_check_cart_policy_precedence_diet_then_allergen_then_budget() -> None:
    profile = _profile(ProfileDiet.veg, ("dairy",), 100)
    records = {
        "D1": DishPolicyRecord("veg", True, ("dairy",)),
        "D2": DishPolicyRecord("nonveg", False, ()),
    }
    with pytest.raises(DietViolationError):
        check_cart_policy(profile, records, Decimal("999"))

    records = {"D1": DishPolicyRecord("veg", False, ("dairy",))}
    with pytest.raises(AllergenViolationError):
        check_cart_policy(profile, records, Decimal("999"))

    records = {"D1": DishPolicyRecord("veg", True, ())}
    with pytest.raises(BudgetExceededError):
        check_cart_policy(profile, records, Decimal("999"))


def test_effective_filters_reject_weakening_but_allow_narrowing() -> None:
    profile = _profile(ProfileDiet.veg, ("dairy",))
    assert effective_filters(profile, ProfileDiet.veg, ("egg",)) == (
        ProfileDiet.veg,
        ("dairy", "egg"),
    )
    with pytest.raises(ConflictingFilterError):
        effective_filters(profile, ProfileDiet.eggetarian)
    with pytest.raises(ConflictingFilterError):
        effective_filters(profile, ProfileDiet.nonveg)

    jain = _profile(ProfileDiet.jain)
    with pytest.raises(ConflictingFilterError):
        effective_filters(jain, ProfileDiet.veg)
    assert effective_filters(_profile(ProfileDiet.eggetarian), ProfileDiet.veg) == (
        ProfileDiet.veg,
        (),
    )
    with pytest.raises(ConflictingFilterError):
        effective_filters(_profile(ProfileDiet.eggetarian), ProfileDiet.nonveg)


def test_policy_clause_encodes_diet_and_jsonb_allergen_set_matching() -> None:
    clause, params = policy_clause(_profile(ProfileDiet.jain, ("dairy", "egg")))
    assert "d.veg_type = 'veg'" in clause
    assert "d.jain_friendly" in clause
    assert "jsonb_array_elements_text(d.allergens)" in clause
    assert params["profile_diet"] == "jain"
    assert json.loads(params["profile_allergens"]) == ["dairy", "egg"]


_PARITY_PRICE = 250
_PROVIDER = EnvConfirmationKeyProvider(peppers=_PEPPERS, active_key="k1")


def _parity_cases() -> list[pytest.param]:
    cases: list[pytest.param] = []
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        for veg_type in ("veg", "egg", "nonveg"):
            for jain_friendly in (False, True):
                cases.append(
                    pytest.param(
                        diet,
                        veg_type,
                        jain_friendly,
                        (),
                        (),
                        None,
                        id=f"diet-{diet}-{veg_type}-jain{int(jain_friendly)}",
                    )
                )
    allergen_matrix = (
        ((), (), "empty-both"),
        ((), ("dairy",), "empty-profile"),
        (("dairy",), (), "empty-dish"),
        (("dairy",), ("dairy",), "single-match"),
        (("dairy",), ("egg", "gluten"), "disjoint"),
        (("dairy", "peanut"), ("peanut", "tree_nut"), "multiple-one-match"),
        (("dairy", "peanut"), ("dairy", "peanut", "soy"), "multiple-several-matches"),
    )
    for profile_allergens, dish_allergens, label in allergen_matrix:
        cases.append(
            pytest.param(
                "nonveg",
                "nonveg",
                False,
                profile_allergens,
                dish_allergens,
                None,
                id=f"allergen-{label}",
            )
        )
    for offset, label in ((None, "none"), (-1, "below"), (0, "exact"), (1, "above")):
        budget = None if offset is None else _PARITY_PRICE + offset
        cases.append(
            pytest.param(
                "nonveg",
                "nonveg",
                False,
                (),
                (),
                budget,
                id=f"budget-{label}",
            )
        )
    cases.append(
        pytest.param(
            "veg",
            "nonveg",
            False,
            ("dairy",),
            ("dairy",),
            _PARITY_PRICE - 1,
            id="precedence-diet-over-allergen-and-budget",
        )
    )
    cases.append(
        pytest.param(
            "nonveg",
            "veg",
            True,
            ("dairy",),
            ("dairy",),
            _PARITY_PRICE - 1,
            id="precedence-allergen-over-budget",
        )
    )
    return cases


@pytest.mark.integration
@pytest.mark.parametrize(
    ("diet", "veg_type", "jain_friendly", "profile_allergens", "dish_allergens", "budget"),
    _parity_cases(),
)
async def test_python_and_sql_redemption_policy_parity(
    diet: str,
    veg_type: str,
    jain_friendly: bool,
    profile_allergens: tuple[str, ...],
    dish_allergens: tuple[str, ...],
    budget: int | None,
    seeded: Any,
    app_session: Any,
) -> None:
    restaurant_id = await seeded.scalar(
        text("SELECT id FROM public.restaurants WHERE is_open ORDER BY id LIMIT 1")
    )
    assert restaurant_id
    dish_id = f"P{uuid.uuid4().hex[:15]}"
    await seeded.execute(
        text(
            "INSERT INTO public.dishes "
            "(id, restaurant_id, name, veg_type, jain_friendly, spice_level, allergens, "
            " price, prep_minutes, rating) "
            "VALUES (:id, :restaurant_id, :name, :veg_type, :jain_friendly, 0, "
            " CAST(:allergens AS jsonb), :price, 10, 4.0)"
        ),
        {
            "id": dish_id,
            "restaurant_id": restaurant_id,
            "name": "Policy parity dish",
            "veg_type": veg_type,
            "jain_friendly": jain_friendly,
            "allergens": json.dumps(list(dish_allergens)),
            "price": _PARITY_PRICE,
        },
    )
    await seeded.commit()

    profile = EvalProfile(
        user_id=uuid.uuid4(),
        diet=ProfileDiet(diet),
        allergens=profile_allergens,
        city=City.Bengaluru,
        budget=budget,
    )
    try:
        check_cart_policy(
            profile,
            {dish_id: DishPolicyRecord(veg_type, jain_friendly, dish_allergens)},
            Decimal(_PARITY_PRICE),
        )
        expected: str | None = None
    except PolicyViolationError as exc:
        expected = exc.category

    provisioned = (
        await app_session.execute(
            text(
                "SELECT public.provision_eval_user("
                ":p_diet, CAST(:p_allergens AS jsonb), :p_city, :p_budget)"
            ),
            {
                "p_diet": diet,
                "p_allergens": json.dumps(list(profile_allergens)),
                "p_city": "Bengaluru",
                "p_budget": budget,
            },
        )
    ).scalar_one()
    user_id = uuid.UUID(str(provisioned["user_id"]))
    await app_session.commit()

    cart_id = await p2_cart.create_cart(app_session, user_id)
    await p2_cart.add_item(app_session, user_id, cart_id, dish_id, 1)
    confirmation = await p2_confirm.issue_confirmation(
        app_session, user_id, cart_id, provider=_PROVIDER
    )
    parsed = parse_token(confirmation.raw_token, _PROVIDER)
    fingerprints = (
        await seeded.execute(
            text(
                "SELECT oc.cart_fingerprint, public.cart_fingerprint(:cart_id) "
                "FROM public.order_confirmations oc WHERE oc.id = :confirmation_id"
            ),
            {"cart_id": cart_id, "confirmation_id": confirmation.confirmation_id},
        )
    ).one()
    assert fingerprints[0] == fingerprints[1]

    actual: str | None = None
    order_id: uuid.UUID | None = None
    try:
        order_id = await redeem_confirmation_with_policy(app_session, parsed, user_id)
    except P2ServiceError as exc:
        match = re.search(r"P2: cart policy violation \((\w+)\)", str(exc))
        assert match is not None, str(exc)
        actual = match.group(1)
    assert actual == expected

    order_count = await app_session.scalar(
        text("SELECT count(*) FROM public.orders WHERE user_id = :user_id"),
        {"user_id": user_id},
    )
    if expected is None:
        assert order_id is not None
        assert order_count == 1
        assert await app_session.scalar(
            text("SELECT status FROM public.order_lifecycle_events WHERE order_id = :order_id"),
            {"order_id": order_id},
        ) == "PLACED"
    else:
        assert order_count == 0
