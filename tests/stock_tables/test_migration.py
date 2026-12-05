"""The stock tables' fifth revision: lots, serials, moves, requests, count plans, barcodes and categories.

The frozen DDL equals the declared tables; the changed tables gain nullable columns only, so old rows stay valid;
empty books upgrade to head with the new tables empty and every guard standing.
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
    spec = importlib.util.spec_from_file_location(f"stock_tables_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normal(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


NEW = ("stock_lot", "stock_serial", "stock_request", "stock_request_line", "stock_move", "stock_count_plan",
       "stock_count_line", "stock_barcode", "stock_category", "stock_category_item")
BY_NAME = {table.name: table for table in t.TABLES}


def test_revision_identity_and_creates():
    rev = revision("stock_0005_lots_moves_counts.py")
    assert (rev.revision, rev.down_revision, rev.branch_labels, rev.depends_on) == (
        "stock_0005", "stock_0004", None, None)
    assert rev.creates == NEW
    assert [table.name for table in t.TABLES[9:19]] == list(NEW)


def test_frozen_ddl_matches_declared_tables():
    rev = revision("stock_0005_lots_moves_counts.py")
    assert len(rev.DDL) == len(NEW)
    # stock_0007: each differing barcode line with its reason.
    STOCK_0007_LINE = [
        "item_id VARCHAR(36),",  # the item this code names, if it names an item
        "bin_id VARCHAR(36),",  # the bin this code names, if it names a bin
        "CONSTRAINT fk_stock_barcode_bin FOREIGN KEY(company_id, bin_id) "
        "REFERENCES stock_bin (company_id, id),",  # its company key
        "CONSTRAINT ck_stock_barcode_target CHECK ((item_id is null) <> (bin_id is null)),",
        # exactly one of the two targets is set
    ]
    for statement, name in zip(rev.DDL, NEW):
        assert statement.startswith(f"CREATE TABLE {name} ("), name
        rendered = str(CreateTable(BY_NAME[name]).compile(dialect=postgresql.dialect()))
        if name != "stock_barcode":
            assert normal(statement) == normal(rendered), name
            continue
        frozen_lines = [normal(line) for line in statement.splitlines() if line.strip()]
        declared_lines = [normal(line) for line in rendered.splitlines() if line.strip()]
        old_item = "item_id VARCHAR(36) NOT NULL,"
        assert old_item in frozen_lines and old_item not in declared_lines
        assert [line for line in declared_lines if line not in STOCK_0007_LINE] == [
            line for line in frozen_lines if line != old_item]
        assert [line for line in declared_lines if line in STOCK_0007_LINE] == STOCK_0007_LINE
        assert (declared_lines[5], declared_lines[8], declared_lines[11],
                declared_lines[15]) == tuple(STOCK_0007_LINE)


def test_alters_add_nullable_columns_and_the_model_constraints():
    rev = revision("stock_0005_lots_moves_counts.py")
    rendered = {}
    for table in (t.entry, t.layer, t.voucher, t.voucher_line):
        sql = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        for line in sql.splitlines():
            found = re.match(r"\s*CONSTRAINT (\w+) (.*?),?\s*$", line)
            if found:
                rendered[found.group(1)] = f"{found.group(1)} {found.group(2)}"
    old = revision("stock_0002_stock_vouchers.py")
    old_ddl = "\n".join(old.DDL)
    kinds = {"column": 0, "add": 0, "drop": 0}
    for statement in rev.ALTERS:
        found = re.fullmatch(r"ALTER TABLE (\w+) (ADD COLUMN (\w+) ([\w() ]+)"
                             r"|ADD CONSTRAINT (\w+) (.*)|DROP CONSTRAINT (\w+))", statement)
        assert found, statement
        table, column, dtype, added, sql, dropped = found.group(1, 3, 4, 5, 6, 7)
        if column:
            kinds["column"] += 1
            assert BY_NAME[table].c[column].nullable, statement
            compiled = str(BY_NAME[table].c[column].type.compile(dialect=postgresql.dialect()))
            assert dtype == compiled, statement
        elif added:
            kinds["add"] += 1
            assert rendered[added] == f"{added} {sql}", statement
        else:
            kinds["drop"] += 1
            assert dropped in old_ddl, statement
    assert kinds == {"column": 9, "add": 11, "drop": 2}


def test_upgrade_uses_only_recorded_ddl_and_schema_qualified_guards(monkeypatch):
    rev = revision("stock_0005_lots_moves_counts.py")
    statements = []
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=lambda q: ReadResult())
    monkeypatch.setattr(rev.op, "get_bind", lambda: bind)
    monkeypatch.setattr(rev.op, "execute", statements.append)
    rev.upgrade()
    head = len(rev.DDL) + len(rev.ALTERS)
    assert statements[:len(rev.DDL)] == list(rev.DDL)
    assert statements[len(rev.DDL):head] == list(rev.ALTERS)
    guards = statements[head:]
    assert guards[0] == 'DROP TRIGGER stock_warehouse_no_change ON "book".stock_warehouse'
    assert guards[1] == ('CREATE TRIGGER stock_warehouse_no_change BEFORE DELETE OR UPDATE OF id, company_id, '
                         'account_id, position, created_at ON "book".stock_warehouse FOR EACH ROW '
                         'EXECUTE FUNCTION "book".erpclaw_stock_refuse()')
    rest = guards[2:]
    assert len(rest) == 2 * len(NEW)
    for name, no_change, no_truncate in zip([*rev.NO_CHANGE, "stock_barcode"], rest[::2], rest[1::2]):
        assert no_change.startswith(f"CREATE TRIGGER {name}_no_change BEFORE ") and "UPDATE" in no_change
        assert f'ON "book".{name} FOR EACH ROW EXECUTE FUNCTION "book".erpclaw_stock_refuse()' in no_change
        if name == "stock_barcode":
            assert "DELETE" not in no_change  # a barcode may be deleted, never changed
        else:
            assert "BEFORE UPDATE OR DELETE" in no_change
        assert no_truncate == (f"CREATE TRIGGER {name}_no_truncate BEFORE TRUNCATE ON \"book\".{name} "
                               f"FOR EACH STATEMENT EXECUTE FUNCTION \"book\".erpclaw_stock_refuse()")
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


def test_empty_books_upgrade_to_head_with_empty_new_tables_and_standing_guards(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "stock_0004")
        assert "stock_0004" in applied_revisions(conn)
        assert "stock_0005" not in applied_revisions(conn)
        assert set(NEW) - set(inspect(conn).get_table_names()) == set(NEW)
        upgrade(conn, "stock_0005")
        assert "stock_0005" in applied_revisions(conn)
        upgrade(conn, "stock@head")
        assert "stock_0007" in applied_revisions(conn)
        names = set(inspect(conn).get_table_names())
        assert set(NEW) <= names
        for name in NEW:
            assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar() == 0, name
        for name in NEW:
            found = _triggers(conn, name)
            assert set(found) == {f"{name}_no_change", f"{name}_no_truncate"}, name
            if name == "stock_barcode":
                assert "DELETE" not in found[f"{name}_no_change"], name
            else:
                assert "DELETE OR UPDATE" in found[f"{name}_no_change"], name
        warehouse = _triggers(conn, "stock_warehouse")
        assert "stock_warehouse_no_change" in warehouse
        assert 'UPDATE OF id, company_id, account_id, "position", created_at' in warehouse[
            "stock_warehouse_no_change"]


def test_model_column_order_matches_the_books_for_every_stock_table(engine):
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table in t.TABLES:
            assert [c["name"] for c in inspector.get_columns(table.name)] == [c.name for c in table.columns], table.name
