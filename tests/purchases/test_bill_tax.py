"""A supplier bill can carry tax on its lines, through the door on fresh made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import approvals, db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_purchases import tables as t
from erpclaw_purchases.bills import NO_TAX_NOTICE

TODAY = "2026-11-15"
SUPPLIER = "City Power"
BILL_DATE = "2026-11-10"
DUE_DATE = "2026-12-10"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Bill Tax Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _tax_lines(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Tax"]


def _add_tax(eng, owner, name, kind="purchase", rate="6", **kw):
    fields = {"name": name, "kind": kind, "rate": rate, **kw}
    card = door.act(eng, "add_tax_rate", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _payable(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())


def _stored(eng, voucher_id):
    from erpclaw_core.db import metadata

    line = metadata.tables["tax_line"]
    link = metadata.tables["tax_line_tax"]
    with eng.connect() as conn:
        rows = [dict(r) for r in conn.execute(select(line).where(
            line.c.voucher_type == "supplier_bill",
            line.c.voucher_id == voucher_id).order_by(line.c.kind)).mappings()]
        links = [dict(r) for r in conn.execute(select(link)).mappings()]
    return rows, links


def test_bill_with_purchase_tax_posts_input_tax(books):
    eng, owner = books
    added = _add_tax(eng, owner, "INPUT6")
    assert added["data"]["account"] == "2210"
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Electricity"]["value"] == "250.00 plus INPUT6 15.00"
    assert rows["Electricity"]["amounts"] == ["250.00", "15.00"]
    assert _tax_lines(card) == ["INPUT6 on 250.00 = 15.00"]
    assert rows["Untaxed"]["value"] == "250.00 USD"
    assert rows["Total"]["value"] == "265.00 USD"
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +250.00", "250.00"),
        ("INPUT6 +15.00", "15.00"),
        ("Accounts Payable (City Power) +265.00", "265.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "265.00"}
    assert posted["text"] == ("Recorded bill BILL-2026-00001 for City Power: 265.00 USD, "
                              "due 10 Dec 2026.")
    assert posted["ledger"][0]["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2210", "name": "Tax payable \u2014 INPUT6", "side": "debit",
         "amount": "15.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "265.00", "party": SUPPLIER}]
    assert _payable(eng, "BILL-2026-00001")["outstanding"] == Decimal("265.00")
    stored, links = _stored(eng, _bill(eng, "BILL-2026-00001")["id"])
    assert [(r["kind"], r["base"], r["amount"], r["direction"]) for r in stored] == [
        ("base", Decimal("250.00"), Decimal("250.00"), "in"),
        ("tax", Decimal("250.00"), Decimal("15.00"), "in")]
    assert len(links) == 1 and links[0]["owner_type"] == "bill_line"


def test_tryton_supplier_vector_two_lines_one_taxed(books):
    eng, owner = books
    _add_tax(eng, owner, "INPUT10", rate="10")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "100.00", "taxes": ["INPUT10"]},
                  {"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Electricity"]["value"] == "100.00 plus INPUT10 10.00"
    assert rows["Phone"]["value"] == "10.00"
    assert rows["Untaxed"]["value"] == "110.00 USD"
    assert _tax_lines(card) == ["INPUT10 on 100.00 = 10.00"]
    assert rows["Total"]["value"] == "120.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]] == [
        ("6200", "debit", "100.00", None),
        ("6210", "debit", "10.00", None),
        ("2210", "debit", "10.00", None),
        ("2100", "credit", "120.00", SUPPLIER)]


def test_draft_then_submit_posts_identical_lines_and_stores_once(books):
    eng, owner = books
    _add_tax(eng, owner, "INPUT6")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}],
        "date": BILL_DATE, "due_date": DUE_DATE, "submit": False}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Electricity"]["value"] == "250.00 plus INPUT6 15.00"
    assert _tax_lines(card) == ["INPUT6 on 250.00 = 15.00"]
    assert len(card["books"]) == 1 and card["books"][0]["amount"] is None
    draft = door.approve(eng, card["card_id"], card["digest"], owner)
    assert draft["kind"] == "posted", draft
    assert draft["ledger"] == []
    bill_id = _bill(eng, "BILL-2026-00001")["id"]
    stored, _ = _stored(eng, bill_id)
    assert len(stored) == 2
    card = door.act(eng, "submit_bill", {"bill": "BILL-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Electricity"]["value"] == "250.00 plus INPUT6 15.00"
    assert _tax_lines(card) == ["INPUT6 on 250.00 = 15.00"]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +250.00", "250.00"),
        ("INPUT6 +15.00", "15.00"),
        ("Accounts Payable (City Power) +265.00", "265.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["ledger"][0]["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2210", "name": "Tax payable \u2014 INPUT6", "side": "debit",
         "amount": "15.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "265.00", "party": SUPPLIER}]
    assert _bill(eng, "BILL-2026-00001")["status"] == "submitted"
    stored, links = _stored(eng, bill_id)
    assert len(stored) == 2 and len(links) == 1


def test_tax_refusals_write_nothing(books):
    eng, owner = books
    _add_tax(eng, owner, "P6")
    _add_tax(eng, owner, "S6", kind="sale")
    _add_tax(eng, owner, "OLD", start="2026-01-01", end="2026-01-31")
    cases = [
        (["NOPE"], "tax_unknown"),
        (["S6"], "tax_not_for_purchase"),
        (["OLD"], "tax_expired"),
    ]
    for taxes, code in cases:
        before = snapshot(eng)
        out = door.act(eng, "record_bill", {
            "supplier": SUPPLIER,
            "lines": [{"account": "Electricity", "amount": "250.00", "taxes": taxes}],
            "date": BILL_DATE, "due_date": DUE_DATE}, owner)
        assert out["kind"] == "refusal" and out["code"] == code, out
        assert changes(before, snapshot(eng)) == {}
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00",
                   "taxes": ["T1", "T2", "T3", "T4", "T5", "T6"]}],
        "date": BILL_DATE}, owner)
    assert out["kind"] == "refusal" and out["code"] == "invalid_field", out


def test_tax_on_us_books_refuses_and_untaxed_us_bill_records(books):
    eng, owner = books
    _add_tax(eng, owner, "P6")
    card = door.act(eng, "switch_on_plugin", {"plugin": "usa"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    before = snapshot(eng)
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["P6"]}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert out["kind"] == "refusal" and out["code"] == "tax_not_for_us_bill", out
    assert out["text"] == "US sales tax on a bill is part of the cost. Enter the line total with no tax."
    assert changes(before, snapshot(eng)) == {}
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def test_untaxed_bill_with_tax_on_shows_no_tax_row(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    assert _tax_lines(card) == ["No tax on any line."]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +250.00", "250.00"),
        ("Accounts Payable (City Power) +250.00", "250.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("6200", "debit", "250.00"), ("2100", "credit", "250.00")]


def test_tax_plugin_off_keeps_notice_and_named_tax_is_planned(books):
    eng, owner = books
    with eng.begin() as conn:
        disable_plugin(conn, "tax")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert card["kind"] == "card", card
    assert _tax_lines(card) == [NO_TAX_NOTICE]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +250.00", "250.00"),
        ("Accounts Payable (City Power) +250.00", "250.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert len(posted["ledger"][0]["lines"]) == 2
    before = snapshot(eng)
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["VAT"]}],
        "date": BILL_DATE, "due_date": DUE_DATE}, owner)
    assert out["kind"] == "nothing_fits", out
    assert changes(before, snapshot(eng)) == {}
    with pytest.raises(Refusal) as caught:
        approvals.propose(eng, REGISTRY.contracts["record_bill"], {
            "supplier": SUPPLIER,
            "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["VAT"]}],
            "date": BILL_DATE, "due_date": DUE_DATE})
    assert caught.value.code == "planned" and caught.value.capability == "planned.tax"
    assert caught.value.message == "Tax on bills is not switched on in these books."
