from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from twiggy_genie.commerce.errors import (
    AuthError,
    CommerceError,
    ConflictingFilterError,
    EtaCoordinatesRequiredError,
    LifecycleTransitionError,
    PolicyViolationError,
    ProfileMissingError,
)
from twiggy_genie.config import ConfigurationError
from twiggy_genie.mcp.context import MCPToolError
from twiggy_genie.services.errors import (
    CartItemNotFoundError,
    CartOwnershipError,
    ConfirmationInvalidError,
    OrderAlreadyCancelledError,
    OrderNotFoundError,
    P2ServiceError,
)


def _details(details: Any) -> dict[str, Any] | None:
    return details if isinstance(details, dict) else None


def _map_service_code(status: int, code: str) -> str:
    if code in {"policy_violation", "profile_immutable"}:
        return "policy_violation"
    if code == "confirmation_invalid":
        return "confirmation_error"
    if code in {"invalid_lifecycle_transition", "order_not_cancellable"}:
        return "lifecycle_conflict"
    if code in {"cart_not_found", "order_not_found"}:
        return "ownership_denied"
    if code in {"cart_item_not_found", "user_not_found"}:
        return "not_found"
    if code in {
        "invalid_quantity",
        "dish_unavailable",
        "mixed_restaurant",
        "empty_cart",
        "catalog_changed",
        "invalid_profile",
    }:
        return "invalid_input"
    if status == 404:
        return "not_found"
    if status == 409:
        return "lifecycle_conflict"
    return "internal_error"


def _validation_fields(exc: ValidationError) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        fields.append({"field": location, "message": str(error.get("msg", "invalid value"))})
    return fields


def to_mcp_error(exc: Exception) -> MCPToolError:
    if isinstance(exc, MCPToolError):
        return exc

    if isinstance(exc, AuthError):
        return MCPToolError("authentication_error", exc.message, details=_details(exc.details))

    if isinstance(exc, PolicyViolationError):
        return MCPToolError(
            "policy_violation",
            exc.message,
            details={**(_details(exc.details) or {}), "category": exc.category},
        )

    if isinstance(exc, ConflictingFilterError):
        return MCPToolError(
            "policy_violation",
            exc.message,
            details={**(_details(exc.details) or {}), "category": "diet"},
        )

    if isinstance(exc, ProfileMissingError):
        return MCPToolError("authentication_error", "User profile is not provisioned")

    if isinstance(exc, EtaCoordinatesRequiredError):
        return MCPToolError("invalid_input", exc.message, details=_details(exc.details))

    if isinstance(exc, LifecycleTransitionError):
        return MCPToolError("lifecycle_conflict", exc.message, details=_details(exc.details))

    if isinstance(exc, CommerceError):
        code = "invalid_input"
        if exc.status_code == 404:
            code = "not_found"
        elif exc.status_code == 403:
            code = "ownership_denied"
        elif exc.status_code == 409:
            code = "lifecycle_conflict"
        return MCPToolError(code, exc.message, details=_details(exc.details))

    if isinstance(exc, ConfirmationInvalidError):
        return MCPToolError("confirmation_error", "Invalid or expired confirmation")

    if isinstance(exc, (CartOwnershipError, OrderNotFoundError)):
        return MCPToolError(
            "ownership_denied", "Requested resource was not found or is not accessible"
        )

    if isinstance(exc, CartItemNotFoundError):
        return MCPToolError("not_found", "Cart item was not found")

    if isinstance(exc, OrderAlreadyCancelledError):
        return MCPToolError("lifecycle_conflict", "Order cannot be cancelled in its current state")

    if isinstance(exc, P2ServiceError):
        from twiggy_genie.api.errors import map_p2_error

        status, code, message, details = map_p2_error(exc)
        mapped = _map_service_code(status, code)
        if mapped == "internal_error":
            return MCPToolError("internal_error", "Internal server error")
        return MCPToolError(mapped, message, details=details)

    if isinstance(exc, SQLAlchemyError):
        from twiggy_genie.api.errors import map_db_error

        status, code, message, details = map_db_error(exc)
        mapped = _map_service_code(status, code)
        if mapped == "internal_error":
            return MCPToolError("internal_error", "Internal server error")
        return MCPToolError(mapped, message, details=details)

    if isinstance(exc, ValidationError):
        return MCPToolError(
            "invalid_input", "Invalid tool input", details={"fields": _validation_fields(exc)}
        )

    if isinstance(exc, RequestValidationError | HTTPException):
        code = "invalid_input"
        status = exc.status_code if isinstance(exc, HTTPException) else 422
        if status == 404:
            code = "not_found"
        elif status == 409:
            code = "lifecycle_conflict"
        elif status in {401, 403}:
            code = "ownership_denied"
        message = "Invalid tool input"
        if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
            message = exc.detail
        return MCPToolError(code, message)

    if isinstance(exc, ConfigurationError):
        return MCPToolError("internal_error", "Internal server error")

    if isinstance(exc, ValueError):
        return MCPToolError("invalid_input", "Invalid input")

    return MCPToolError("internal_error", "Internal server error")


def error_payload(exc: Exception) -> dict[str, Any]:
    mapped = to_mcp_error(exc)
    error: dict[str, Any] = {"code": mapped.code, "message": mapped.message}
    if mapped.details is not None:
        error["details"] = mapped.details
    return {"error": error}
