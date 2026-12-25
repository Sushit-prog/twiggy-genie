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
    cart_items: Mapped[list[CartItemORM]] = relationship(back_populates="dish")
    order_items: Mapped[list[OrderItemORM]] = relationship(back_populates="dish")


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
    cart: Mapped[CartORM | None] = relationship(back_populates="user", uselist=False)
    orders: Mapped[list[OrderORM]] = relationship(back_populates="user")
    confirmations: Mapped[list[OrderConfirmationORM]] = relationship(back_populates="user")


class CartORM(Base):
    __tablename__ = "carts"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_carts_user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_carts_user_id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[UserORM] = relationship(back_populates="cart")
    items: Mapped[list[CartItemORM]] = relationship(
        back_populates="cart", cascade="all, delete-orphan"
    )


class CartItemORM(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_id_dish_id"),
        CheckConstraint("quantity > 0", name="ck_cart_items_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_cart_items_unit_price_non_negative"),
        Index("ix_cart_items_dish_id", "dish_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("carts.id", name="fk_cart_items_cart_id", ondelete="CASCADE"),
        nullable=False,
    )
    dish_id: Mapped[str] = mapped_column(
        String(16),
        ForeignKey("dishes.id", name="fk_cart_items_dish_id", ondelete="RESTRICT"),
        nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    cart: Mapped[CartORM] = relationship(back_populates="items")
    dish: Mapped[DishORM] = relationship(back_populates="cart_items")


class OrderORM(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_orders_id_user_id"),
        CheckConstraint("total_amount >= 0", name="ck_orders_total_amount_non_negative"),
        Index("ix_orders_user_id", "user_id"),
        Index("ix_orders_restaurant_id", "restaurant_id"),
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
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="pending")
    total_amount: Mapped[Decimal] = mapped_column(MONEY_COLUMN, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default="INR")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[UserORM] = relationship(back_populates="orders")
    restaurant: Mapped[RestaurantORM] = relationship(back_populates="orders")
    items: Mapped[list[OrderItemORM]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    confirmation: Mapped[OrderConfirmationORM | None] = relationship(
        back_populates="order",
        uselist=False,
        cascade="all, delete-orphan",
        overlaps="confirmations",
    )


class OrderItemORM(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        CheckConstraint("line_total >= 0", name="ck_order_items_line_total_non_negative"),
        Index("ix_order_items_order_id", "order_id"),
        Index("ix_order_items_dish_id", "dish_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("orders.id", name="fk_order_items_order_id", ondelete="CASCADE"),
        nullable=False,
    )
    dish_id: Mapped[str | None] = mapped_column(
        String(16),
        ForeignKey("dishes.id", name="fk_order_items_dish_id", ondelete="SET NULL"),
        nullable=True,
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
    dish: Mapped[DishORM | None] = relationship(back_populates="order_items")


class OrderConfirmationORM(Base):
    __tablename__ = "order_confirmations"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_order_confirmations_order_id"),
        UniqueConstraint("token_hash", name="uq_order_confirmations_token_hash"),
        ForeignKeyConstraint(
            ["order_id", "user_id"],
            ["orders.id", "orders.user_id"],
            name="fk_order_confirmations_order_user",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "expires_at > created_at", name="ck_order_confirmations_expires_after_created"
        ),
        Index("ix_order_confirmations_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_order_confirmations_user_id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[OrderORM] = relationship(
        back_populates="confirmation", overlaps="confirmations"
    )
    user: Mapped[UserORM] = relationship(
        back_populates="confirmations", overlaps="confirmation,order"
    )
