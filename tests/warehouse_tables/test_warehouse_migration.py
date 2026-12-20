"""The warehouse branch's base revision: the pick lists, their lines, the packages and their lines.

The frozen DDL equals the declared tables; the upgrade runs only its recorded statements, with the refusal
function and the guards schema-qualified; empty books upgrade to head with the new tables empty and every
guard standing.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from erpclaw_warehouse import tables as t
from erpclaw_core.migrate import applied_revisions, core_head, upgrade

from conftest import drop_everything


VERSIONS = Path(t.__file__).parent / "migrations" / "versions"


def revision(name: str):
    path = VERSIONS / name
    spec = importlib.util.spec_from_file_location(f"warehouse_tables_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normal(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


NEW = ("warehouse_pick", "warehouse_pick_line", "warehouse_package", "warehouse_package_line")
BY_NAME = {table.name: table for table in t.TABLES}


def test_revision_identity_and_creates():
    rev = revision("warehouse_0001_picks_packages.py")
    assert (rev.revision, rev.down_revision, rev.branch_labels, rev.depends_on) == (
        "warehouse_0001", None, ("warehouse",), None)
    assert rev.creates == NEW
    assert [table.name for table in t.TABLES] == list(NEW)


def test_frozen_ddl_matches_declared_tables():
    rev = revision("warehouse_0001_picks_packages.py")
    assert len(rev.DDL) == len(NEW)
    for statement, name in zip(rev.DDL, NEW):
        assert statement.startswith(f"CREATE TABLE {name} ("), name
        rendered = str(CreateTable(BY_NAME[name]).compile(dialect=postgresql.dialect()))
        assert normal(statement) == normal(rendered), name


def test_upgrade_uses_only_recorded_ddl_and_schema_qualified_guards(monkeypatch):
    rev = revision("warehouse_0001_picks_packages.py")
    statements = []
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=lambda q: ReadResult())
    monkeypatch.setattr(rev.op, "get_bind", lambda: bind)
    monkeypatch.setattr(rev.op, "execute", statements.append)
    rev.upgrade()
    assert statements[:len(rev.DDL)] == list(rev.DDL)
    rest = statements[len(rev.DDL):]
    assert rest[0] == ('CREATE FUNCTION erpclaw_warehouse_refuse() RETURNS trigger LANGUAGE plpgsql '
                       'SET search_path = "book", pg_temp AS $$ '
                       "BEGIN RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP; END $$")
    guards = rest[1:]
    assert len(guards) == 2 * len(NEW)
    timings = {
        "warehouse_pick": f"BEFORE DELETE OR UPDATE OF {rev.PICK_COLUMNS}",
        "warehouse_pick_line": f"BEFORE DELETE OR UPDATE OF {rev.PICK_LINE_COLUMNS}",
        "warehouse_package": f"BEFORE DELETE OR UPDATE OF {rev.PACKAGE_COLUMNS}",
        "warehouse_package_line": "BEFORE UPDATE OR DELETE",
    }
    for name, no_change, no_truncate in zip(NEW, guards[:len(NEW)], guards[len(NEW):]):
        assert no_change == (f"CREATE TRIGGER {name}_no_change {timings[name]} ON \"book\".{name} FOR EACH ROW "
                             f"EXECUTE FUNCTION \"book\".erpclaw_warehouse_refuse()"), name
        assert no_truncate == (f"CREATE TRIGGER {name}_no_truncate BEFORE TRUNCATE ON \"book\".{name} "
                               f"FOR EACH STATEMENT EXECUTE FUNCTION \"book\".erpclaw_warehouse_refuse()"), name
    assert set(rev.PICK_COLUMNS.split(", ")) == {
        "id", "company_id", "number", "order_id", "order_number", "warehouse_id", "operation_key", "created_by",
        "created_at"}
    assert set(rev.PICK_LINE_COLUMNS.split(", ")) == {
        "id", "company_id", "pick_id", "line_no", "order_line_id", "item_id", "bin_id", "lot_id", "serial",
        "to_pick"}
    assert set(rev.PACKAGE_COLUMNS.split(", ")) == {
        "id", "company_id", "number", "pick_id", "kind", "barcode", "created_at"}
    bind.dialect.name = "sqlite"
    with pytest.raises(RuntimeError):
        rev.upgrade()
    with pytest.raises(NotImplementedError):
        rev.downgrade()


class ReadResult:
    def scalar_one(self):
        return '"book"'


def _triggers(conn, table: str) -> dict:
    rows = conn.execute(text("SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger "
                             "WHERE NOT tgisinternal AND tgrelid = CAST(:t AS regclass)"), {"t": table}).all()
    return {name: definition for name, definition in rows}


@pytest.mark.postgres_only("migration history")
def test_empty_books_upgrade_to_head_with_empty_new_tables_and_standing_guards(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        assert "warehouse_0001" not in applied_revisions(conn)
        assert set(NEW) - set(inspect(conn).get_table_names()) == set(NEW)
        upgrade(conn, "warehouse@head")
        assert "warehouse_0001" in applied_revisions(conn)
        names = set(inspect(conn).get_table_names())
        assert set(NEW) <= names
        for name in NEW:
            assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar() == 0, name
        for name in NEW:
            found = _triggers(conn, name)
            assert set(found) == {f"{name}_no_change", f"{name}_no_truncate"}, name
            assert "DELETE" in found[f"{name}_no_change"], name
            assert "UPDATE" in found[f"{name}_no_change"], name
        pick = _triggers(conn, "warehouse_pick")["warehouse_pick_no_change"]
        for column in ("number", "order_id", "created_by", "created_at"):
            assert column in pick, column
        assert "UPDATE OF" in pick and "status" not in pick.split("UPDATE OF")[1].split(" ON ")[0]


def test_model_column_order_matches_the_books_for_every_warehouse_table(engine):
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table in t.TABLES:
            assert [c["name"] for c in inspector.get_columns(table.name)] == [c.name for c in table.columns], table.name
