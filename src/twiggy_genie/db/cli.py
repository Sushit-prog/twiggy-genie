from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from twiggy_genie.config import PROJECT_ROOT, get_app_database_url
from twiggy_genie.data.loader import DatasetLoadError
from twiggy_genie.data.validation import DatasetValidationError
from twiggy_genie.db.schema import RestaurantORM
from twiggy_genie.db.seed import seed_catalog
from twiggy_genie.db.session import session_scope


def _alembic_config() -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    config.set_main_option("prepend_sys_path", str(PROJECT_ROOT / "src"))
    config.set_main_option("path_separator", "os")
    return config


def _init_db() -> int:
    try:
        command.upgrade(_alembic_config(), "head")
    except (RuntimeError, ValueError, SQLAlchemyError) as exc:
        print(f"Database initialization failed: {exc}", file=sys.stderr)
        return 2
    print("Database schema is up to date (head).")
    return 0


async def _seed_db(data_dir: Path | None) -> int:
    try:
        async with session_scope() as session:
            result = await seed_catalog(session, root=data_dir)
    except (
        DatasetLoadError,
        DatasetValidationError,
        RuntimeError,
        ValueError,
        SQLAlchemyError,
    ) as exc:
        print(f"Catalog seeding failed: {exc}", file=sys.stderr)
        return 2
    print(
        f"Catalog seeded: {result.restaurants_inserted} restaurants inserted, "
        f"{result.restaurants_updated} restaurants updated, "
        f"{result.dishes_inserted} dishes inserted, {result.dishes_updated} dishes updated."
    )
    return 0


async def _smoke_db() -> int:
    try:
        async with session_scope(get_app_database_url()) as session:
            row = (await session.execute(select(RestaurantORM.id).limit(1))).first()
        if row is None:
            print("Smoke test failed: no rows in restaurants", file=sys.stderr)
            return 2
    except (RuntimeError, ValueError, SQLAlchemyError):
        print("Smoke test failed.", file=sys.stderr)
        return 2
    print("Smoke test OK: read 1 row from restaurants")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage the Twiggy Genie PostgreSQL database.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Apply Alembic migrations up to head.")
    seed_parser = subparsers.add_parser("seed", help="Idempotently seed restaurants and dishes.")
    seed_parser.add_argument(
        "--data-dir", type=Path, default=None, help="Dataset directory override."
    )
    subparsers.add_parser("smoke", help="Read one restaurants row via APP_DATABASE_URL.")

    args = parser.parse_args(argv)
    if args.command == "init":
        return _init_db()
    if args.command == "smoke":
        return asyncio.run(_smoke_db())
    return asyncio.run(_seed_db(args.data_dir))


if __name__ == "__main__":
    raise SystemExit(main())
