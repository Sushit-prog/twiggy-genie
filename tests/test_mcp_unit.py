from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from mcp.server.auth.provider import AccessToken
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from twiggy_genie.commerce import auth_tokens
from twiggy_genie.commerce.errors import (
    AuthError,
    ConflictingFilterError,
    DietViolationError,
    EtaCoordinatesRequiredError,
)
from twiggy_genie.mcp.auth import TwiggyTokenVerifier, authenticated_user_id
from twiggy_genie.mcp.errors import error_payload, to_mcp_error
from twiggy_genie.mcp.schemas import (
    AddToCartInput,
    GetMenuInput,
    PlaceOrderInput,
    SearchRestaurantsInput,
    ViewCartInput,
)
from twiggy_genie.mcp.server import (
    TOOL_NAMES,
    _cart_out,
    _dish_out,
    _order_out,
    _restaurant_out,
    create_mcp_server,
)
from twiggy_genie.services.confirmation_tokens import (
    EnvConfirmationKeyProvider,
    issue_token,
    parse_confirmation_identifier,
)
from twiggy_genie.services.errors import (
    CartOwnershipError,
    ConfirmationInvalidError,
    EmptyCartError,
    OrderAlreadyCancelledError,
    OrderNotFoundError,
    P2ServiceError,
)

_SECRET = "unit-test-auth-secret-at-least-32-characters"


async def test_tool_discovery_exposes_all_eight_tools_with_schemas() -> None:
    server = create_mcp_server()
    tools = await server.list_tools()
    by_name = {tool.name: tool.model_dump(by_alias=True) for tool in tools}

    assert [tool.name for tool in tools] == TOOL_NAMES
    assert len(TOOL_NAMES) == 8
    for name in TOOL_NAMES:
        schema = by_name[name]
        assert schema["description"]
        assert schema["inputSchema"]["type"] == "object"
        assert schema["outputSchema"] is not None
        assert "ctx" not in schema["inputSchema"].get("properties", {})

    assert by_name["get_menu"]["inputSchema"]["required"] == ["restaurant_id"]
    assert by_name["add_to_cart"]["inputSchema"]["required"] == ["dish_id", "quantity"]
    assert by_name["place_order"]["inputSchema"]["required"] == ["confirmation_id"]
    assert "confirmation_token" in by_name["place_order"]["inputSchema"]["properties"]
    assert by_name["track_order"]["inputSchema"]["required"] == ["order_id"]
    assert by_name["cancel_order"]["inputSchema"]["required"] == ["order_id"]

    add_properties = set(by_name["add_to_cart"]["inputSchema"]["properties"])
    assert add_properties == {"dish_id", "quantity"}
    assert "price" not in add_properties
    assert "user_id" not in add_properties

    preview_output = set(by_name["preview_order"]["outputSchema"]["properties"])
    assert {"confirmation_id", "confirmation_token"} <= preview_output
    assert "token_hash" not in preview_output


def test_input_schemas_reject_invalid_values_and_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(city="Atlantis")
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(diet="keto")
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(exclude_allergens=["unknown"])
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(min_rating=6)
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(max_price_band=4)
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(limit=0)
    with pytest.raises(ValidationError):
        SearchRestaurantsInput(user_id=str(uuid.uuid4()))

    with pytest.raises(ValidationError):
        GetMenuInput(restaurant_id="")
    with pytest.raises(ValidationError):
        AddToCartInput(dish_id="D0001", quantity=0)
    with pytest.raises(ValidationError):
        AddToCartInput(dish_id="D0001", quantity=100)
    with pytest.raises(ValidationError):
        AddToCartInput(dish_id="D0001", quantity=1, price=1)
    with pytest.raises(ValidationError):
        AddToCartInput(dish_id="D0001", quantity=1, user_id=str(uuid.uuid4()))
    with pytest.raises(ValidationError):
        ViewCartInput(delivery_lat=91)
    with pytest.raises(ValidationError):
        PlaceOrderInput(confirmation_id="x" * 257)
    with pytest.raises(ValidationError):
        PlaceOrderInput(confirmation_id="v1.k1.test", confirmation_token="x" * 257)
    assert PlaceOrderInput(confirmation_id="v1.k1.test").confirmation_token is None

    valid = SearchRestaurantsInput(city="Bengaluru", diet="veg", exclude_allergens=["peanut"])
    assert valid.city is not None and valid.city.value == "Bengaluru"
    assert valid.diet is not None and valid.diet.value == "veg"


def test_output_serializers_return_safe_typed_payloads() -> None:
    restaurant = _restaurant_out(
        {
            "id": "R001",
            "name": "Test Kitchen",
            "city": "Bengaluru",
            "cuisine": "Indian",
            "description": "desc",
            "lat": "12.97",
            "lng": "77.59",
            "rating": "4.5",
            "open_hours": "09:00-23:00",
            "is_open": True,
            "price_band": 2,
            "eta_minutes": 25,
        }
    )
    assert restaurant.lat == 12.97
    assert restaurant.rating == 4.5
    assert restaurant.eta_minutes == 25

    dish = _dish_out(
        {
            "id": "D0001",
            "restaurant_id": "R001",
            "name": "Dish",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 2,
            "allergens": ["peanut"],
            "price": 120,
            "prep_minutes": 10,
            "rating": "4.1",
        },
        description="untrusted text",
    )
    assert dish.description == "untrusted text"
    assert dish.price == 120
    assert dish.rating == 4.1

    cart = _cart_out(
        {
            "cart_id": "c1",
            "user_id": "u1",
            "restaurant_id": "R001",
            "version": 2,
            "items": [
                {
                    "id": "i1",
                    "dish_id": "D0001",
                    "restaurant_id": "R001",
                    "name": "Dish",
                    "quantity": 2,
                    "unit_price": "120.00",
                    "line_total": "240.00",
                }
            ],
            "total_amount": "240.00",
            "eta_minutes": 20,
        },
        restaurant=restaurant,
    )
    dumped_cart = cart.model_dump()
    assert dumped_cart["restaurant"]["id"] == "R001"
    assert dumped_cart["items"][0]["line_total"] == "240.00"

    confirmed_at = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    order = _order_out(
        {
            "id": "o1",
            "user_id": "u1",
            "restaurant_id": "R001",
            "confirmation_id": "cf1",
            "status": "confirmed",
            "total_amount": "240.00",
            "currency": "INR",
            "created_at": "2026-01-01T12:00:00+00:00",
            "confirmed_at": confirmed_at,
            "cancelled_at": None,
            "items": [
                {
                    "dish_id_snapshot": "D0001",
                    "name_snapshot": "Dish",
                    "quantity": 2,
                    "unit_price": "120.00",
                    "line_total": "240.00",
                }
            ],
            "lifecycle_status": "PLACED",
            "lifecycle_events": [
                {"step": 1, "status": "PLACED", "created_at": confirmed_at}
            ],
        }
    )
    assert order.confirmed_at == confirmed_at.isoformat()
    assert order.items[0].name_snapshot == "Dish"
    assert order.lifecycle_events[0].status == "PLACED"
    assert "token_hash" not in order.model_dump()


def test_error_mapping_uses_consistent_categories_without_leaks() -> None:
    assert to_mcp_error(AuthError("missing bearer token")).code == "authentication_error"

    policy = to_mcp_error(DietViolationError("dish violates veg diet policy"))
    assert policy.code == "policy_violation"
    assert policy.details == {"category": "diet"}

    conflict = to_mcp_error(
        ConflictingFilterError("requested diet conflicts", details={"profile_diet": "veg"})
    )
    assert conflict.code == "policy_violation"
    assert conflict.details == {"profile_diet": "veg", "category": "diet"}

    assert to_mcp_error(ConfirmationInvalidError("P2: invalid")).code == "confirmation_error"
    assert to_mcp_error(CartOwnershipError("P2: cart not found")).code == "ownership_denied"
    assert to_mcp_error(OrderNotFoundError("P2: order not found")).code == "ownership_denied"
    assert to_mcp_error(OrderAlreadyCancelledError("P2: order cannot be cancelled")).code == (
        "lifecycle_conflict"
    )
    assert to_mcp_error(EmptyCartError("P2: cart is empty")).code == "invalid_input"
    assert to_mcp_error(EtaCoordinatesRequiredError("both coordinates required")).code == (
        "invalid_input"
    )

    budget = to_mcp_error(P2ServiceError("P2: cart policy violation (budget)"))
    assert budget.code == "policy_violation"
    assert budget.details == {"category": "budget"}

    with pytest.raises(ValidationError) as exc_info:
        SearchRestaurantsInput(city="Nowhere")
    validation = to_mcp_error(exc_info.value)
    assert validation.code == "invalid_input"
    assert validation.details and validation.details["fields"]

    db_error = OperationalError("SELECT secret FROM users", {}, Exception("database down"))
    mapped_db = to_mcp_error(db_error)
    assert mapped_db.code == "internal_error"
    assert mapped_db.message == "Internal server error"
    assert "SELECT" not in mapped_db.message

    unexpected = to_mcp_error(RuntimeError("secret stack detail"))
    assert unexpected.code == "internal_error"
    assert unexpected.message == "Internal server error"

    from twiggy_genie.config import ConfigurationError

    config_error = to_mcp_error(
        ConfigurationError("TWIGGY_CONFIRMATION_PEPPERS must contain a JSON object")
    )
    assert config_error.code == "internal_error"
    assert config_error.message == "Internal server error"

    payload = error_payload(AuthError("missing bearer token"))
    assert payload == {"error": {"code": "authentication_error", "message": "missing bearer token"}}


async def test_token_verifier_and_identity_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TWIGGY_AUTH_SECRET", _SECRET)
    monkeypatch.setenv("TWIGGY_AUTH_TOKEN_TTL_SECONDS", "60")
    user_id = uuid.uuid4()
    token = auth_tokens.issue_bearer_token(user_id)
    verifier = TwiggyTokenVerifier()

    verified = await verifier.verify_token(token)
    assert verified is not None
    assert verified.subject == str(user_id)
    assert verified.client_id == str(user_id)
    assert authenticated_user_id(verified) == user_id

    assert await verifier.verify_token("not-a-token") is None
    assert await verifier.verify_token(token[:-2] + "xx") is None
    assert await verifier.verify_token("") is None

    expired = auth_tokens.issue_bearer_token(user_id, ttl_seconds=1)
    real_time = auth_tokens.time.time
    monkeypatch.setattr(auth_tokens.time, "time", lambda: real_time() + 10)
    assert await verifier.verify_token(expired) is None

    with pytest.raises(AuthError):
        authenticated_user_id(None)
    with pytest.raises(AuthError):
        authenticated_user_id(
            AccessToken(token="x", client_id="x", scopes=[], subject="not-a-uuid")
        )


def test_parse_confirmation_identifier_requires_signed_token() -> None:
    provider = EnvConfirmationKeyProvider(
        peppers={"k1": "unit-test-pepper-at-least-32-characters-long"}, active_key="k1"
    )
    confirmation_id = uuid.uuid4()
    issued = issue_token(confirmation_id, provider=provider)

    parsed = parse_confirmation_identifier(issued.raw_token, provider=provider)
    assert parsed.confirmation_id == confirmation_id
    assert parse_confirmation_identifier(
        issued.raw_token, provider=provider, confirmation_token=issued.raw_token
    ) == parsed

    for invalid in (
        str(confirmation_id),
        "",
        "v1.k1.bad.bad",
    ):
        with pytest.raises(ConfirmationInvalidError):
            parse_confirmation_identifier(invalid, provider=provider)

    parts = issued.raw_token.split(".")
    parts[3] = ("A" if parts[3][0] != "A" else "B") + parts[3][1:]
    tampered = parse_confirmation_identifier(".".join(parts), provider=provider)
    assert tampered.token_hash != parsed.token_hash

    with pytest.raises(ConfirmationInvalidError):
        parse_confirmation_identifier(
            issued.raw_token, provider=provider, confirmation_token="v1.k1.other"
        )
