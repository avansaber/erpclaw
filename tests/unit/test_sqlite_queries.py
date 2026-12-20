"""Money sums, JSON filters and tax pairs on SQLite.

Every test runs on a local SQLite file. None needs a server.
Money and hours stay Decimal. A float never appears.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now
from erpclaw_core.db import create_all, decimal_sum, make_engine
from erpclaw_core.dialect import SqliteRefused
from erpclaw_core.plugins import REGISTRY, install_plugin, load_plugins
from erpclaw_core.setup import _chart_groups, insert_standard_leaves, open_year

load_plugins()

DAY = date(2026, 3, 5)


def fresh_books(tmp_path, name="books.db"):
    """Fresh core-only SQLite books with one ready company. Returns (engine, company id)."""
    engine = make_engine("sqlite:///" + str(tmp_path / name), create=True)
    create_all(engine)  # core tables only; no plugin is installed yet
    with engine.begin() as conn:
        cid = new_id()
        conn.execute(m.company.insert().values(
            id=cid, name="Test Co", functional_currency="USD", fiscal_year_start_month=1,
            date_order="MDY", status="ready", created_at=now(), time_zone="UTC"))
        _chart_groups(conn, cid)
        insert_standard_leaves(conn, cid)
        open_year(conn, cid, 2026, 1)
    return engine, cid


def install_closure(engine, name):
    """Install one plugin and its dependencies, in registry order."""
    wanted = set()

    def visit(plugin_name):
        if plugin_name in wanted:
            return
        wanted.add(plugin_name)
        for dependency in REGISTRY.plugins[plugin_name].manifest.depends:
            visit(dependency)

    visit(name)
    for dependency in [p for p in REGISTRY.order if p in wanted]:
        install_plugin(engine, dependency)


def test_decimal_sum_refuses_on_sqlite_compiles_on_postgresql():
    """SQL money sums refuse on SQLite and stand on PostgreSQL."""
    expr = select(decimal_sum(m.ledger_entry.c.debit))
    with pytest.raises(SqliteRefused, match="Money sums run in Python on SQLite"):
        expr.compile(dialect=sqlite.dialect())
    compiled = str(expr.compile(dialect=postgresql.dialect()))
    assert "CAST(SUM(CAST(" in compiled and "AS NUMERIC" in compiled, compiled


def _entry(conn, cid, posting_id, line_no, account_id, debit, credit, set_id):
    conn.execute(m.ledger_entry.insert().values(
        id=new_id(), company_id=cid, posting_id=posting_id, line_no=line_no,
        account_id=account_id, debit=Decimal(debit), credit=Decimal(credit),
        currency="USD", rate=Decimal("1"), functional_currency="USD",
        functional_debit=Decimal(debit), functional_credit=Decimal(credit),
        kind="measured", dimension_set_id=set_id))


def test_reports_tag_filter_and_sums_exact_sqlite(tmp_path):
    """Known kinds filter and sums stay exact in the reports read.

    Money a float cannot hold sums in Python to the calculator figure.
    An unknown kind returns no rows. No JSON path is built from raw text.
    """
    from erpclaw_reports.sums_service import AccountSumsIn, account_sums

    engine, cid = fresh_books(tmp_path)
    try:
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            bank = ledger.account_by_number(ctx, "1100")["id"]
            sales = ledger.account_by_number(ctx, "4100")["id"]
            kind_id = new_id()
            conn.execute(m.dimension_type.insert().values(
                id=kind_id, company_id=cid, name="Project", created_at=now()))
            values = {}
            sets = {}
            for value_name in ("Alpha", "Beta"):
                vid = new_id()
                values[value_name] = vid
                conn.execute(m.dimension_value.insert().values(
                    id=vid, company_id=cid, type_id=kind_id, name=value_name,
                    frozen=False, created_at=now()))
                content = ledger.dimension_content({"Project": vid})
                sid = new_id()
                sets[value_name] = sid
                conn.execute(m.dimension_set.insert().values(
                    id=sid, company_id=cid, content=content,
                    digest=ledger.dimension_digest(content), created_at=now()))

            def pair(seq, amount, set_id, day=DAY):
                pid = new_id()
                conn.execute(m.posting.insert().values(
                    id=pid, company_id=cid, seq=seq, posting_date=day,
                    voucher_type="journal", voucher_id=new_id(), created_at=now(),
                    created_by="owner", prev_hash="0" * 64, hash="a" * 64, hash_format=2))
                _entry(conn, cid, pid, 1, bank, amount, "0.00", set_id)
                _entry(conn, cid, pid, 2, sales, "0.00", amount, set_id)

            alpha_total = sum((Decimal(a) for a in ("100.10", "200.20", "0.30")), Decimal(0))
            pair(1, "100.10", sets["Alpha"])
            pair(2, "200.20", sets["Alpha"])
            pair(3, "0.30", sets["Alpha"])
            pair(4, "99.99", sets["Beta"])
            pair(5, "7.77", None)  # untagged: never in a tagged sum
            pair(6, "5.00", sets["Alpha"], day=date(2027, 1, 1))  # outside the period

            def sums(kind, value_id):
                inp = AccountSumsIn(**{"from": date(2026, 1, 1), "to": date(2026, 12, 31),
                                       "roots": ["asset", "income"],
                                       "tag": {"kind": kind, "value_id": value_id}})
                return {row["number"]: (row["debit"], row["credit"])
                        for row in account_sums(ctx, inp)["rows"]}

            alpha = sums("Project", values["Alpha"])
            assert alpha == {"1100": (format(alpha_total, "f"), "0.00"),
                             "4100": ("0.00", format(alpha_total, "f"))}, alpha
            assert alpha_total == Decimal("300.60")
            assert sums("Project", values["Beta"]) == {"1100": ("99.99", "0.00"),
                                                       "4100": ("0.00", "99.99")}
            assert sums("Nope", values["Alpha"]) == {}  # unknown kind: no rows
            assert sums("Project", new_id()) == {}  # known kind, other value: no rows
    finally:
        engine.dispose()


def test_projects_hours_sum_exact_sqlite(tmp_path):
    """Hours per project sum exact, with no SQL numeric cast on SQLite."""
    from erpclaw_projects import tables as pt
    from erpclaw_projects.contracts.project import _hours, hours_text

    engine, cid = fresh_books(tmp_path)
    try:
        install_closure(engine, "projects")
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            kind_id = new_id()
            conn.execute(m.dimension_type.insert().values(
                id=kind_id, company_id=cid, name="Project", created_at=now()))
            projects = {}
            for number, name in (("PRJ-00001", "Alpha"), ("PRJ-00002", "Beta")):
                tag_id = new_id()
                conn.execute(m.dimension_value.insert().values(
                    id=tag_id, company_id=cid, type_id=kind_id, name=name,
                    frozen=False, created_at=now()))
                pid = new_id()
                projects[name] = pid
                conn.execute(pt.project.insert().values(
                    id=pid, company_id=cid, number=number, name=name,
                    name_key=name.lower(), tag_value_id=tag_id,
                    bill_rate="10.00", cost_rate="5.00", status="open", created_at=now()))

            def entry(project_id, number, hours, state="recorded"):
                conn.execute(pt.time_entry.insert().values(
                    id=new_id(), company_id=cid, number=number, project_id=project_id,
                    date=DAY, hours=hours, bill_rate="10.00", cost_rate="5.00",
                    billable=True, state=state))

            for n in range(10):  # ten tenths: 1.00 exact, never a float's 0.999...
                entry(projects["Alpha"], f"TE-A{n:02d}", "0.10")
            entry(projects["Alpha"], "TE-A10", "23.99")
            entry(projects["Alpha"], "TE-A11", "5.00", state="cancelled")  # never counts
            entry(projects["Beta"], "TE-B00", "1.11")
            entry(projects["Beta"], "TE-B01", "2.22")

            totals = _hours(ctx, [projects["Alpha"], projects["Beta"]])
            assert totals[projects["Alpha"]] == (Decimal("24.99"), Decimal("24.99")), totals
            assert totals[projects["Beta"]] == (Decimal("3.33"), Decimal("3.33")), totals
            assert hours_text(totals[projects["Alpha"]][0]) == "24.99"
    finally:
        engine.dispose()


def test_tax_pairs_keep_type_with_id_sqlite(tmp_path):
    """One id under two voucher types keeps its own tax lines per type."""
    from erpclaw_tax import tables_lines as lt
    from erpclaw_tax import tables_rates as rt
    from erpclaw_tax.compute import (RatesByIdIn, StoredLinesBatchIn, StoredLinesIn,
                                     rates_by_id, stored_lines_batch)

    engine, cid = fresh_books(tmp_path)
    try:
        install_closure(engine, "tax")
        with engine.begin() as conn:
            ctx = company_ctx(conn)
            sales_id = ledger.account_by_number(ctx, "4100")["id"]
            rates = {}
            for name, rate_text in (("VAT A", "10"), ("VAT B", "20")):
                rid = new_id()
                rates[name] = rid
                conn.execute(rt.tax_rate.insert().values(
                    id=rid, company_id=cid, name=name, kind="sale", type="percent",
                    rate=rate_text, fixed_amount=None, price_included=False,
                    start_date=None, end_date=None, active=True,
                    liability_account_id=sales_id, source=None, checked_on=None))

            def tax_rows(voucher_type, base, amount):
                for kind, figure in (("base", base), ("tax", amount)):
                    conn.execute(lt.tax_line.insert().values(
                        id=new_id(), company_id=cid, voucher_type=voucher_type,
                        voucher_id="shared-voucher", line_no=1,
                        tax_rate_id=rates["VAT A"], kind=kind, currency="USD",
                        base=Decimal(base), amount=Decimal(figure),
                        direction="in", posting_date=DAY))

            tax_rows("sales_invoice", "100.00", "10.00")
            tax_rows("supplier_bill", "50.00", "5.00")
            tax_rows("sales_credit_note", "9.00", "0.90")  # same id, never asked for

            out = stored_lines_batch(ctx, StoredLinesBatchIn(vouchers=[
                StoredLinesIn(voucher_type="sales_invoice", voucher_id="shared-voucher"),
                StoredLinesIn(voucher_type="supplier_bill", voucher_id="shared-voucher"),
            ]))
            by_type = {}
            for row in out["rows"]:
                by_type.setdefault(row["voucher_type"], []).append(row)
            assert set(by_type) == {"sales_invoice", "supplier_bill"}, by_type
            for voucher_type, figures in (("sales_invoice", ("100.00", "10.00")),
                                          ("supplier_bill", ("50.00", "5.00"))):
                kinds = {row["kind"]: row["amount"] for row in by_type[voucher_type]}
                assert kinds == {"base": figures[0], "tax": figures[1]}, (voucher_type, kinds)
                assert {row["tax_rate_id"] for row in by_type[voucher_type]} == {rates["VAT A"]}

            listed = rates_by_id(ctx, RatesByIdIn(rate_ids=[rates["VAT B"], rates["VAT A"], "missing"]))
            assert sorted(row["name"] for row in listed["rows"]) == ["VAT A", "VAT B"], listed
    finally:
        engine.dispose()


def test_pre_move_bills_filter_parsed_sqlite(tmp_path):
    """The stock JSON filter: parsed detail rows filter in Python on SQLite."""
    from erpclaw_sales.stock_sales import PRE_MOVE_BILLED, _pre_move_bills

    engine, cid = fresh_books(tmp_path)
    try:
        with engine.begin() as conn:
            ctx = company_ctx(conn)

            def bill(document_id, detail):
                conn.execute(m.audit_log.insert().values(
                    id=new_id(), company_id=cid, at=now(), actor="owner",
                    action=PRE_MOVE_BILLED, document_type="sales_invoice_line",
                    document_id=document_id, detail=json.dumps(detail)))

            bill("inv-line-1", {"order_line": "order-line-1", "quantity": "2.5000"})
            bill("inv-line-2", {"order_line": "order-line-2", "quantity": "3.2500"})
            bill("inv-line-3", {"quantity": "9.0000"})  # no order line: filtered out, no crash

            wanted = _pre_move_bills(ctx, order_line_ids=["order-line-1"])
            assert wanted == [("inv-line-1", "order-line-1", Decimal("2.5000"))], wanted
            by_invoice = _pre_move_bills(ctx, invoice_line_ids=["inv-line-2"])
            assert by_invoice == [("inv-line-2", "order-line-2", Decimal("3.2500"))], by_invoice
    finally:
        engine.dispose()
