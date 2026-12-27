from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession


class P2ServiceError(Exception):
    code = "p2_error"


class UserNotFoundError(P2ServiceError):
    code = "user_not_found"


class CartOwnershipError(P2ServiceError):
    code = "cart_not_owned"


class CartItemNotFoundError(P2ServiceError):
    code = "cart_item_not_found"


class InvalidQuantityError(P2ServiceError):
    code = "invalid_quantity"


class DishUnavailableError(P2ServiceError):
    code = "dish_unavailable"


class MixedRestaurantError(P2ServiceError):
    code = "mixed_restaurant"


class EmptyCartError(P2ServiceError):
    code = "empty_cart"


class CatalogChangedError(P2ServiceError):
    code = "catalog_changed"


class ConfirmationInvalidError(P2ServiceError):
    code = "confirmation_invalid"


class OrderNotFoundError(P2ServiceError):
    code = "order_not_found"


class OrderAlreadyCancelledError(P2ServiceError):
    code = "order_not_cancellable"


class EmailAlreadyRegisteredError(P2ServiceError):
    code = "email_already_registered"


class ConfigurationError(P2ServiceError):
    code = "configuration_error"


_PREFIX_ERRORS: tuple[tuple[str, type[P2ServiceError]], ...] = (
    ("P2: user does not exist", UserNotFoundError),
    ("P2: cart not found or not owned by user", CartOwnershipError),
    ("P2: cart item not found", CartItemNotFoundError),
    ("P2: quantity must be positive", InvalidQuantityError),
    ("P2: restaurant is closed", DishUnavailableError),
    ("P2: restaurant ", DishUnavailableError),
    ("P2: dish ", DishUnavailableError),
    ("P2: cart belongs to a different restaurant", MixedRestaurantError),
    ("P2: cart is empty", EmptyCartError),
    ("P2: catalog approval changed", CatalogChangedError),
    ("P2: catalog price changed", CatalogChangedError),
    ("P2: invalid or expired confirmation", ConfirmationInvalidError),
    ("P2: invalid token format", ConfirmationInvalidError),
    ("P2: invalid confirmation token", ConfirmationInvalidError),
    ("P2: confirmation token hash is invalid", ConfirmationInvalidError),
    ("P2: confirmation key id is invalid", ConfirmationInvalidError),
    ("P2: order not found or not owned by user", OrderNotFoundError),
    ("P2: order cannot be cancelled", OrderAlreadyCancelledError),
    ("P2: cancellation timestamp precedes confirmation", OrderAlreadyCancelledError),
    ("P2: confirmation expiry is out of range", ConfigurationError),
    ("P2: email already registered", EmailAlreadyRegisteredError),
)


def translate_db_error(exc: SQLAlchemyError) -> P2ServiceError | None:
    text_values = [str(exc)]
    original = getattr(exc, "orig", None)
    if original is not None:
        text_values.append(str(original))
    for candidate in text_values:
        position = candidate.find("P2:")
        if position < 0:
            continue
        message = candidate[position:].strip()
        for prefix, error_type in _PREFIX_ERRORS:
            if message.startswith(prefix):
                return error_type(message)
        return P2ServiceError(message)
    return None


async def call_db_function(
    session: AsyncSession, sql: str, params: dict[str, Any]
) -> Any:
    try:
        result = await session.execute(text(sql), params)
        await session.commit()
        return result
    except SQLAlchemyError as exc:
        await session.rollback()
        translated = translate_db_error(exc)
        if translated is not None:
            raise translated from exc
        raise
