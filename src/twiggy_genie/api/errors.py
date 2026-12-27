from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from twiggy_genie.commerce.errors import (
    CommerceError,
    PolicyViolationError,
)
from twiggy_genie.services.errors import (
    CartItemNotFoundError,
    CartOwnershipError,
    CatalogChangedError,
    ConfirmationInvalidError,
    DishUnavailableError,
    EmailAlreadyRegisteredError,
    EmptyCartError,
    InvalidQuantityError,
    MixedRestaurantError,
    OrderAlreadyCancelledError,
    OrderNotFoundError,
    P2ServiceError,
    UserNotFoundError,
)


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        payload["details"] = details
    return payload


_P2_MAPPING: tuple[tuple[type[P2ServiceError], int, str, str], ...] = (
    (UserNotFoundError, 404, "user_not_found", "User does not exist"),
    (CartOwnershipError, 404, "cart_not_found", "Cart not found"),
    (CartItemNotFoundError, 404, "cart_item_not_found", "Cart item not found"),
    (InvalidQuantityError, 422, "invalid_quantity", "Quantity must be positive"),
    (DishUnavailableError, 422, "dish_unavailable", "Dish or restaurant is unavailable"),
    (MixedRestaurantError, 422, "mixed_restaurant", "Cart items must come from one restaurant"),
    (EmptyCartError, 422, "empty_cart", "Cart is empty"),
    (CatalogChangedError, 422, "catalog_changed", "Catalog changed; refresh your cart"),
    (ConfirmationInvalidError, 422, "confirmation_invalid", "Invalid or expired confirmation"),
    (OrderNotFoundError, 404, "order_not_found", "Order not found"),
    (OrderAlreadyCancelledError, 409, "order_not_cancellable", "Order cannot be cancelled"),
    (EmailAlreadyRegisteredError, 409, "email_already_registered", "Email is already registered"),
)


def map_p2_error(exc: P2ServiceError) -> tuple[int, str, str, dict[str, Any] | None]:
    message = str(exc)
    if "P2: cart policy violation (diet)" in message:
        return 422, "policy_violation", "Cart violates your diet policy", {"category": "diet"}
    if "P2: cart policy violation (allergen)" in message:
        return (
            422,
            "policy_violation",
            "Cart contains a configured allergen",
            {"category": "allergen"},
        )
    if "P2: cart policy violation (budget)" in message:
        return 422, "policy_violation", "Cart exceeds your budget", {"category": "budget"}
    if "P2: cart policy violation" in message:
        return 422, "policy_violation", "Cart violates your profile policy", None
    if (
        "P2: invalid lifecycle transition" in message
        or "P2: invalid lifecycle target status" in message
    ):
        return 409, "invalid_lifecycle_transition", "Invalid lifecycle transition", None
    if "P2: user profile is immutable" in message:
        return 409, "profile_immutable", "Profile cannot be changed", None
    if "P2: invalid eval " in message or "P2: invalid profile " in message:
        return 422, "invalid_profile", "Invalid profile", None
    if "P2: invalid email" in message:
        return 422, "invalid_request", "Invalid email", None
    if "P2: order lifecycle state missing" in message:
        return 409, "invalid_lifecycle_transition", "Order lifecycle state missing", None
    for error_type, status, code, public_message in _P2_MAPPING:
        if isinstance(exc, error_type):
            return status, code, public_message, None
    return 422, "commerce_error", "Request could not be completed", None


def map_db_error(exc: SQLAlchemyError) -> tuple[int, str, str, dict[str, Any] | None]:
    orig = getattr(exc, "orig", None)
    return map_p2_error(P2ServiceError(str(orig or exc)))


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(CommerceError)
    async def commerce_error_handler(_request: Request, exc: CommerceError) -> JSONResponse:
        code = exc.code
        details = exc.details if isinstance(exc.details, dict) else None
        if isinstance(exc, PolicyViolationError):
            code = "policy_violation"
            details = {**(details or {}), "category": exc.category}
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(code, exc.message, details),
        )

    @app.exception_handler(P2ServiceError)
    async def p2_error_handler(_request: Request, exc: P2ServiceError) -> JSONResponse:
        status, code, message, details = map_p2_error(exc)
        return JSONResponse(status_code=status, content=error_body(code, message, details))

    @app.exception_handler(SQLAlchemyError)
    async def db_error_handler(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
        status, code, message, details = map_db_error(exc)
        return JSONResponse(status_code=status, content=error_body(code, message, details))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = [
            {
                "field": ".".join(str(part) for part in err.get("loc", ()) if part != "body"),
                "message": err.get("msg", "invalid value"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_body("invalid_request", "Request validation failed", {"fields": fields}),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            404: "not_found",
            405: "method_not_allowed",
        }.get(exc.status_code, "http_error")
        message = str(exc.detail) if exc.status_code < 500 else "Request failed"
        return JSONResponse(status_code=exc.status_code, content=error_body(code, message))

    @app.exception_handler(Exception)
    async def unhandled_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500, content=error_body("internal_error", "Internal server error")
        )
