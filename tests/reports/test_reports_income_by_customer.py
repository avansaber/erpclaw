"""income_by_customer: ranked income per customer, credit notes netted."""
from __future__ import annotations

import pytest

from erpclaw_core import door


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _post(engine, action, fields):
    owner = _owner(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _customer(engine, name):
    _post(engine, "add_customer", {"name": name})


def _item(engine, name, price):
    _post(engine, "add_item", {"name": name, "price": price})


def _invoice(engine, customer, items):
    return _post(engine, "create_invoice", {"customer": customer, "items": items})["data"]["number"]


def _credit(engine, invoice, items=None, everything=False):
    fields = {"invoice": invoice, "everything": True} if everything else {"invoice": invoice, "items": items}
    return _post(engine, "create_credit_note", fields)["data"]["number"]


def _report(engine, **fields):
    return door.act(engine, "get_report", {"report": "income_by_customer", **fields}, _owner(engine))


YEAR = {"kind": "year", "year": 2026}


def test_1_worked_example_ranks_and_totals(fresh):
    _customer(fresh, "Bright Dental")
    _customer(fresh, "Berlin Dental")
    _item(fresh, "Filling", "270.00")
    _item(fresh, "Polish", "10.00")
    _item(fresh, "Crown", "800.00")
    _invoice(fresh, "Bright Dental", [{"item": "Filling", "quantity": "1"}])
    small = _invoice(fresh, "Bright Dental", [{"item": "Polish", "quantity": "10"}])
    _invoice(fresh, "Berlin Dental", [{"item": "Crown", "quantity": "1"}])
    _credit(fresh, small, [{"item": "Polish", "quantity": "2"}])
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    assert res["data"]["total"] == "1150.00"
    assert res["data"]["currency"] == "USD"
    assert (res["data"]["from"], res["data"]["to"]) == ("2026-01-01", "2026-12-31")
    assert [(r["customer"], r["invoiced"], r["credit_notes"], r["net"]) for r in res["data"]["rows"]] == [
        ("Berlin Dental", "800.00", "0", "800.00"),
        ("Bright Dental", "370.00", "20.00", "350.00"),
    ]
    assert res["text"] == (
        "1,150.00 income in 2026 from 2 customers, without sales tax; best is Berlin Dental at 800.00.\n"
        "  Berlin Dental  800.00\n"
        "  Bright Dental  350.00"
    )
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]] == [
        ("total", "income", "1150.00"),
        ("row", "Berlin Dental", "800.00"),
        ("row", "Berlin Dental", "800.00"),
        ("row", "Bright Dental", "350.00"),
    ]


def test_2_single_invoice_is_all_closing(fresh):
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "1000.00")
    _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "1"}])
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert (row["invoiced"], row["credit_notes"], row["net"]) == ("1000.00", "0", "1000.00")
    assert res["data"]["total"] == "1000.00"


def test_3_partial_credit_nets_the_row(fresh):
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "100.00")
    number = _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "10"}])
    _credit(fresh, number, [{"item": "Implant", "quantity": "2"}])
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert (row["invoiced"], row["credit_notes"], row["net"]) == ("1000.00", "200.00", "800.00")
    assert res["data"]["total"] == "800.00"


def test_4_customer_filter_limits_rows_and_total(fresh):
    _customer(fresh, "Bright Dental")
    _customer(fresh, "Berlin Dental")
    _item(fresh, "Filling", "270.00")
    _item(fresh, "Crown", "800.00")
    _invoice(fresh, "Bright Dental", [{"item": "Filling", "quantity": "1"}])
    _invoice(fresh, "Berlin Dental", [{"item": "Crown", "quantity": "1"}])
    res = _report(fresh, period=YEAR, customer="berlin dental")
    assert res["kind"] == "read"
    assert [(r["customer"], r["net"]) for r in res["data"]["rows"]] == [("Berlin Dental", "800.00")]
    assert res["data"]["total"] == "800.00"
    assert "from 1 customer, without sales tax;" in res["text"]
    unknown = _report(fresh, period=YEAR, customer="Nobody Here")
    assert unknown["kind"] == "refusal"
    assert unknown["code"] == "customer_unknown"


def test_5_empty_period_answers_no_entries(fresh):
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "1000.00")
    _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "1"}])
    res = _report(fresh, period={"kind": "from_to", "start": "2025-01-01", "end": "2025-12-31"})
    assert res["kind"] == "read"
    assert res["data"]["rows"] == []
    assert res["data"]["total"] == "0"
    assert res["text"] == "No entries in that period."


def test_6_credited_invoice_nets_to_nothing(fresh):
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "100.00")
    number = _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "1"}])
    _credit(fresh, number, everything=True)
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert (row["invoiced"], row["credit_notes"], row["net"]) == ("100.00", "100.00", "0.00")


def test_7_ties_break_by_name_and_text_tails_at_eight(fresh):
    _item(fresh, "Unit", "1.00")
    for n in range(9):
        name = f"Customer {n}"
        _customer(fresh, name)
        _invoice(fresh, name, [{"item": "Unit", "quantity": "1"}])
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    assert [r["customer"] for r in res["data"]["rows"]] == [f"Customer {n}" for n in range(9)]
    assert res["data"]["total"] == "9.00"
    assert "plus 1 more rows." in res["text"]
    assert len([ln for ln in res["text"].split("\n") if ln.startswith("  ")]) == 8


def test_8_table_with_tax_credit_discount_write_off_and_an_entry_by_hand(fresh):
    """The income of each customer, without sales tax, adds up to the income of the profit and loss."""
    for name in ("Alpha Dental", "Beta Dental", "Gamma Dental"):
        _customer(fresh, name)
    _item(fresh, "Service", "100.00")
    _item(fresh, "Crown", "200.00")
    _post(fresh, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"})
    _post(fresh, "create_invoice", {"customer": "Alpha Dental",
                                    "items": [{"item": "Service", "quantity": "1", "taxes": ["VAT"]}]})
    later = _invoice(fresh, "Alpha Dental", [{"item": "Crown", "quantity": "1"}])
    _post(fresh, "apply_invoice_discount", {"invoice": later, "amount": "24.00"})
    whole = _invoice(fresh, "Beta Dental", [{"item": "Service", "quantity": "1"}])
    _credit(fresh, whole, everything=True)
    written = _invoice(fresh, "Gamma Dental", [{"item": "Service", "quantity": "1"}])
    _post(fresh, "write_off_invoice", {"invoice": written})
    _post(fresh, "record_journal", {"date": "2026-10-15", "memo": "Sold at the door", "lines": [
        {"account": "1100", "debit": "25.00", "credit": None},
        {"account": "4100", "debit": None, "credit": "25.00"}]})

    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read", res
    assert [(r["customer"], r["invoiced"], r["credit_notes"], r["net"]) for r in res["data"]["rows"]] == [
        ("Alpha Dental", "300.00", "24.00", "276.00"),
        ("Gamma Dental", "100.00", "0", "100.00"),
        ("Beta Dental", "100.00", "100.00", "0.00"),
    ]
    assert res["data"]["no_customer"]["net"] == "25.00"
    assert res["data"]["total"] == "401.00"
    assert res["text"] == (
        "401.00 income in 2026 from 3 customers, without sales tax; best is Alpha Dental at 276.00.\n"
        "  Alpha Dental  276.00\n"
        "  Gamma Dental  100.00\n"
        "  Beta Dental  0.00\n"
        "  No customer  25.00")
    pnl = _report_of(fresh, "profit_and_loss", period=YEAR)
    income = next(a for a in pnl["amounts"] if (a["what"], a["of"]) == ("total", "income"))
    assert income["value"] == res["data"]["total"]
    # one customer asked for: that customer only, no "No customer" line
    one = _report(fresh, period=YEAR, customer="Alpha Dental")
    assert one["data"]["total"] == "276.00" and "no_customer" not in one["data"]
    assert "No customer" not in one["text"]
    assert one["text"].startswith("276.00 income in 2026 from 1 customer, without sales tax;")


def test_9_an_entry_and_its_reversal_leave_no_customer_out(fresh):
    """"No customer" stands on a last line only when its income is not zero."""
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "100.00")
    _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "1"}])
    lines = [{"account": "1100", "debit": "25.00", "credit": None},
             {"account": "4100", "debit": None, "credit": "25.00"}]
    back = [{"account": "1100", "debit": None, "credit": "25.00"},
            {"account": "4100", "debit": "25.00", "credit": None}]
    _post(fresh, "record_journal", {"date": "2026-10-15", "memo": "Sold at the door", "lines": lines})
    _post(fresh, "record_journal", {"date": "2026-10-16", "memo": "Taken back", "lines": back})
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read", res
    assert res["data"]["total"] == "100.00"
    assert "no_customer" not in res["data"]
    assert "No customer" not in res["text"]


def _switch_off_sales(engine):
    """Switch off sales and every app that needs it, the reports app stays on."""
    from sqlalchemy import select

    from erpclaw_core import models as m
    from erpclaw_core.common import Refusal
    from erpclaw_core.plugins import disable_plugin

    with engine.begin() as conn:
        for _ in range(12):
            names = [n for n in conn.execute(select(m.plugin_install.c.name).where(
                m.plugin_install.c.status == "installed")).scalars() if n not in ("core", "reports", "sales")]
            gone = 0
            for name in names:
                try:
                    with conn.begin_nested():
                        disable_plugin(conn, name)
                    gone += 1
                except Refusal:
                    pass
            if not gone:
                break
        disable_plugin(conn, "sales")
        assert conn.execute(select(m.plugin_install.c.status).where(
            m.plugin_install.c.name == "sales")).scalar_one() == "disabled"


def test_10_the_report_gives_the_same_with_the_sales_app_switched_off(fresh):
    """The report reads the ledger, so it needs no sales app and shows no note about it."""
    _customer(fresh, "Solo Dental")
    _customer(fresh, "Berlin Dental")
    _item(fresh, "Implant", "100.00")
    number = _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "2"}])
    _invoice(fresh, "Berlin Dental", [{"item": "Implant", "quantity": "1"}])
    _credit(fresh, number, [{"item": "Implant", "quantity": "1"}])
    on = _report(fresh, period=YEAR)
    assert on["kind"] == "read", on
    assert on["data"]["total"] == "200.00"
    _switch_off_sales(fresh)
    off = _report(fresh, period=YEAR)
    assert off["kind"] == "read", off
    assert off["data"] == on["data"]
    assert off["text"] == on["text"]
    assert "switched off" not in off["text"]


def _report_of(engine, name, **fields):
    return door.act(engine, "get_report", {"report": name, **fields}, _owner(engine))
