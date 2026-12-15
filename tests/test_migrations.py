"""The Flyway SQL in db/migration and the SQLAlchemy models must describe the
same tables. This reads the migrations (no database needed) and compares
tables, columns, types, NOT NULL, indexes and constraint names."""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy.dialects import postgresql

from app.db import Base

MIGRATIONS = Path(__file__).resolve().parent.parent / "db" / "migration"
PG = postgresql.dialect()

_TYPE_ALIASES = {
    "BIGSERIAL": "BIGINT",
    "SERIAL": "INTEGER",
    "TIMESTAMPTZ": "TIMESTAMP WITH TIME ZONE",
    "INT": "INTEGER",
    "BOOL": "BOOLEAN",
}


# name, type (DOUBLE PRECISION is two words; NUMERIC(18, 4) has a size), rest
_COLUMN = r"(\w+)\s+([A-Z]+(?: PRECISION)?(?:\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\))?)(.*)"


def _norm_type(text: str) -> str:
    text = re.sub(r"\s+", " ", text.strip().upper())
    text = re.sub(r"\s*,\s*", ",", text)
    return _TYPE_ALIASES.get(text, text)


def _sql() -> str:
    files = sorted(
        MIGRATIONS.glob("V*__*.sql"),
        key=lambda p: [int(x) for x in p.name[1:].split("__")[0].split("_")],
    )
    assert files, "no Flyway migrations found"
    text = "\n".join(p.read_text(encoding="utf-8") for p in files)
    return re.sub(r"--[^\n]*", "", text)


def _parse(sql: str):
    tables: dict[str, dict[str, tuple[str, bool]]] = {}
    constraints: set[str] = set()
    for name, body in re.findall(r"CREATE TABLE (\w+)\s*\((.*?)\n\);", sql, re.S):
        columns = {}
        for line in body.splitlines():
            line = line.strip().rstrip(",")
            if not line or line.startswith("REFERENCES"):
                continue
            if line.startswith("CONSTRAINT"):
                constraints.add(line.split()[1])
                continue
            match = re.match(_COLUMN, line)
            assert match, f"cannot parse column line in {name}: {line!r}"
            col, type_, rest = match.groups()
            columns[col] = (_norm_type(type_), "NOT NULL" in rest.upper())
        tables[name] = columns
    indexes = set(re.findall(r"CREATE (?:UNIQUE )?INDEX (\w+)", sql))
    return tables, indexes, constraints


def test_migrations_match_models():
    tables, indexes, constraints = _parse(_sql())

    assert set(tables) == set(Base.metadata.tables), "tables differ"

    for table in Base.metadata.sorted_tables:
        expected = {
            c.name: (_norm_type(c.type.compile(dialect=PG)), not c.nullable) for c in table.columns
        }
        assert tables[table.name] == expected, f"columns of {table.name} differ"

    model_indexes = {i.name for t in Base.metadata.tables.values() for i in t.indexes}
    assert indexes == model_indexes, "indexes differ"

    model_constraints = {
        c.name
        for t in Base.metadata.tables.values()
        for c in t.constraints
        if c.name and not c.name.startswith("ck_")
    }
    assert constraints == model_constraints, "constraint names differ"


def test_migration_file_names_follow_flyway_rules():
    for path in MIGRATIONS.iterdir():
        assert re.fullmatch(r"V\d+(_\d+)*__[a-z0-9_]+\.sql", path.name), path.name
