from __future__ import annotations

import re

import pytest
from alembic import command
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from twiggy_genie.db import Base
from twiggy_genie.db.cli import _alembic_config

_DIALECT = postgresql.dialect()
_TABLE_STMT = re.compile(
    r"^(?:CREATE TABLE (?P<create>\w+) \(|"
    r"DROP TABLE (?:IF EXISTS )?(?P<drop>\w+)|"
    r"ALTER TABLE (?:ONLY )?(?:(?P<schema>\w+)\.)?(?P<alter>\w+)\s+"
    r"(?P<alter_op>ADD|DROP CONSTRAINT)\s+)",
    re.MULTILINE,
)
_INDEX_STMT = re.compile(
    r"^(?:CREATE (?:UNIQUE )?INDEX (?P<create>\w+)|"
    r"DROP INDEX (?:IF EXISTS )?(?P<drop>\w+))"
)


def _normalize(line: str) -> str:
    collapsed = " ".join(line.strip().rstrip(";,").split())
    collapsed = collapsed.replace("public.", "")
    return re.sub(r"\s*\(", "(", collapsed)


def _final_table_definitions(sql: str) -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    for match in _TABLE_STMT.finditer(sql):
        if match.group("create") is not None:
            name = match.group("create")
            end = sql.index("\n)", match.end())
            tables[name] = {
                _normalize(line) for line in sql[match.end() : end].splitlines() if line.strip()
            }
        elif match.group("drop") is not None:
            tables.pop(match.group("drop"), None)
        else:
            name = match.group("alter")
            if name not in tables:
                continue
            op = match.group("alter_op")
            statement = sql[match.end() :].split(";", 1)[0]
            normalized = _normalize(statement)
            if normalized.startswith("COLUMN "):
                normalized = normalized[len("COLUMN ") :]
            if op == "DROP CONSTRAINT":
                name_only = normalized.split()[0].strip('"')
                tables[name].discard(f"CONSTRAINT {name_only}")
                prefix = f"CONSTRAINT {name_only} "
                tables[name] = {item for item in tables[name] if not item.startswith(prefix)}
            else:
                tables[name].add(normalized)
    return tables


def _final_index_statements(sql: str) -> set[str]:
    indexes: dict[str, str] = {}
    for line in sql.splitlines():
        match = _INDEX_STMT.match(line.strip())
        if match is None:
            continue
        if match.group("create") is not None:
            indexes[match.group("create")] = _normalize(line)
        else:
            indexes.pop(match.group("drop"), None)
    return set(indexes.values())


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

    migration_tables = _final_table_definitions(migration_sql)
    assert "alembic_version" in migration_tables
    del migration_tables["alembic_version"]
    assert migration_tables == _final_table_definitions(metadata_sql)
    assert _final_index_statements(migration_sql) == _final_index_statements(metadata_sql)
