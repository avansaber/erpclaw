"""The stock tables' seventh revision: bins, their stock, the bin on a voucher line and the bin target.

The frozen DDL equals the declared tables; the changed tables gain nullable columns only, so old rows
stay valid, and the barcode's item turns nullable with old rows still naming an item; empty books
upgrade to head with the new tables empty and every guard standing.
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

from erpclaw_stock import tables as t
from erpclaw_core.migrate import applied_revisions, core_head, upgrade

from conftest import drop_everything


VERSIONS = Path(t.__file__).parent / "migrations" / "versions"


def revision(name: str):
    path = VERSIONS / name
    spec = importlib.util.spec_from_file_location(f"bin_tables_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normal(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


NEW = ("stock_bin", "stock_bin_stock")
BY_NAME = {table.name: table for table in t.TABLES}


def test_revision_identity_and_creates():
    rev = revision("stock_0007_bins.py")
    assert (rev.revision, rev.down_revision, rev.branch_labels, rev.depends_on) == (
        "stock_0007", "stock_0006", None, None)
    assert rev.creates == NEW
    assert [table.name for table in t.TABLES[24:26]] == list(NEW)


def test_frozen_ddl_matches_declared_tables():
    rev = revision("stock_0007_bins.py")
    assert len(rev.DDL) == len(NEW)
    for statement, name in zip(rev.DDL, NEW):
        assert statement.startswith(f"CREATE TABLE {name} ("), name
        rendered = str(CreateTable(BY_NAME[name]).compile(dialect=postgresql.dialect()))
        assert normal(statement) == normal(rendered), name


def test_alters_add_nullable_bins_and_the_model_constraints():
    rev = revision("stock_0007_bins.py")
    rendered = {}
    for table in (t.voucher_line, t.barcode):
        sql = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        for line in sql.splitlines():
            found = re.match(r"\s*CONSTRAINT (\w+) (.*?),?\s*$", line)
            if found:
                rendered[found.group(1)] = f"{found.group(1)} {found.group(2)}"
    old = revision("stock_0005_lots_moves_counts.py")
    old_ddl = "\n".join(old.DDL)
    assert "item_id VARCHAR(36) NOT NULL" in old_ddl  # the barcode's item was required
    assert BY_NAME["stock_barcode"].c["item_id"].nullable
    kinds = {"column": 0, "add": 0, "drop_not_null": 0}
    for statement in rev.ALTERS:
        found = re.fullmatch(r"ALTER TABLE (\w+) (ADD COLUMN (\w+) ([\w() ]+)"
                             r"|ADD CONSTRAINT (\w+) (.*)|ALTER COLUMN (\w+) DROP NOT NULL)", statement)
        assert found, statement
        table, column, dtype, added, sql, dropped = found.group(1, 3, 4, 5, 6, 7)
        if column:
            kinds["column"] += 1
            assert column == "bin_id" and BY_NAME[table].c[column].nullable, statement
            compiled = str(BY_NAME[table].c[column].type.compile(dialect=postgresql.dialect()))
            assert dtype == compiled, statement
        elif added:
            kinds["add"] += 1
            assert rendered[added] == f"{added} {sql}", statement
        else:
            kinds["drop_not_null"] += 1
            assert (table, dropped) == ("stock_barcode", "item_id"), statement
    assert kinds == {"column": 2, "add": 3, "drop_not_null": 1}
    added = [re.fullmatch(r"ALTER TABLE \w+ ADD CONSTRAINT (\w+) .*", s).group(1)
             for s in rev.ALTERS if "ADD CONSTRAINT" in s]
    assert added == ["fk_stock_voucher_line_bin", "fk_stock_barcode_bin", "ck_stock_barcode_target"]


def test_upgrade_uses_only_recorded_ddl_and_schema_qualified_guards(monkeypatch):
    rev = revision("stock_0007_bins.py")
    statements = []
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=lambda q: ReadResult())
    monkeypatch.setattr(rev.op, "get_bind", lambda: bind)
    monkeypatch.setattr(rev.op, "execute", statements.append)
    rev.upgrade()
    head = len(rev.DDL) + len(rev.ALTERS)
    assert statements[:len(rev.DDL)] == list(rev.DDL)
    assert statements[len(rev.DDL):head] == list(rev.ALTERS)
    guards = statements[head:]
    assert guards == [
        "CREATE TRIGGER stock_bin_no_change BEFORE DELETE OR UPDATE OF id, company_id, warehouse_id, kind, "
        'created_at ON "book".stock_bin FOR EACH ROW EXECUTE FUNCTION "book".erpclaw_stock_refuse()',
        'CREATE TRIGGER stock_bin_no_truncate BEFORE TRUNCATE ON "book".stock_bin FOR EACH STATEMENT '
        'EXECUTE FUNCTION "book".erpclaw_stock_refuse()',
        "CREATE TRIGGER stock_bin_stock_no_change BEFORE DELETE OR UPDATE OF id, company_id, bin_id, item_id "
        'ON "book".stock_bin_stock FOR EACH ROW EXECUTE FUNCTION "book".erpclaw_stock_refuse()',
        'CREATE TRIGGER stock_bin_stock_no_truncate BEFORE TRUNCATE ON "book".stock_bin_stock FOR EACH STATEMENT '
        'EXECUTE FUNCTION "book".erpclaw_stock_refuse()',
    ]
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
        upgrade(conn, "stock_0006")
        assert "stock_0006" in applied_revisions(conn)
        assert "stock_0007" not in applied_revisions(conn)
        assert set(NEW) - set(inspect(conn).get_table_names()) == set(NEW)
        upgrade(conn, "stock_0007")
        assert "stock_0007" in applied_revisions(conn)
        upgrade(conn, "stock@head")
        assert "stock_0011" in applied_revisions(conn)
        names = set(inspect(conn).get_table_names())
        assert set(NEW) <= names
        for name in NEW:
            assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar() == 0, name
        for name in NEW:
            found = _triggers(conn, name)
            assert set(found) == {f"{name}_no_change", f"{name}_no_truncate"}, name
            assert "DELETE OR UPDATE" in found[f"{name}_no_change"], name
            assert "UPDATE OF" in found[f"{name}_no_change"], name


def test_model_column_order_matches_the_books_for_new_and_changed_tables(engine):
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table in (t.bin, t.bin_stock, t.voucher_line, t.barcode):
            assert [c["name"] for c in inspector.get_columns(table.name)] == [
                c.name for c in table.columns], table.name
