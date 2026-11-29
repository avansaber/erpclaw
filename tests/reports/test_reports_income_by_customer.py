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
        "1,150.00 income in 2026 from 2 customers; best is Berlin Dental at 800.00.\n"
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
    assert "from 1 customer;" in res["text"]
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


def test_6_credited_invoice_stays_out_of_invoiced(fresh):
    _customer(fresh, "Solo Dental")
    _item(fresh, "Implant", "100.00")
    number = _invoice(fresh, "Solo Dental", [{"item": "Implant", "quantity": "1"}])
    _credit(fresh, number, everything=True)
    res = _report(fresh, period=YEAR)
    assert res["kind"] == "read"
    (row,) = res["data"]["rows"]
    assert (row["invoiced"], row["credit_notes"], row["net"]) == ("0", "100.00", "-100.00")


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
