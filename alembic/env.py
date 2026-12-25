import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from twiggy_genie.config import get_database_url
from twiggy_genie.db import (
    CartItemORM,
    CartORM,
    DishORM,
    EvaluationIntentORM,
    OrderConfirmationORM,
    OrderItemORM,
    OrderORM,
    RestaurantORM,
    UserORM,
    UserProfileORM,
)
from twiggy_genie.db.base import Base

_MODELS = (
    CartItemORM,
    CartORM,
    DishORM,
    EvaluationIntentORM,
    OrderConfirmationORM,
    OrderItemORM,
    OrderORM,
    RestaurantORM,
    UserORM,
    UserProfileORM,
)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    try:
        return get_database_url()
    except RuntimeError:
        fallback = config.get_main_option("sqlalchemy.url")
        if not fallback:
            raise
        return get_database_url(fallback)


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
