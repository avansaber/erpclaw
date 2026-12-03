"""The branch upgrades empty books and books that hold bills."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import inspect, select, text

from conftest import drop_everything
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, core_head, upgrade


def _company_id() -> str:
    return new_id()


def _minimal_company(conn, cid: str) -> None:
    conn.execute(text(
        "INSERT INTO company (id, name, functional_currency, fiscal_year_start_month, created_at) "
        "VALUES (:id, 'Test Co', 'USD', 1, :now)"),
        {"id": cid, "now": datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)})


def _supplier(conn, cid: str, sid: str) -> None:
    conn.execute(text(
        "INSERT INTO party (id, company_id, kind, name) VALUES (:id, :cid, 'supplier', 'Elm')"),
        {"id": sid, "cid": cid})


def _expense_account(conn, cid: str, aid: str) -> None:
    conn.execute(text(
        "INSERT INTO account (id, company_id, number, name, root_type, is_group, frozen, normal_side) "
        "VALUES (:id, :cid, '6200', 'Electricity', 'expense', false, false, 'debit')"),
        {"id": aid, "cid": cid})


def _bill(conn, cid: str, sid: str, bid: str) -> None:
    conn.execute(text(
        "INSERT INTO purchase_bill (id, company_id, number, supplier_id, bill_date, due_date, currency, "
        "total, status, created_at, functional_currency, functional_total) "
        "VALUES (:id, :cid, 'BILL-2026-00001', :sid, :bd, :dd, 'USD', '250.00', 'draft', :now, "
        "'USD', '250.00')"),
        {"id": bid, "cid": cid, "sid": sid, "bd": date(2026, 11, 10), "dd": date(2026, 11, 20),
         "now": datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)})


def _bill_line(conn, cid: str, bid: str, aid: str, lid: str) -> None:
    conn.execute(text(
        "INSERT INTO purchase_bill_line (id, company_id, bill_id, currency, account_id, amount) "
        "VALUES (:id, :cid, :bid, 'USD', :aid, '250.00')"),
        {"id": lid, "cid": cid, "bid": bid, "aid": aid})


def test_empty_books_upgrade_to_the_new_tables(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "purchases_0003")
    names = set(inspect(engine).get_table_names())
    assert "purchase_order" not in names
    with engine.begin() as conn:
        upgrade(conn, "purchases_0005")
    names = set(inspect(engine).get_table_names())
    for table in ("purchase_order", "purchase_order_line", "purchase_order_revision", "purchase_receipt",
                  "purchase_receipt_line", "purchase_return", "purchase_return_line", "supplier_credit",
                  "supplier_credit_line", "supplier_credit_allocation", "purchase_match_settings"):
        assert table in names, table
    with engine.connect() as conn:
        assert "purchases_0005" in applied_revisions(conn)
        cols = [c["name"] for c in inspect(engine).get_columns("purchase_bill")]
        assert "hold_reason" in cols
        line_cols = [c["name"] for c in inspect(engine).get_columns("purchase_bill_line")]
        for column in ("item_id", "order_line_id", "receipt_line_id", "quantity", "rate", "cleared"):
            assert column in line_cols, column


def test_books_with_bills_keep_their_values_and_gain_empty_columns(engine):
    drop_everything(engine)
    cid, sid, aid, bid, lid = (_company_id(), new_id(), new_id(), new_id(), new_id())
    with engine.begin() as conn:
        upgrade(conn, core_head())
        upgrade(conn, "purchases_0003")
        _minimal_company(conn, cid)
        _supplier(conn, cid, sid)
        _expense_account(conn, cid, aid)
        _bill(conn, cid, sid, bid)
        _bill_line(conn, cid, bid, aid, lid)
        before_bill = dict(conn.execute(text(
            "SELECT * FROM purchase_bill WHERE id = :id"), {"id": bid}).mappings().one())
        before_line = dict(conn.execute(text(
            "SELECT * FROM purchase_bill_line WHERE id = :id"), {"id": lid}).mappings().one())
    with engine.begin() as conn:
        upgrade(conn, "purchases@head")
    with engine.connect() as conn:
        after_bill = dict(conn.execute(text(
            "SELECT * FROM purchase_bill WHERE id = :id"), {"id": bid}).mappings().one())
        after_line = dict(conn.execute(text(
            "SELECT * FROM purchase_bill_line WHERE id = :id"), {"id": lid}).mappings().one())
    for key, value in before_bill.items():
        assert after_bill[key] == value, key
    assert after_bill["hold_reason"] is None
    for key, value in before_line.items():
        assert after_line[key] == value, key
    for column in ("item_id", "order_line_id", "receipt_line_id", "quantity", "rate", "cleared"):
        assert after_line[column] is None, column
