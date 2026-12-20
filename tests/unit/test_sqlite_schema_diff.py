"""Schemas match after normalisation, core and plugins alike.

Literal DDL cannot match across editions. This test compares
normalized shapes instead: columns with their storage families,
primary keys, foreign keys, unique rules, checks and indexes with
partial flags. Checks keep their names in their SQLite spelling;
the only allowed difference is the boolean server-default form,
checked by name. The core tables prove it here, and every plugin
branch proves the same way, on books built through the plugin branch.
"""
from __future__ import annotations

import pytest
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint, Integer,
                        String, Text, UniqueConstraint, inspect, text)

from erpclaw_core import models as m
from erpclaw_core.db import _DecimalText, MoneyText, create_all, make_engine
from erpclaw_core.dialect import sqlite_check_sql
from erpclaw_core.migrate import upgrade_plugin
from erpclaw_core.plugins import REGISTRY, load_plugins

CORE_TABLES = sorted(table.name for table in m.metadata.tables.values()
                     if table.info.get("owner") == "core")


def _expected_storage(column):
    """(declared type, length) the builder contract gives this column on SQLite."""
    kind = column.type
    if isinstance(kind, Boolean):
        return ("BOOLEAN", None)
    if isinstance(kind, DateTime):
        return ("VARCHAR", 40)  # the UTC converter stores ISO text
    if isinstance(kind, Date):
        return ("DATE", None)
    if isinstance(kind, BigInteger):
        return ("BIGINT", None)
    if isinstance(kind, Integer):
        return ("INTEGER", None)
    if isinstance(kind, (MoneyText, _DecimalText)):
        return ("VARCHAR", 40)  # decimal text, exact as on PostgreSQL
    if isinstance(kind, Text):
        return ("TEXT", None)
    if isinstance(kind, String):
        return ("VARCHAR", kind.length)
    raise AssertionError(f"unmapped column type {kind!r} on {column.table.name}.{column.name}")


def _actual_storage(declared):
    """(declared type, length) read back from the SQLite catalogue."""
    text_value = str(declared).upper().strip()
    if "(" in text_value:
        name, _, rest = text_value.partition("(")
        return (name.strip(), int(rest.rstrip(")").strip() or 0) or None)
    return (text_value, None)


def _is_dropped(sqltext):
    return sqlite_check_sql(sqltext) is None


@pytest.fixture(scope="module")
def sqlite_core(tmp_path_factory):
    url = "sqlite:///" + str(tmp_path_factory.mktemp("core_schema") / "books.db")
    engine = make_engine(url, create=True)
    create_all(engine)  # core tables by owner filter, marks, seeds
    return engine


@pytest.fixture(scope="module")
def sqlite_all(tmp_path_factory):
    """Books with every plugin branch built, through the plugin branch."""
    url = "sqlite:///" + str(tmp_path_factory.mktemp("every_app") / "books.db")
    engine = make_engine(url, create=True)
    create_all(engine)  # core tables by owner filter, marks, seeds
    load_plugins()
    with engine.begin() as conn:
        for name in REGISTRY.order:
            plugin = REGISTRY.plugins[name]
            if plugin.migrations is not None:
                upgrade_plugin(conn, name)  # this branch at its head, stamps its head
    return engine


def _plugin_tables():
    load_plugins()
    return sorted(table.name for table in m.metadata.tables.values()
                  if table.info.get("owner") not in (None, "core"))


def _shape_problems(engine, table_names):
    """Normalized shape drift for these tables, as a list of plain sentences."""
    problems = []
    with engine.connect() as conn:
        insp = inspect(conn)
        actual_tables = {name for name in insp.get_table_names()
                         if name not in ("alembic_version", "sqlite_sequence")}
        wanted = set(table_names)
        if wanted - actual_tables:
            problems.append(f"tables missing in SQLite: {sorted(wanted - actual_tables)}")
        for table_name in table_names:
            if table_name not in actual_tables:
                continue
            table = m.metadata.tables[table_name]
            actual_columns = {col["name"]: col for col in insp.get_columns(table_name)}
            if set(actual_columns) != {col.name for col in table.columns}:
                problems.append(f"{table_name}: column names differ")
                continue
            for column in table.columns:
                declared = _actual_storage(actual_columns[column.name]["type"])
                expected = _expected_storage(column)
                if declared != expected:
                    problems.append(f"{table_name}.{column.name}: models {expected}, SQLite {declared}")
                if isinstance(column.type, Boolean) and column.server_default is not None:
                    raw_default = str(actual_columns[column.name]["default"] or "").strip()
                    if raw_default not in ("0", "1"):
                        problems.append(f"{table_name}.{column.name}: boolean default is {raw_default!r}, "
                                        "not the rewritten 0 or 1")
            expected_pk = tuple(col.name for col in table.columns if col.primary_key)
            actual_pk = tuple(insp.get_pk_constraint(table_name)["constrained_columns"] or ())
            if set(actual_pk) != set(expected_pk):
                problems.append(f"{table_name}: primary key {actual_pk} != {expected_pk}")
            expected_fks = set()
            for constraint in table.constraints:
                if isinstance(constraint, ForeignKeyConstraint):
                    expected_fks.add((
                        tuple(element.parent.name for element in constraint.elements),
                        constraint.elements[0].column.table.name,
                        tuple(element.column.name for element in constraint.elements)))
            actual_fks = {(tuple(fk["constrained_columns"]), fk["referred_table"],
                           tuple(fk["referred_columns"])) for fk in insp.get_foreign_keys(table_name)}
            if actual_fks != expected_fks:
                problems.append(f"{table_name}: foreign keys differ: "
                                f"only in models {sorted(expected_fks - actual_fks)}, "
                                f"only in SQLite {sorted(actual_fks - expected_fks)}")
            deferred = {c.name: tuple(col.name for col in c.columns)
                        for c in table.constraints if isinstance(c, UniqueConstraint)
                        and c.dialect_options.get("postgresql", {}).get("nulls_not_distinct")}
            expected_uniques = {(tuple(col.name for col in c.columns))
                                for c in table.constraints if isinstance(c, UniqueConstraint)
                                and c.name not in deferred}
            actual_uniques = {(tuple(u["column_names"])) for u in insp.get_unique_constraints(table_name)}
            if actual_uniques != expected_uniques:
                problems.append(f"{table_name}: uniques differ: "
                                f"only in models {sorted(expected_uniques - actual_uniques)}, "
                                f"only in SQLite {sorted(actual_uniques - expected_uniques)}")
            expected_checks = {c.name for c in table.constraints
                               if isinstance(c, CheckConstraint) and not _is_dropped(c.sqltext)}
            actual_checks = {check["name"] for check in insp.get_check_constraints(table_name)}
            if actual_checks != expected_checks:
                problems.append(f"{table_name}: kept checks differ: "
                                f"only in models {sorted(expected_checks - actual_checks)}, "
                                f"only in SQLite {sorted(actual_checks - expected_checks)}")
            dropped_names = {c.name for c in table.constraints
                             if isinstance(c, CheckConstraint) and _is_dropped(c.sqltext)}
            survived = dropped_names & actual_checks
            if survived:
                problems.append(f"{table_name}: dropped checks survived in SQLite: {sorted(survived)}")
            expected_indexes = {(ix.name, tuple(col.name for col in ix.columns), bool(ix.unique),
                                 ix.dialect_options.get("postgresql", {}).get("where") is not None)
                                for ix in table.indexes}
            expected_indexes |= {(name, cols, True, False) for name, cols in deferred.items()}
            actual_indexes = {(ix["name"], deferred.get(ix["name"], tuple(ix["column_names"])),
                               bool(ix["unique"]),
                               ix["dialect_options"].get("sqlite_where") is not None)
                              for ix in insp.get_indexes(table_name)}
            for name, cols in deferred.items():
                present = conn.execute(
                    text("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = :n"),
                    {"n": name}).first()
                if present:
                    actual_indexes.add((name, cols, True, False))
            for index in table.indexes:
                if not index.dialect_options["postgresql"].get("nulls_not_distinct"):
                    continue
                made = conn.execute(text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :n"),
                                    {"n": index.name}).scalar()
                nullable = [col.name for col in index.columns if col.nullable]
                if made and all(f"coalesce({col}, '')" in made for col in nullable):  # NULLs read as equal
                    actual_indexes.add((index.name, tuple(col.name for col in index.columns), bool(index.unique),
                                        " WHERE " in made))
            if actual_indexes != expected_indexes:
                problems.append(f"{table_name}: indexes differ: "
                                f"only in models {sorted(expected_indexes - actual_indexes, key=str)}, "
                                f"only in SQLite {sorted(actual_indexes - expected_indexes, key=str)}")
    return problems


def test_core_schema_shapes_match_after_normalisation(sqlite_core):
    problems = _shape_problems(sqlite_core, CORE_TABLES)
    with sqlite_core.connect() as conn:
        extra = {name for name in inspect(conn).get_table_names()
                 if name not in ("alembic_version", "sqlite_sequence")} - set(CORE_TABLES)
    if extra:
        problems.append(f"tables differ: only in SQLite {sorted(extra)}")
    assert problems == [], "schema drift:\n" + "\n".join(problems)


def test_plugin_schema_shapes_match_after_normalisation(sqlite_all):
    """Every plugin branch matches its models, normalized."""
    plugin_tables = _plugin_tables()
    assert plugin_tables, "the census found plugin tables; an empty list would mean no compare"
    load_plugins()
    for name, plugin in REGISTRY.plugins.items():
        if name == "core":
            continue
        assert set(plugin.manifest.owned_tables) <= set(plugin_tables), (
            f"{name}: declared tables not marked with this owner in the models")
    problems = _shape_problems(sqlite_all, plugin_tables)
    assert problems == [], "schema drift:\n" + "\n".join(problems)


def test_dropped_checks_are_exactly_the_postgresql_only_ones(sqlite_core):
    """Every core check is carried in its SQLite spelling; none drops."""
    dropped = [(table.name, check.name) for table in m.metadata.tables.values()
               if table.info.get("owner") == "core"
               for check in table.constraints
               if isinstance(check, CheckConstraint) and _is_dropped(check.sqltext)]
    assert dropped == [], f"core checks the dialect cannot carry: {dropped}"
    with sqlite_core.connect() as conn:
        insp = inspect(conn)
        for table_name in CORE_TABLES:
            present = {check["name"] for check in insp.get_check_constraints(table_name)}
            for dropped_table, dropped_name in dropped:
                if dropped_table == table_name:
                    assert dropped_name not in present, f"{dropped_name} survived on {table_name}"


def test_plugin_dropped_checks_are_exactly_the_postgresql_only_ones(sqlite_all):
    """Every plugin check is carried in its SQLite spelling; none drops."""
    load_plugins()
    plugin_tables = _plugin_tables()
    dropped = [(table.name, check.name) for table in m.metadata.tables.values()
               if table.info.get("owner") not in (None, "core")
               for check in table.constraints
               if isinstance(check, CheckConstraint) and _is_dropped(check.sqltext)]
    assert dropped == [], f"plugin checks the dialect cannot carry: {dropped}"
    with sqlite_all.connect() as conn:
        insp = inspect(conn)
        for table_name in plugin_tables:
            present = {check["name"] for check in insp.get_check_constraints(table_name)}
            for dropped_table, dropped_name in dropped:
                if dropped_table == table_name:
                    assert dropped_name not in present, f"{dropped_name} survived on {table_name}"
