"""The stock tables' sixth revision: reservations, their uses and releases, and landed-cost vouchers.

The frozen DDL equals the declared tables; the rebuilt entry checks admit every old row and the value-only
shape only; empty books upgrade to head with the new tables empty and every guard standing.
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
    spec = importlib.util.spec_from_file_location(f"reserve_landed_tables_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normal(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


NEW = ("stock_reservation", "stock_reservation_use", "stock_reservation_release", "stock_landed_cost",
       "stock_landed_cost_line")
BY_NAME = {table.name: table for table in t.TABLES}


def test_revision_identity_and_creates():
    rev = revision("stock_0006_reservations_landed_cost.py")
    assert (rev.revision, rev.down_revision, rev.branch_labels, rev.depends_on) == (
        "stock_0006", "stock_0005", None, None)
    assert rev.creates == NEW
    assert [table.name for table in t.TABLES[19:24]] == list(NEW)


def test_frozen_ddl_matches_declared_tables():
    rev = revision("stock_0006_reservations_landed_cost.py")
    assert len(rev.DDL) == len(NEW)
    # stock_0008: each differing landed-cost line with its reason.
    old_key = "CONSTRAINT uq_stock_landed_cost_line_receipt_entry UNIQUE (receipt_entry_id),"
    STOCK_0008_LINE = [
        "round INTEGER DEFAULT '0' NOT NULL,",  # how many reversed landed costs covered the receipt entry
        "CONSTRAINT uq_stock_landed_cost_line_receipt_entry UNIQUE (receipt_entry_id, round),",
        # the same key name: one live landed cost a receipt line, a corrected one after each reversal
    ]
    for statement, name in zip(rev.DDL, NEW):
        assert statement.startswith(f"CREATE TABLE {name} ("), name
        rendered = str(CreateTable(BY_NAME[name]).compile(dialect=postgresql.dialect()))
        if name != "stock_landed_cost_line":
            assert normal(statement) == normal(rendered), name
            continue
        frozen_lines = [normal(line) for line in statement.splitlines() if line.strip()]
        declared_lines = [normal(line) for line in rendered.splitlines() if line.strip()]
        assert old_key in frozen_lines and old_key not in declared_lines
        assert [line for line in declared_lines if line not in STOCK_0008_LINE] == [
            line for line in frozen_lines if line != old_key]
        assert [line for line in declared_lines if line in STOCK_0008_LINE] == STOCK_0008_LINE
        assert frozen_lines.index(old_key) == declared_lines.index(STOCK_0008_LINE[1]) - 1


def test_alters_rebuild_the_entry_checks_under_their_names():
    rev = revision("stock_0006_reservations_landed_cost.py")
    sql = str(CreateTable(t.entry).compile(dialect=postgresql.dialect()))
    rendered = {}
    for line in sql.splitlines():
        found = re.match(r"\s*CONSTRAINT (\w+) (.*?),?\s*$", line)
        if found:
            rendered[found.group(1)] = f"{found.group(1)} {found.group(2)}"
    old = revision("stock_0001_stock_tables.py")
    old_ddl = "\n".join(old.DDL)
    # stock_0012 rebuilds the same three checks for the `cut` entry: the declared form is its, and it drops these
    later = revision("stock_0012_landed_cost_undo.py")
    rebuilt = {found.group(1): found.group(2) for found in (
        re.fullmatch(r"ALTER TABLE stock_ledger_entry ADD CONSTRAINT (\w+) (.*)", s) for s in later.ALTERS) if found}
    later_dropped = [found.group(1) for found in (
        re.fullmatch(r"ALTER TABLE stock_ledger_entry DROP CONSTRAINT (\w+)", s) for s in later.ALTERS) if found]
    kinds = {"add": 0, "drop": 0}
    for statement in rev.ALTERS:
        found = re.fullmatch(r"ALTER TABLE (\w+) (ADD CONSTRAINT (\w+) (.*)|DROP CONSTRAINT (\w+))", statement)
        assert found, statement
        table, added, body, dropped = found.group(1, 3, 4, 5)
        assert table == "stock_ledger_entry", statement
        if added:
            kinds["add"] += 1
            if added in rebuilt:
                assert added in later_dropped and body != rebuilt[added], statement
                assert rendered[added] == f"{added} {rebuilt[added]}", statement
                continue
            assert rendered[added] == f"{added} {body}", statement
        else:
            kinds["drop"] += 1
            assert dropped in old_ddl, statement
    assert kinds == {"add": 3, "drop": 2}
    added = [re.fullmatch(r"ALTER TABLE \w+ ADD CONSTRAINT (\w+) .*", s).group(1)
             for s in rev.ALTERS if "ADD CONSTRAINT" in s]
    dropped = [re.fullmatch(r"ALTER TABLE \w+ DROP CONSTRAINT (\w+)", s).group(1)
               for s in rev.ALTERS if "DROP CONSTRAINT" in s]
    assert added == ["ck_stock_entry_direction", "ck_stock_ledger_entry_qty_positive", "ck_stock_entry_adj"]
    assert dropped == ["ck_stock_entry_direction", "ck_stock_ledger_entry_qty_positive"]


def test_upgrade_uses_only_recorded_ddl_and_schema_qualified_guards(monkeypatch):
    rev = revision("stock_0006_reservations_landed_cost.py")
    statements = []
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), execute=lambda q: ReadResult())
    monkeypatch.setattr(rev.op, "get_bind", lambda: bind)
    monkeypatch.setattr(rev.op, "execute", statements.append)
    rev.upgrade()
    head = len(rev.DDL) + len(rev.ALTERS)
    assert statements[:len(rev.DDL)] == list(rev.DDL)
    assert statements[len(rev.DDL):head] == list(rev.ALTERS)
    guards = statements[head:]
    assert len(guards) == 2 * len(NEW)
    for name, no_change, no_truncate in zip(NEW, guards[::2], guards[1::2]):
        assert no_change == (f"CREATE TRIGGER {name}_no_change BEFORE UPDATE OR DELETE ON \"book\".{name} "
                             f"FOR EACH ROW EXECUTE FUNCTION \"book\".erpclaw_stock_refuse()"), name
        assert no_truncate == (f"CREATE TRIGGER {name}_no_truncate BEFORE TRUNCATE ON \"book\".{name} "
                               f"FOR EACH STATEMENT EXECUTE FUNCTION \"book\".erpclaw_stock_refuse()"), name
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
        upgrade(conn, "stock_0005")
        assert "stock_0005" in applied_revisions(conn)
        assert "stock_0006" not in applied_revisions(conn)
        assert set(NEW) - set(inspect(conn).get_table_names()) == set(NEW)
        upgrade(conn, "stock_0006")
        assert "stock_0006" in applied_revisions(conn)
        upgrade(conn, "stock@head")
        assert "stock_0012" in applied_revisions(conn)
        names = set(inspect(conn).get_table_names())
        assert set(NEW) <= names
        for name in NEW:
            assert conn.execute(text(f"SELECT count(*) FROM {name}")).scalar() == 0, name
        for name in NEW:
            found = _triggers(conn, name)
            assert set(found) == {f"{name}_no_change", f"{name}_no_truncate"}, name
            assert "DELETE OR UPDATE" in found[f"{name}_no_change"], name


def test_model_column_order_matches_the_books_for_every_new_table(engine):
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table in t.TABLES[19:]:
            assert [c["name"] for c in inspector.get_columns(table.name)] == [c.name for c in table.columns], table.name
