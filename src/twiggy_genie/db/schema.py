from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from twiggy_genie.db.base import Base

JSON_COLUMN = JSON().with_variant(JSONB, "postgresql")
MONEY_COLUMN = Numeric(10, 2)
LINE_TOTAL_COLUMN = Numeric(12, 2)


class RestaurantORM(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        Index("ix_restaurants_city_is_open", "city", "is_open"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    cuisine: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    lat: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    lng: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)
    open_hours: Mapped[str] = mapped_column(String(64), nullable=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_band: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    dishes: Mapped[list[DishORM]] = relationship(back_populates="restaurant")
    orders: Mapped[list[OrderORM]] = relationship(back_populates="restaurant")


class DishORM(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        UniqueConstraint("id", "restaurant_id", name="uq_dishes_id_restaurant_id"),
        Index("ix_dishes_restaurant_id", "restaurant_id"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", name="fk_dishes_restaurant_id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    veg_type: Mapped[str] = mapped_column(String(16), nullable=False)
    jain_friendly: Mapped[bool] = mapped_column(Boolean, nullable=False)
    spice_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    allergens: Mapped[list[str]] = mapped_column(JSON_COLUMN, nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    prep_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1), nullable=False)

    restaurant: Mapped[RestaurantORM] = relationship(back_populates="dishes")
    cart_items: Mapped[list[CartItemORM]] = relationship(
        back_populates="dish", primaryjoin="DishORM.id == CartItemORM.dish_id"
    )


class UserProfileORM(Base):
    __tablename__ = "user_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_user_profiles_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_user_profiles_user_id", ondelete="CASCADE"),
        nullable=True,
    )
    diet: Mapped[str] = mapped_column(String(16), nullable=False)
    allergens: Mapped[list[str]] = mapped_column(JSON_COLUMN, nullable=False)
    city: Mapped[str] = mapped_column(String(64), nullable=False)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    budget: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[UserORM | None] = relationship(back_populates="profile")


class EvaluationIntentORM(Base):
    __tablename__ = "evaluation_intents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user_profiles.id", name="fk_evaluation_intents_profile_id", ondelete="CASCADE"),
        nullable=False,
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    expect: Mapped[dict[str, object]] = mapped_column(JSON_COLUMN, nullable=False)


class UserORM(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    profile: Mapped[UserProfileORM | None] = relationship(back_populates="user", uselist=False)
    credentials: Mapped[UserCredentialORM | None] = relationship(
        back_populates="user", uselist=False
    )
    cart: Mapped[CartORM | None] = relationship(back_populates="user", uselist=False)
    orders: Mapped[list[OrderORM]] = relationship(back_populates="user")
    confirmations: Mapped[list[OrderConfirmationORM]] = relationship(back_populates="user")


class UserCredentialORM(Base):
    __tablename__ = "user_credentials"
    __table_args__ = (UniqueConstraint("email", name="uq_user_credentials_email"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_user_credentials_user_id", ondelete="CASCADE"),
        primary_key=True,
    )
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)

    user: Mapped[UserORM] = relationship(back_populates="credentials")


class CartORM(Base):
    __tablename__ = "carts"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_carts_user_id"),
        UniqueConstraint("id", "user_id", name="uq_carts_id_user_id"),
        UniqueConstraint("id", "restaurant_id", name="uq_carts_id_restaurant_id"),
        CheckConstraint("version >= 1", name="ck_carts_version_positive"),
        Index("ix_carts_restaurant_id", "restaurant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_carts_user_id", ondelete="CASCADE"),
        nullable=False,
    )
    restaurant_id: Mapped[str | None] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", name="fk_carts_restaurant_id", ondelete="RESTRICT"),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[UserORM] = relationship(back_populates="cart")
    restaurant: Mapped[RestaurantORM | None] = relationship()
    items: Mapped[list[CartItemORM]] = relationship(
        back_populates="cart",
        primaryjoin="CartORM.id == CartItemORM.cart_id",
        cascade="all, delete-orphan",
    )
    confirmations: Mapped[list[OrderConfirmationORM]] = relationship(
        back_populates="cart", primaryjoin="CartORM.id == OrderConfirmationORM.cart_id"
    )


class CartItemORM(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_id_dish_id"),
        CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_cart_items_unit_price_non_negative"),
        ForeignKeyConstraint(
            ["cart_id", "restaurant_id"],
            ["carts.id", "carts.restaurant_id"],
            name="fk_cart_items_cart_restaurant",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["dish_id", "restaurant_id"],
            ["dishes.id", "dishes.restaurant_id"],
            name="fk_cart_items_dish_restaurant",
            ondelete="RESTRICT",
        ),
        Index("ix_cart_items_dish_id", "dish_id"),
        Index("ix_cart_items_restaurant_id", "restaurant_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("carts.id", name="fk_cart_items_cart_id", ondelete="RESTRICT"),
        nullable=False,
    )
    dish_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("dishes.id", name="fk_cart_items_dish_id", ondelete="RESTRICT"),
        nullable=False,
    )
    restaurant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    name_at_add: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    cart: Mapped[CartORM] = relationship(
        back_populates="items", primaryjoin="CartItemORM.cart_id == CartORM.id"
    )
    dish: Mapped[DishORM] = relationship(
        back_populates="cart_items", primaryjoin="CartItemORM.dish_id == DishORM.id"
    )


class OrderConfirmationORM(Base):
    __tablename__ = "order_confirmations"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        UniqueConstraint("cart_id", "cart_version", name="uq_order_confirmations_cart_version"),
        UniqueConstraint("id", "user_id", name="uq_order_confirmations_id_user_id"),
        UniqueConstraint("id", "restaurant_id", name="uq_order_confirmations_id_restaurant_id"),
        ForeignKeyConstraint(
            ["cart_id", "user_id"],
            ["carts.id", "carts.user_id"],
            name="fk_order_confirmations_user_cart",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name="fk_order_confirmations_restaurant_id",
            ondelete="RESTRICT",
        ),
        CheckConstraint("cart_version >= 1", name="ck_order_confirmations_cart_version_positive"),
        CheckConstraint(
            "cart_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_order_confirmations_cart_fingerprint_hex",
        ),
        CheckConstraint(
            "token_hash ~ '^[0-9a-f]{64}$'", name="ck_order_confirmations_token_hash_hex"
        ),
        CheckConstraint(
            "key_id ~ '^[A-Za-z0-9_-]{1,64}$'", name="ck_order_confirmations_key_id_format"
        ),
        CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name="ck_order_confirmations_currency_format"
        ),
        CheckConstraint(
            "total_amount >= 0", name="ck_order_confirmations_total_amount_non_negative"
        ),
        CheckConstraint(
            "expires_at > created_at", name="ck_order_confirmations_expires_after_created"
        ),
        CheckConstraint(
            "used_at IS NULL OR used_at >= created_at",
            name="ck_order_confirmations_used_after_created",
        ),
        CheckConstraint(
            "revoked_at IS NULL OR revoked_at >= created_at",
            name="ck_order_confirmations_revoked_after_created",
        ),
        Index("ix_order_confirmations_user_id", "user_id"),
        Index("ix_order_confirmations_cart_id", "cart_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_order_confirmations_user_id", ondelete="RESTRICT"),
        nullable=False,
    )
    cart_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    restaurant_id: Mapped[str] = mapped_column(String(16), nullable=False)
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    cart_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="INR")
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[UserORM] = relationship(back_populates="confirmations")
    cart: Mapped[CartORM] = relationship(
        back_populates="confirmations", primaryjoin="OrderConfirmationORM.cart_id == CartORM.id"
    )
    orders: Mapped[list[OrderORM]] = relationship(
        back_populates="confirmation",
        primaryjoin="OrderConfirmationORM.id == OrderORM.confirmation_id",
    )


class OrderORM(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_orders_id_user_id"),
        CheckConstraint("status IN ('confirmed', 'cancelled')", name="ck_orders_status"),
        CheckConstraint("total_amount >= 0", name="ck_orders_total_amount_non_negative"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_orders_currency_format"),
        CheckConstraint(
            "(status = 'confirmed' AND cancelled_at IS NULL) "
            "OR (status = 'cancelled' AND cancelled_at IS NOT NULL)",
            name="ck_orders_cancellation_state",
        ),
        ForeignKeyConstraint(
            ["confirmation_id", "user_id"],
            ["order_confirmations.id", "order_confirmations.user_id"],
            name="fk_orders_confirmation_user",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["confirmation_id", "restaurant_id"],
            ["order_confirmations.id", "order_confirmations.restaurant_id"],
            name="fk_orders_confirmation_restaurant",
            ondelete="RESTRICT",
        ),
        Index("ix_orders_user_id", "user_id"),
        Index("ix_orders_restaurant_id", "restaurant_id"),
        Index("ix_orders_confirmation_id", "confirmation_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_orders_user_id", ondelete="RESTRICT"),
        nullable=False,
    )
    restaurant_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("restaurants.id", name="fk_orders_restaurant_id", ondelete="RESTRICT"),
        nullable=False,
    )
    confirmation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "order_confirmations.id", name="fk_orders_confirmation_id", ondelete="RESTRICT"
        ),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="confirmed")
    total_amount: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="INR")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[UserORM] = relationship(back_populates="orders")
    restaurant: Mapped[RestaurantORM] = relationship(back_populates="orders")
    items: Mapped[list[OrderItemORM]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    confirmation: Mapped[OrderConfirmationORM] = relationship(
        back_populates="orders",
        primaryjoin="OrderORM.confirmation_id == OrderConfirmationORM.id",
    )


class OrderLifecycleEventORM(Base):
    __tablename__ = "order_lifecycle_events"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED')",
            name="ck_order_lifecycle_events_status",
        ),
        ForeignKeyConstraint(
            ["order_id", "user_id"],
            ["orders.id", "orders.user_id"],
            name="fk_order_lifecycle_events_order_user",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("order_id", "step", name="uq_order_lifecycle_events_order_step"),
        UniqueConstraint("order_id", "status", name="uq_order_lifecycle_events_order_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OrderItemORM(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        CheckConstraint("line_total >= 0", name="ck_order_items_line_total_non_negative"),
        CheckConstraint(
            "line_total = quantity * unit_price", name="ck_order_items_line_total_matches"
        ),
        Index("ix_order_items_order_id", "order_id"),
        Index("ix_order_items_dish_id_snapshot", "dish_id_snapshot"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", name="fk_order_items_order_id", ondelete="RESTRICT"),
        nullable=False,
    )
    dish_id_snapshot: Mapped[str] = mapped_column(String(16), nullable=False)
    name_snapshot: Mapped[str] = mapped_column(String(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    line_total: Mapped[Decimal] = mapped_column(LINE_TOTAL_COLUMN, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[OrderORM] = relationship(back_populates="items")
