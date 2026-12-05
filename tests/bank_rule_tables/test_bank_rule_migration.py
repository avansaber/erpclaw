"""The bank branch through bank_0004: empty books and books with statements.

Old statements and lines keep every value (`feed_line_id` stays empty); a
`feed` statement stores and `xyz` does not; the branch keeps no downgrade.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import MetaData, inspect, text
from sqlalchemy.exc import DBAPIError

from conftest import drop_everything
from erpclaw_bank import tables as t
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, branch_scripts, core_head, upgrade, upgrade_plugin
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_core.setup import create_company

BANK_HEAD = "bank_0004"
BEFORE = "bank_0003"


def _bank_script(revision: str):
    load_plugins()
    scripts = branch_scripts(REGISTRY.plugins["bank"].migrations)
    return next(s for s in scripts if s.revision == revision)


def test_the_revision_revises_bank_0003_and_creates_only_the_rule_table():
    script = _bank_script(BANK_HEAD)
    assert script.down_revision == BEFORE
    assert script.module.creates == ("bank_rule",)


def test_the_branch_keeps_no_downgrade():
    script = _bank_script(BANK_HEAD)
    with pytest.raises(NotImplementedError):
        script.module.downgrade()


def _reference_rows(engine) -> dict:
    """Company and account rows from books the setup made (the core migrations
    seed the currencies themselves)."""
    drop_everything(engine)
    create_company(engine, "Old Co")
    hold = {}
    with engine.connect() as conn:
        hold["company"] = [dict(r) for r in conn.execute(text("SELECT * FROM company")).mappings()]
        hold["account"] = [dict(r) for r in conn.execute(
            text("SELECT * FROM account ORDER BY is_group DESC, number")).mappings()]
    assert hold["company"] and hold["account"]
    return hold


def _old_books(engine, hold: dict, statements: list) -> None:
    """Core at its head with the bank branch at bank_0003, holding the copied
    rows and the given statements in their old shape."""
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, BEFORE)
        schema = MetaData()
        schema.reflect(conn)
        assert "bank_rule" not in schema.tables
        assert "feed_line_id" not in {c.name for c in schema.tables["bank_statement_line"].columns}
        conn.execute(schema.tables["company"].insert(), hold["company"])
        conn.execute(schema.tables["account"].insert(), hold["account"])
        for stmt, lines in statements:
            conn.execute(schema.tables["bank_statement"].insert().values(**stmt))
            conn.execute(schema.tables["bank_statement_line"].insert(), lines)


def _statement(company_id: str, account_id: str, name: str, fmt: str,
               day: date, total: str, count: int, sha: str) -> dict:
    return {"id": new_id(), "company_id": company_id, "account_id": account_id, "name": name,
            "format": fmt, "currency": "USD", "statement_date": day, "start_balance": None,
            "end_balance": None, "total_amount": total, "line_count": count, "file_sha256": sha,
            "status": "draft", "operation_key": None,
            "created_at": datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)}


def _line(company_id: str, statement_id: str, no: int, day: date, amount: str, description: str) -> dict:
    return {"id": new_id(), "company_id": company_id, "statement_id": statement_id, "currency": "USD",
            "line_no": no, "line_date": day, "amount": amount, "description": description,
            "number": None, "reference": f"REF-{no}", "party_id": None, "status": "unmatched",
            "ofx_info": "{}"}


def _upgrade_bank(engine) -> None:
    with engine.begin() as conn:
        upgrade_plugin(conn, "bank")
    with engine.connect() as conn:
        assert BANK_HEAD in applied_revisions(conn)


def _columns(engine, table: str) -> dict:
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def test_empty_books_upgrade_to_bank_0004(engine):
    hold = _reference_rows(engine)
    _old_books(engine, hold, [])
    _upgrade_bank(engine)
    assert _columns(engine, "bank_statement")["format"]["type"].length == 4
    assert _columns(engine, "bank_statement_line")["feed_line_id"]["nullable"] is True
    assert "bank_rule" in inspect(engine).get_table_names()
    names = {i["name"]: i["column_names"] for i in inspect(engine).get_indexes("bank_statement_line")}
    assert names["ix_bank_statement_line_feed"] == ["company_id", "feed_line_id"]


def test_books_with_statements_keep_every_value_and_gain_empty_feed_ids(engine):
    hold = _reference_rows(engine)
    company = hold["company"][0]["id"]
    leaf = next(a["id"] for a in hold["account"] if a["number"] == "1100")
    first = _statement(company, leaf, "january.csv", "csv", date(2026, 1, 31), "8.00", 2, "0" * 64)
    second = _statement(company, leaf, "february.ofx", "ofx", date(2026, 2, 28), "-3.50", 1, "1" * 64)
    first_lines = [_line(company, first["id"], 1, date(2026, 1, 5), "270.00", "Bright Dental payment"),
                   _line(company, first["id"], 2, date(2026, 1, 12), "-262.00", "City Power bill")]
    second_lines = [_line(company, second["id"], 1, date(2026, 2, 21), "-3.50", "Monthly fee")]
    _old_books(engine, hold, [(first, first_lines), (second, second_lines)])
    _upgrade_bank(engine)
    with engine.connect() as conn:
        statements = [dict(r) for r in conn.execute(
            text("SELECT * FROM bank_statement ORDER BY name")).mappings()]
        assert [{k: v for k, v in row.items() if k in first} for row in statements] == [second, first]
        lines = [dict(r) for r in conn.execute(
            text("SELECT * FROM bank_statement_line ORDER BY statement_id, line_no")).mappings()]
        assert [row["feed_line_id"] for row in lines] == [None, None, None]
        expect = {(ln["statement_id"], ln["line_no"]): ln for ln in first_lines + second_lines}
        for row in lines:
            assert {k: v for k, v in row.items() if k in expect[(row["statement_id"], row["line_no"])]} == \
                expect[(row["statement_id"], row["line_no"])]


def test_a_feed_statement_stores_and_xyz_does_not(engine):
    hold = _reference_rows(engine)
    _old_books(engine, hold, [])
    _upgrade_bank(engine)
    company = hold["company"][0]["id"]
    leaf = next(a["id"] for a in hold["account"] if a["number"] == "1100")
    with engine.begin() as conn:
        conn.execute(t.statement.insert().values(
            id=new_id(), company_id=company, account_id=leaf, name="feed-1100-1", format="feed",
            currency="USD", statement_date=date(2026, 11, 30), start_balance=None, end_balance=None,
            total_amount=Decimal("8.00"), line_count=0, file_sha256="2" * 64, status="draft",
            operation_key=None, created_at=datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)))
        with pytest.raises(DBAPIError, match="ck_bank_statement_format"):
            conn.execute(t.statement.insert().values(
                id=new_id(), company_id=company, account_id=leaf, name="bad.txt", format="xyz",
                currency="USD", statement_date=date(2026, 11, 30), start_balance=None, end_balance=None,
                total_amount=Decimal("1.00"), line_count=0, file_sha256="3" * 64, status="draft",
                operation_key=None, created_at=datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)))
