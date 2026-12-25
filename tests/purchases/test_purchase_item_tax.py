"""The tax of an item for purchases, a bill at 0%, a supplier's credit and the purchases line of the tax report.

Fresh made-up books, through the door. An item holds a tax for purchases (set_item_tax, side purchase); a purchase
order that names no tax takes it. A bill keeps a tax that comes to 0.00 with its line, so the report knows the line
is taxed; the report line "Purchases without a tax" is what no tax row holds, bills less supplier's credits.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.db import metadata

TODAY = "2026-11-15"
DAY = "2026-11-10"
SUPPLIER = "City Power"
NOVEMBER = {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"}
WORDS = "Purchases without a tax: {}. Not in it: goods received without a bill, and costs booked from a bank line."


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        for action, fields in (
                ("set_up_company", {"name": "Purchase Tax Co", "currency": "USD", "fiscal_year_start_month": 1,
                                    "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}),
                ("add_supplier", {"name": SUPPLIER}),
                ("add_item", {"name": "Freight", "price": "60.00", "unit": "each", "kind": "service"}),
                ("add_item", {"name": "Cable", "price": "10.00", "unit": "each", "kind": "service"}),
                ("add_tax_rate", {"name": "INPUT0", "kind": "purchase", "rate": "0"}),
                ("add_tax_rate", {"name": "INPUT6", "kind": "purchase", "rate": "6"}),
                ("add_tax_rate", {"name": "Sales VAT", "kind": "sale", "rate": "20"})):
            _post(eng, owner, action, fields)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _card(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def _taxes(card):
    return [row["value"] for row in card["rows"] if row["label"] == "Tax"]


def _report(eng, owner):
    out = door.act(eng, "get_report", {"report": "sales_tax", "period": dict(NOVEMBER)}, owner)
    assert out["kind"] == "read", out
    return out


def _stored(eng, number, table="purchase_bill", voucher="supplier_bill"):
    bill, rows = metadata.tables[table], metadata.tables["tax_line"]
    with eng.connect() as conn:
        found = conn.execute(select(bill.c.id).where(bill.c.number == number)).scalar_one()
        return [(r["kind"], Decimal(r["base"]), Decimal(r["amount"])) for r in conn.execute(
            select(rows).where(rows.c.voucher_type == voucher, rows.c.voucher_id == found)
            .order_by(rows.c.kind)).mappings()]


def _hold(eng, owner, items, taxes, **more):
    return _post(eng, owner, "set_item_tax", {"items": items, "taxes": [{"tax": t} for t in taxes],
                                              "side": "purchase", **more})


def _order(eng, owner, item, quantity, rate, **line):
    return _post(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": item, "quantity": quantity, "rate": rate, "account": "Electricity", **line}]})


def test_a_bill_at_zero_percent_keeps_its_row_and_the_report_counts_what_no_tax_holds(books):
    eng, owner = books
    card = _card(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00", "taxes": ["INPUT0"]}],
        "date": DAY})
    assert _taxes(card) == ["INPUT0 on 100.00 = 0.00"]  # not "No tax on any line."
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("6200", "debit", "100.00"), ("2100", "credit", "100.00")]  # no 0.00 line
    assert _stored(eng, posted["data"]["number"]) == [
        ("base", Decimal("100.00"), Decimal("100.00")), ("tax", Decimal("100.00"), Decimal("0.00"))]
    # a bill with a tax on one line and none on the other, and one that names no tax at all
    _post(eng, owner, "add_tax_rate", {"name": "INPUT10", "kind": "purchase", "rate": "10"})
    mixed = _post(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": DAY, "lines": [{"account": "Electricity", "amount": "40.00", "taxes": ["INPUT10"]},
                                                     {"account": "Electricity", "amount": "20.00"},
                                                     {"account": "Electricity", "amount": "30.00", "taxes": ["INPUT0"]}]})
    assert mixed["data"]["total"] == "94.00"
    _post(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": DAY,
                                      "lines": [{"account": "Electricity", "amount": "60.00"}]})
    out = _report(eng, owner)
    assert out["data"]["purchases_without_tax"] == "80.00"  # 20.00 and 60.00; the lines at 0% are taxed
    assert WORDS.format("80.00") in out["text"], out["text"]
    assert {"what": "row", "of": "purchases without a tax", "value": "80.00", "currency": "USD"} in out["amounts"]
    rows = {r["tax"]: r for r in out["data"]["rows"]}
    assert (rows["INPUT0"]["base"], rows["INPUT0"]["on_bills"]) == ("0.00", "0.00")  # sales rows only hold base
    # a month without bills has none
    other = door.act(eng, "get_report", {"report": "sales_tax", "period": {
        "kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"}}, owner)
    assert other["data"]["purchases_without_tax"] == "0.00"


def test_supplier_credits_count_negative(books):
    eng, owner = books
    plain = _order(eng, owner, "Freight", "2", "50.00")["data"]["number"]
    bill = _post(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": DAY, "lines": [
        {"item": "Freight", "quantity": "2", "order": plain}]})["data"]["number"]
    credit = _post(eng, owner, "record_supplier_credit", {"bill": bill, "lines": [{"item": "Freight", "quantity": "1"}]})
    assert credit["data"]["total"] == "50.00"
    assert _report(eng, owner)["data"]["purchases_without_tax"] == "50.00"  # 100.00 bought, 50.00 given back
    # a bill at 0% and its credit: the credit copies the rows below zero, so nothing lands in the line
    zero = _order(eng, owner, "Freight", "2", "50.00", taxes=["INPUT0"])["data"]["number"]
    taxed = _post(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": DAY, "lines": [
        {"item": "Freight", "quantity": "2", "order": zero}]})["data"]["number"]
    assert _stored(eng, taxed)[1] == ("tax", Decimal("100.00"), Decimal("0.00"))
    credited = _post(eng, owner, "record_supplier_credit", {"bill": taxed, "lines": [{"item": "Freight", "quantity": "1"}]})
    assert _stored(eng, credited["data"]["number"], "supplier_credit", "supplier_credit") == [
        ("base", Decimal("-50.00"), Decimal("-50.00")), ("tax", Decimal("-50.00"), Decimal("0.00"))]
    out = _report(eng, owner)
    assert out["data"]["purchases_without_tax"] == "50.00"
    assert WORDS.format("50.00") in out["text"]


def test_us_books_hold_no_tax_for_purchases(books):
    eng, owner = books
    _post(eng, owner, "switch_on_plugin", {"plugin": "usa"})
    out = door.act(eng, "set_item_tax", {"items": ["Freight"], "taxes": [{"tax": "INPUT6"}], "side": "purchase"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_tax_us_purchase", out
    # a tax on a bill is refused as before, and a purchase order takes no item tax
    refused = door.act(eng, "record_bill", {"supplier": SUPPLIER, "date": DAY, "lines": [
        {"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}]}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "tax_not_for_us_bill", refused
    # sales are not touched
    _post(eng, owner, "set_item_tax", {"items": ["Freight"], "taxes": [{"tax": "Sales VAT"}]})


def test_a_purchase_order_takes_the_tax_the_item_holds_for_purchases(books):
    eng, owner = books
    sale = door.act(eng, "set_item_tax", {"items": ["Freight"], "taxes": [{"tax": "Sales VAT"}], "side": "purchase"}, owner)
    assert sale["kind"] == "refusal" and sale["code"] == "item_tax_kind", sale
    card = _card(eng, owner, "set_item_tax", {"items": ["Freight"], "taxes": [{"tax": "INPUT6"}], "side": "purchase"})
    assert card["title"] == "Set the purchase tax of items"
    assert "Cable: no purchase tax" not in str(card)
    assert any("1 item has no purchase tax yet." in w for w in card.get("warnings", [])), card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted" and "Set the purchase tax of 1 item." in done["text"], done
    # nothing said: the item's tax, and the card says where it came from
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "2", "rate": "60.00", "account": "Electricity"}]})
    assert _taxes(card) == ["INPUT6 on 120.00 = 7.20"]
    said = [p for p in card["filled_in"] if p["why"] == "item_tax"]
    assert [(p["field"], p["value"]) for p in said] == [("lines.0.taxes", "INPUT6")]
    assert said[0]["text"] == ("INPUT6: you did not send lines.0.taxes, so the tax that Freight holds for "
                               "purchases is used.")
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and posted["data"]["total"] == "127.20", posted
    # an item that holds nothing, and a line that names no tax on purpose ([]), take none
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Cable", "quantity": "1", "rate": "10.00", "account": "Electricity"},
                  {"item": "Freight", "quantity": "1", "rate": "10.00", "account": "Electricity", "taxes": []}]})
    assert _taxes(card) == ["No tax calculated: no tax template is set. That is not a statement that no tax is owed."], card
    assert not [p for p in card.get("filled_in", []) if p["why"] == "item_tax"]
    # a tax that is named wins
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "100.00", "account": "Electricity",
                   "taxes": ["INPUT0"]}]})
    assert not any("INPUT6" in t for t in _taxes(card))
    # an order change that adds a line takes it too
    number = posted["data"]["number"]
    card = _card(eng, owner, "change_purchase_order", {
        "order": number, "add_lines": [{"item": "Freight", "quantity": "1", "rate": "50.00", "account": "Electricity"}]})
    assert "INPUT6 on 170.00 = 10.20" in _taxes(card), card
    assert [p["field"] for p in card["filled_in"] if p["why"] == "item_tax"] == ["add_lines.0.taxes"]
    # an item with "no tax" on purpose takes none; clearing it takes the row away
    _post(eng, owner, "set_item_tax", {"items": ["Freight"], "no_tax": True, "side": "purchase"})
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "100.00", "account": "Electricity"}]})
    assert not any("INPUT6" in t for t in _taxes(card))
    assert [p["value"] for p in card["filled_in"] if p["why"] == "item_tax"] == ["no tax"]


def test_a_held_tax_that_is_off_refuses_naming_the_item(books):
    eng, owner = books
    _hold(eng, owner, ["Freight"], ["INPUT6"])
    _post(eng, owner, "change_tax_rate", {"tax": "INPUT6", "active": False})
    out = door.act(eng, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "10.00", "account": "Electricity"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_tax_unusable", out
    assert out["text"].startswith("Freight holds INPUT6 for purchases, which is switched off."), out["text"]


def test_a_said_bill_tax_is_matched_among_the_taxes_that_fit_a_bill(books):
    eng, owner = books
    _post(eng, owner, "add_tax_rate", {"name": "Input VAT", "kind": "purchase", "rate": "20"})
    card = _card(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "date": DAY, "lines": [{"account": "Electricity", "amount": "100.00", "taxes": ["VAT"]}]})
    assert _taxes(card) == ["Input VAT on 100.00 = 20.00"], card
    # a sales tax alone is still refused, with its own words
    _post(eng, owner, "change_tax_rate", {"tax": "Input VAT", "active": False})
    refused = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "date": DAY, "lines": [{"account": "Electricity", "amount": "100.00", "taxes": ["VAT"]}]},
        owner)
    assert refused["kind"] == "refusal" and refused["code"] == "tax_not_for_purchase", refused


def test_a_line_that_names_its_tax_does_not_ask_for_the_items_tax(books):
    eng, owner = books
    _hold(eng, owner, ["Freight"], ["INPUT6"])
    first = _order(eng, owner, "Cable", "1", "10.00")
    _post(eng, owner, "change_tax_rate", {"tax": "INPUT6", "active": False})
    # nothing said: the held tax is off, so it is refused
    out = door.act(eng, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "10.00", "account": "Electricity"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_tax_unusable", out
    # the person's words come first: a named tax, or none on purpose
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "100.00", "account": "Electricity",
                   "taxes": ["INPUT0"]}]})
    assert not any("INPUT6" in t for t in _taxes(card)), card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = _card(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Freight", "quantity": "1", "rate": "100.00", "account": "Electricity", "taxes": []}]})
    assert not [p for p in card.get("filled_in", []) if p["why"] == "item_tax"]
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    # the same for a line added to an order
    number = first["data"]["number"]
    out = door.act(eng, "change_purchase_order", {
        "order": number, "add_lines": [{"item": "Freight", "quantity": "1", "rate": "50.00",
                                        "account": "Electricity"}]}, owner)
    assert out["kind"] == "refusal" and out["code"] == "item_tax_unusable", out
    card = _card(eng, owner, "change_purchase_order", {
        "order": number, "add_lines": [{"item": "Freight", "quantity": "1", "rate": "50.00",
                                        "account": "Electricity", "taxes": ["INPUT0"]}]})
    assert not any("INPUT6" in t for t in _taxes(card)), card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = _card(eng, owner, "change_purchase_order", {
        "order": number, "add_lines": [{"item": "Freight", "quantity": "1", "rate": "50.00",
                                        "account": "Electricity", "taxes": []}]})
    assert not [p for p in card.get("filled_in", []) if p["why"] == "item_tax"]


def test_switching_off_a_tax_that_items_hold_for_purchases_says_purchase_orders_stop(books):
    eng, owner = books
    _hold(eng, owner, ["Freight", "Cable"], ["INPUT6"])
    card = _card(eng, owner, "change_tax_rate", {"tax": "INPUT6", "active": False})
    words = card.get("warnings", [])
    assert "2 items hold this tax for purchases. Their purchase orders stop until they get another one." in words, card
    assert not any("sales stop" in w for w in words), card
