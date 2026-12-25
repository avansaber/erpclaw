"""Books with a closing and a draft made by the earlier engine are updated to the new bank tables.

Every old row stays as it was, the new columns are empty, the two new tables are empty, and the rule reads the old
rows the way it should: the old closing stays closed and counts its lines (also the fee it left open), and the pair
of equal amounts in the draft stands until the next card works it out again.

The books are made old by writing the rows as the earlier engine wrote them, and by taking away what it never had:
the new columns and tables, and the bank revision. File books keep the columns, empty, because their update rebuilds every table.
"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url

from erpclaw_bank import outstanding as o
from erpclaw_bank import tables as t
from erpclaw_core import books_update, dialect, door
from erpclaw_core import models as m
from tests.support.books import changed, picture
from tests.support.own_books import engine  # noqa: E402,F401  (updates run on a copy of file books)

ACCOUNT = "Rule Savings"
JANUARY = "date,amount,description,reference\n" \
          "2026-01-05,270.00,Transfer in,T-1\n2026-01-12,-250.00,Transfer out,T-2\n2026-01-31,-12.00,Monthly fee,FEE\n"
FEBRUARY = "date,amount,description,reference\n2026-02-03,100.00,Transfer in,T-3\n2026-02-10,-40.00,Card,C-1\n"
NEW_COLUMNS = {"bank_line_link": ["pair_kind"], "bank_reconcile_run": ["start_day", "start_at", "lines_to"],
               "bank_statement_line": ["added_at", "same_as_line_id"]}
NEW_TABLES = ("bank_old_item", "bank_set_against")
OLD_TABLES = ("bank_account_detail", "bank_statement", "bank_statement_line", "bank_line_link", "bank_reconcile_run")


def _play(engine, action, **fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _account_id(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.id).where(m.account.c.name == ACCOUNT)).scalar_one()


def _number(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.name == ACCOUNT)).scalar_one()


def _closing_and_draft(engine) -> None:
    """January closed by the earlier engine on the books balance, with its fee open; February a draft with a pair."""
    _play(engine, "add_bank_account", name=ACCOUNT)
    number = _number(engine)
    _play(engine, "record_transfer", source="1100", destination=number, amount="270.00", date="2026-01-05")
    _play(engine, "record_transfer", source=number, destination="1100", amount="250.00", date="2026-01-12")
    _play(engine, "record_transfer", source="1100", destination=number, amount="100.00", date="2026-02-03")
    _play(engine, "import_statement", account=number, file_name="january.csv", content=JANUARY)
    _play(engine, "reconcile_account", account=number, statement="january.csv", statement_date="2026-01-31",
          closing_balance="20.00")
    _play(engine, "import_statement", account=number, file_name="february.csv", content=FEBRUARY)
    _play(engine, "reconcile_account", account=number, statement="february.csv", statement_date="2026-02-28",
          closing_balance="80.00")
    _as_the_earlier_engine_left_it(engine)
    with engine.connect() as conn:
        status = dict(conn.execute(select(t.statement.c.name, t.statement.c.status)).all())
    assert status == {"january.csv": "reconciled", "february.csv": "draft"}


def _as_the_earlier_engine_left_it(engine) -> None:
    """The earlier engine closed January on the books balance with its fee open, and wrote no kind of pair, no
    time of a line and no time of the lines a closing counts. The engine of today leaves January open over the
    fee, so its rows are set as the earlier engine wrote them."""
    with engine.begin() as conn:
        january = conn.execute(select(t.statement).where(t.statement.c.name == "january.csv")).mappings().one()
        conn.execute(t.link.update().values(pair_kind=None))
        conn.execute(t.statement_line.update().values(added_at=None))
        conn.execute(t.run.insert().values(
            id=str(uuid.uuid4()), company_id=january["company_id"], account_id=january["account_id"],
            statement_id=january["id"], currency=january["currency"], statement_date=date(2026, 1, 31),
            closing_balance=Decimal("20.00"), difference=Decimal("0.00"), created_at=january["created_at"]))
        conn.execute(t.statement.update().where(t.statement.c.id == january["id"]).values(status="reconciled"))


def _make_old(engine) -> None:
    with engine.begin() as conn:
        for table in NEW_TABLES:
            conn.execute(text(f"DROP TABLE {table}"))
        if not dialect.is_sqlite(conn):
            for table, columns in NEW_COLUMNS.items():
                for column in columns:
                    conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'bank_0004' WHERE version_num = 'bank_0005'"))
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "bank")
                     .values(artifact_digest="0" * 20))


def _old_rows(engine) -> dict:
    """The rows of the old bank tables in their old columns, and the count of postings."""
    out = {}
    with engine.connect() as conn:
        for name in OLD_TABLES:
            table = t.metadata.tables[name]
            keep = [c for c in table.c if c.name not in NEW_COLUMNS.get(name, ())]
            out[name] = [dict(r) for r in conn.execute(select(*keep).order_by(table.c.id)).mappings()]
        out["posting"] = conn.execute(select(m.posting.c.id).order_by(m.posting.c.id)).scalars().all()
    return out


def _account(engine) -> tuple[o.Account, dict]:
    """The rule's plain data of the account, read from the rows as they are."""
    acc_id = _account_id(engine)
    with engine.connect() as conn:
        entries = conn.execute(
            select(m.ledger_entry.c.posting_id, m.ledger_entry.c.line_no, m.ledger_entry.c.debit,
                   m.ledger_entry.c.credit, m.posting.c.posting_date, m.posting.c.created_at)
            .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
            .where(m.ledger_entry.c.account_id == acc_id).order_by(m.posting.c.seq)).all()
        statements = conn.execute(select(t.statement).where(t.statement.c.account_id == acc_id)
                                  .order_by(t.statement.c.created_at)).mappings().all()
        lines = conn.execute(select(t.statement_line).order_by(t.statement_line.c.line_date)).mappings().all()
        links = conn.execute(select(t.link)).mappings().all()
        runs = conn.execute(select(t.run).where(t.run.c.account_id == acc_id)).mappings().all()
    books = tuple(o.BooksLine((p, n), d, Decimal(str(dr)) - Decimal(str(cr)), at) for p, n, dr, cr, d, at in entries)
    added = {s["id"]: s["created_at"] for s in statements}
    order = {s["id"]: n for n, s in enumerate(statements)}
    bank = tuple(o.BankLine(
        ln["id"], ln["statement_id"], ln["line_no"], ln["line_date"], Decimal(str(ln["amount"])),
        ln["added_at"] or added[ln["statement_id"]],
        tuple(o.Pair((x["posting_id"], x["books_line_no"]), Decimal(str(x["allocated_amount"])), x["pair_kind"])
              for x in links if x["statement_line_id"] == ln["id"]), ln["same_as_line_id"], ln["description"])
        for ln in sorted(lines, key=lambda x: (order[x["statement_id"]], x["line_no"])))
    stmts = tuple(o.Statement(s["id"], s["created_at"], s["status"] == "reconciled") for s in statements)
    closings = tuple(o.Closing(r["statement_id"], r["statement_date"], Decimal(str(r["closing_balance"])),
                               r["created_at"], r["lines_to"] is None,
                               (r["start_day"], r["start_at"]) if r["start_day"] else None, r["lines_to"])
                     for r in runs)
    names = {s["name"]: s["id"] for s in statements}
    return o.Account(Decimal(0), date(2026, 1, 1), books, bank, stmts, closings), names


def _the_rule_reads_the_old_rows(engine) -> None:
    acc, names = _account(engine)
    january = [ln for ln in acc.bank if ln.statement == names["january.csv"]]
    february = [ln for ln in acc.bank if ln.statement == names["february.csv"]]
    [closing] = acc.closings
    assert closing.old and closing.statement == names["january.csv"]
    assert all(o.counted(acc, ln.id) for ln in january)  # the old closing stays, its open fee too
    assert not any(o.counted(acc, ln.id) for ln in february)
    assert all(x.kind is None for ln in acc.bank for x in ln.pairs)
    [pair] = february[0].pairs
    assert pair.amount == Decimal("100.00") and o.seen(acc, pair.ref) == Decimal("100.00")
    unseen, early, _ = o.the_list(acc, "2026-01-31")
    assert unseen == [] and early == []
    p = o.plan(acc, names["february.csv"], "2026-02-28", "80.00")
    assert not p.closes and p.difference == Decimal("-40.00")  # the card payment is not in the books
    assert p.open == [(february[1].id, Decimal("-40.00"))]
    assert (february[0].id, pair.ref, Decimal("100.00"), "equal") in p.pairs


def _new_parts_are_empty(engine) -> None:
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert set(NEW_TABLES) <= names
        for table in NEW_TABLES:
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        for table, columns in NEW_COLUMNS.items():
            for column in columns:
                assert conn.execute(text(f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL")).scalar_one() == 0
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() > 0


def test_file_books_with_a_closing_and_a_draft_keep_every_row(engine, runtime_login, monkeypatch):
    if not dialect.is_sqlite(engine):
        pytest.skip("file books update by their rebuild; the PostgreSQL update is the next test")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-03-15")
    _closing_and_draft(engine)
    _make_old(engine)
    old, before = picture(engine), _old_rows(engine)

    assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True

    differ = changed(old, picture(engine))
    # Only the update's own record changes: the bank install row, and the audit rows it adds.
    assert set(differ) <= {"plugin_install", "audit_log"}, differ
    assert not differ.get("audit_log", {}).get("removed") and not differ.get("audit_log", {}).get("changed"), differ
    assert _old_rows(engine) == before
    _new_parts_are_empty(engine)
    _the_rule_reads_the_old_rows(engine)


@pytest.mark.postgres_only("migration history")
def test_books_with_a_closing_and_a_draft_keep_every_row(engine, runtime_login, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-03-15")
    _closing_and_draft(engine)
    _make_old(engine)
    with engine.connect() as conn:
        assert not set(NEW_TABLES) & set(inspect(conn).get_table_names())
        assert "pair_kind" not in {c["name"] for c in inspect(conn).get_columns("bank_line_link")}
    before = _old_rows(engine)

    assert books_update.update(engine, make_url(runtime_login).username)["updated"] is True

    assert _old_rows(engine) == before
    _new_parts_are_empty(engine)
    _the_rule_reads_the_old_rows(engine)
