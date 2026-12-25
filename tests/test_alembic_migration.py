from __future__ import annotations

import re

import pytest
from alembic import command
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from twiggy_genie.db import Base
from twiggy_genie.db.cli import _alembic_config

_DIALECT = postgresql.dialect()


def _normalize_definitions(sql: str) -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    for match in re.finditer(r"CREATE TABLE (\w+) \((.*?)\n\)", sql, re.DOTALL):
        lines = {
            " ".join(line.strip().rstrip(",").split())
            for line in match.group(2).splitlines()
            if line.strip()
        }
        tables[match.group(1)] = lines
    return tables


def _index_statements(sql: str) -> set[str]:
    return {
        " ".join(line.strip().rstrip(";").split())
        for line in sql.splitlines()
        if re.match(r"CREATE (?:UNIQUE )?INDEX \w+", line.strip())
    }


def test_initial_migration_matches_sqlalchemy_metadata(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    command.upgrade(_alembic_config(), "head", sql=True)

    migration_sql = capsys.readouterr().out
    metadata_sql = "\n".join(
        str(CreateTable(table).compile(dialect=_DIALECT))
        for table in Base.metadata.sorted_tables
    )
    metadata_sql += "\n" + "\n".join(
        str(CreateIndex(index).compile(dialect=_DIALECT))
        for table in Base.metadata.sorted_tables
        for index in table.indexes
    )

    migration_tables = _normalize_definitions(migration_sql)
    assert "alembic_version" in migration_tables
    del migration_tables["alembic_version"]
    assert migration_tables == _normalize_definitions(metadata_sql)
    assert _index_statements(migration_sql) == _index_statements(metadata_sql)
