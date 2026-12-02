"""Books upgrade through sales_0015: origin fields on the invoice; tags, an account and a note on the line.

sales_0015 adds nullable origin columns (and `opening`, false for every row
so far) to the invoice, tags and an item-or-account rule to the line, and
leaves every old row valid: old invoices are not opening documents, and old
lines all name an item.
"""
from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from backup_support import snapshot, upgradeable_books
from conftest import drop_everything
from erpclaw_core import backup_reflect as br
from erpclaw_core.common import new_id
from erpclaw_core.migrate import applied_revisions, branch_scripts, core_head, upgrade
from erpclaw_core.plugins import REGISTRY, load_plugins


def _scripts():
    load_plugins()
    return branch_scripts(REGISTRY.plugins["sales"].migrations)


def _migration():
    import erpclaw_sales

    path = Path(erpclaw_sales.__file__).parent / "migrations/versions/sales_0015_opening_and_line_tags.py"
    spec = importlib.util.spec_from_file_location("sales_0015_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sales_0015_follows_sales_0014_as_the_single_head():
    scripts = _scripts()
    assert [s.revision for s in scripts if s.is_head] == ["sales_0015"]
    rev = next(s for s in scripts if s.revision == "sales_0015")
    assert rev.down_revision == "sales_0014"


def test_sales_0015_installs_its_columns_and_the_line_rule_on_empty_books(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn)
        upgrade(conn, "sales_0014")
        invoice = {c["name"] for c in inspect(conn).get_columns("sales_invoice")}
        assert not {"original_date", "old_number", "opening", "made_by"} & invoice
        line = {c["name"] for c in inspect(conn).get_columns("sales_invoice_line")}
        assert not {"dimension_set_id", "account_id", "note"} & line
        upgrade(conn, "sales@head")
        assert "sales_0015" in applied_revisions(conn)
    with engine.connect() as conn:
        invoice = {c["name"]: c for c in inspect(conn).get_columns("sales_invoice")}
        assert invoice["original_date"]["nullable"] and invoice["old_number"]["nullable"]
        assert invoice["opening"]["nullable"] is False and invoice["opening"]["default"] is not None
        assert invoice["made_by"]["nullable"]
        line = {c["name"]: c for c in inspect(conn).get_columns("sales_invoice_line")}
        assert line["item_id"]["nullable"] is True
        assert line["dimension_set_id"]["nullable"] and line["account_id"]["nullable"]
        assert line["note"]["nullable"]
        fks = {(fk["name"], tuple(fk["constrained_columns"])) for fk in
               inspect(conn).get_foreign_keys("sales_invoice_line")}
        assert ("fk_sales_invoice_line_dimension_set", ("company_id", "dimension_set_id")) in fks
        assert ("fk_sales_invoice_line_account", ("company_id", "account_id")) in fks
        checks = {c["name"]: str(c["sqltext"]) for c in inspect(conn).get_check_constraints("sales_invoice_line")}
        assert "item_id IS NOT NULL OR account_id IS NOT NULL" in checks["ck_sales_invoice_line_item_or_account"]


def test_existing_invoices_and_lines_upgrade_with_the_origin_empty_and_not_opening(engine):
    upgradeable_books(engine, core_head(), "sales_0014", br.chains()[1]["stock"][0])
    before = snapshot(engine)
    assert before["sales_invoice"] and before["sales_invoice_line"]
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    for row in after["sales_invoice"]:
        assert row["opening"] is False
        assert row["original_date"] is None and row["old_number"] is None and row["made_by"] is None
    for row in after["sales_invoice_line"]:
        assert row["dimension_set_id"] is None and row["account_id"] is None and row["note"] is None
        assert row["item_id"] is not None


def _draft_invoice(conn, company, customer, number, total="10.00", **overrides):
    values = {"id": new_id(), "company_id": company, "number": number, "customer_id": customer,
              "posting_date": date(2026, 3, 10), "due_date": date(2026, 4, 9), "currency": "USD",
              "total": total, "outstanding": "0.00", "functional_currency": "USD",
              "functional_total": total, "functional_outstanding": "0.00", "status": "draft",
              "created_at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)}
    values.update(overrides)
    columns = ", ".join(values)
    conn.execute(text(f"INSERT INTO sales_invoice ({columns}) VALUES ({', '.join(':' + k for k in values)})"),
                 values)
    return values["id"]


def _line(conn, company, invoice, currency="USD", item=None, account=None, tag=None):
    values = {"id": new_id(), "company_id": company, "invoice_id": invoice, "currency": currency,
              "item_id": item, "quantity": "1", "rate": "10.00", "amount": "10.00",
              "dimension_set_id": tag, "account_id": account}
    columns = ", ".join(values)
    conn.execute(text(f"INSERT INTO sales_invoice_line ({columns}) VALUES "
                      f"({', '.join(':' + k for k in values)})"), values)
    return values["id"]


def _lookups(conn):
    company = conn.execute(text("SELECT id FROM company LIMIT 1")).scalar_one()
    customer = conn.execute(text("SELECT id FROM party WHERE company_id = :c AND kind = 'customer' LIMIT 1"),
                            {"c": company}).scalar_one()
    item = conn.execute(text("SELECT id FROM item WHERE company_id = :c LIMIT 1"), {"c": company}).scalar_one()
    account = conn.execute(text("SELECT id FROM account WHERE company_id = :c AND is_group = false "
                                "AND root_type = 'income' LIMIT 1"), {"c": company}).scalar_one()
    return company, customer, item, account


def test_a_line_with_neither_item_nor_account_is_refused_and_either_passes(engine):
    with engine.begin() as conn:
        company, customer, item, account = _lookups(conn)
        invoice = _draft_invoice(conn, company, customer, "INV-T1")
        with pytest.raises(DBAPIError, match="ck_sales_invoice_line_item_or_account"):
            with conn.begin_nested():
                _line(conn, company, invoice)
        _line(conn, company, invoice, item=item)
        _line(conn, company, invoice, account=account)
        rows = conn.execute(text("SELECT item_id, account_id FROM sales_invoice_line "
                                 "WHERE invoice_id = :i ORDER BY item_id NULLS LAST"),
                            {"i": invoice}).mappings().all()
        assert [(r["item_id"], r["account_id"]) for r in rows] == [(item, None), (None, account)]


def test_a_line_may_carry_tags_from_the_core_tag_store(engine):
    with engine.begin() as conn:
        company, customer, item, _account = _lookups(conn)
        invoice = _draft_invoice(conn, company, customer, "INV-T2")
        tag = new_id()
        conn.execute(text("INSERT INTO dimension_set (id, company_id, content, digest, created_at) "
                           "VALUES (:id, :c, :content, :digest, :at)"),
                     {"id": tag, "c": company, "content": '{"Project": "Harbor"}',
                      "digest": "ab" * 32, "at": datetime(2026, 3, 10, 9, 0, tzinfo=timezone.utc)})
        _line(conn, company, invoice, item=item, tag=tag)
        assert conn.execute(text("SELECT dimension_set_id FROM sales_invoice_line WHERE invoice_id = :i"),
                            {"i": invoice}).scalar_one() == tag
        with pytest.raises(DBAPIError, match="fk_sales_invoice_line_dimension_set"):
            with conn.begin_nested():
                _line(conn, company, invoice, item=item, tag=new_id())


def test_a_new_invoice_is_not_opening_unless_said_and_keeps_its_origin(engine):
    with engine.begin() as conn:
        company, customer, _item, _account = _lookups(conn)
        plain = _draft_invoice(conn, company, customer, "INV-T3")
        row = conn.execute(text("SELECT opening, original_date, old_number, made_by FROM sales_invoice "
                                "WHERE id = :i"), {"i": plain}).mappings().one()
        assert row["opening"] is False
        assert row["original_date"] is None and row["old_number"] is None and row["made_by"] is None
        kept = _draft_invoice(conn, company, customer, "INV-T4", opening=True, original_date=date(2025, 12, 20),
                              old_number="OLD-77", made_by="move-in")
        row = conn.execute(text("SELECT opening, original_date, old_number, made_by FROM sales_invoice "
                                "WHERE id = :i"), {"i": kept}).mappings().one()
        assert (row["opening"], str(row["original_date"]), row["old_number"], row["made_by"]) == (
            True, "2025-12-20", "OLD-77", "move-in")


def test_an_invoice_whose_due_date_precedes_its_posting_date_is_accepted(engine):
    with engine.begin() as conn:
        company, customer, _item, _account = _lookups(conn)
        invoice = _draft_invoice(conn, company, customer, "INV-T5", posting_date=date(2026, 3, 10),
                                 due_date=date(2026, 2, 1))
        row = conn.execute(text("SELECT posting_date, due_date FROM sales_invoice WHERE id = :i"),
                           {"i": invoice}).mappings().one()
        assert (str(row["posting_date"]), str(row["due_date"])) == ("2026-03-10", "2026-02-01")


def test_sales_0015_downgrade_is_refused():
    with pytest.raises(NotImplementedError):
        _migration().downgrade()
