"""The purchase order change card: the number stays, the revision grows, nothing posts."""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

import order_change_helpers as h
from bookdiff import changes, snapshot
from erpclaw_core import door
from erpclaw_purchases import order_tables as ot

TODAY = "2026-11-15"
ELM = "Elm Bearing Foundry"
BOARD = "Circuit Board"
WIRE = "Copper Wire"
HOUSING = "Motor Housing Unit"
FREIGHT = "Freight"


@pytest.fixture
def books(monkeypatch):
    with h.fresh_books(monkeypatch) as books_:
        yield books_


@pytest.fixture
def shop(books):
    return h.make_shop(books)


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _change(eng, owner, fields):
    card = door.act(eng, "change_purchase_order", fields, owner)
    assert card["kind"] == "card", card
    return card


def test_change_grows_revision_and_keeps_number(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": BOARD, "quantity": "6", "rate": "30.00"},
                                 {"item": WIRE, "quantity": "4", "rate": "18.00"}])
    assert number == "PO-2026-00001"
    before = snapshot(eng)
    card = _change(eng, owner, {"order": number,
                                "lines": [{"line": 1, "quantity": "8"}, {"line": 2, "rate": "19.00"}],
                                "add_lines": [{"item": HOUSING, "quantity": "1"}],
                                "delivery_date": "2026-11-25"})
    assert card["title"] == "Change a purchase order"
    rows = _rows(card)
    assert rows["Order"]["value"] == number
    assert rows["Supplier"]["value"] == ELM
    assert rows["Line 1 quantity"]["value"] == "6 → 8"
    assert rows["Line 2 rate"]["value"] == "18.00 → 19.00"
    assert rows["Line 2 rate"]["amounts"] == ["18.00", "19.00"]
    assert rows["Add"]["value"] == "1 x Motor Housing Unit @ 120.00 = 120.00; warehouse Main Warehouse"
    assert rows["Add"]["amounts"] == ["120.00", "120.00"]
    assert rows["Delivery date"]["value"] == "20 Nov 2026 → 25 Nov 2026"
    assert rows["Old total"]["amounts"] == ["252.00"]
    assert rows["New total"]["amounts"] == ["436.00"]
    assert rows["Revision"]["value"] == "2"
    assert card["books"] == [{"text": "Nothing posts.", "amount": None}]
    assert card["warnings"] == []
    assert {(p["field"], p["value"]) for p in card["filled_in"]} == {
        ("add_lines.0.rate", "120.00"), ("add_lines.0.expected_date", "2026-11-20")}
    assert set(changes(before, snapshot(eng))) == {"approval"}
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": number, "total": "436.00", "revision": "2"}
    assert posted["ledger"] == []
    assert posted["text"] == (f"Changed purchase order {number} for {ELM}: 436.00, revision 2.")
    assert {(a["what"], a["value"]) for a in posted["amounts"]} == {("total", "436.00")}
    order = shop.order_row(number)
    assert (order["revision"], order["status"], order["total"], order["untaxed"]) == (
        2, "submitted", Decimal("436.00"), Decimal("436.00"))
    assert order["delivery_date"] == date(2026, 11, 25)
    lines = shop.order_lines(number)
    assert [(ln["line_no"], ln["item"], str(ln["quantity"]), str(ln["rate"]), str(ln["amount"]),
             ln["expected_date"].isoformat()) for ln in lines] == [
        (1, BOARD, "8", "30.00", "240.00", "2026-11-20"),
        (2, WIRE, "4", "19.00", "76.00", "2026-11-20"),
        (3, HOUSING, "1", "120.00", "120.00", "2026-11-20")]
    with eng.connect() as conn:
        rev = dict(conn.execute(select(ot.purchase_order_revision).where(
            ot.purchase_order_revision.c.order_id == order["id"])).mappings().one())
    assert rev["revision"] == 1 and rev["action"] == "change_purchase_order"
    snap = json.loads(rev["snapshot"])
    assert snap["order"]["total"] == "252.00" and snap["order"]["revision"] == 1
    assert [(ln["line_no"], ln["quantity"], ln["rate"]) for ln in snap["lines"]] == [
        (1, "6", "30.00"), (2, "4", "18.00")]


def test_restating_a_line_refuses_nothing_to_change(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": BOARD, "quantity": "8", "rate": "30.00"}])
    before = snapshot(eng)
    out = door.act(eng, "change_purchase_order", {"order": number, "lines": [{"line": 1, "quantity": "8"}]},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "nothing_to_change"
    assert number in out["text"]
    assert out["choices"] == []
    assert changes(before, snapshot(eng)) == {}


def test_raise_after_full_receipt_steps_back_to_partly_received(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "4")
    assert shop.refresh_status(number) == "received"
    card = _change(eng, owner, {"order": number, "lines": [{"line": 1, "quantity": "5"}]})
    rows = _rows(card)
    assert rows["Old total"]["amounts"] == ["72.00"]
    assert rows["New total"]["amounts"] == ["90.00"]
    assert card["filled_in"] == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": number, "total": "90.00", "revision": "2"}
    order = shop.order_row(number)
    assert order["status"] == "partly_received"
    assert shop.order_lines(number)[0]["quantity"] == Decimal("5")


def test_quantity_below_received_refuses_with_both_figures(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "2")
    out = door.act(eng, "change_purchase_order", {"order": number, "lines": [{"line": 1, "quantity": "1"}]},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "quantity_below_progress"
    assert out["field"] == "lines.0.quantity"
    assert "received 2 and billed 0" in out["text"]
    assert "cannot go below 2" in out["text"]
    assert out["choices"] == []
    card = _change(eng, owner, {"order": number, "lines": [{"line": 1, "quantity": "2"}]})
    assert _rows(card)["New total"]["amounts"] == ["36.00"]


def test_quantity_below_billed_refuses(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "4")
    shop.plant_bill(number, [(WIRE, "4", "18.00")])
    out = door.act(eng, "change_purchase_order", {"order": number, "lines": [{"line": 1, "quantity": "3"}]},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "quantity_below_progress"
    assert "received 4 and billed 4" in out["text"]


def test_quantity_floor_uses_net_received_after_a_return(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "6", "rate": "18.00"}])
    receipt = shop.plant_receipt(number, WIRE, "6")
    shop.plant_return(receipt, WIRE, "2")
    shop.plant_bill(number, [(WIRE, "3", "18.00")])
    out = door.act(eng, "change_purchase_order", {"order": number, "lines": [{"line": 1, "quantity": "3"}]},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "quantity_below_progress"
    assert "received 4 and billed 3" in out["text"]
    assert "cannot go below 4" in out["text"]
    card = _change(eng, owner, {"order": number, "lines": [{"line": 1, "quantity": "4"}]})
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "72.00"


def test_rate_and_discount_frozen_after_a_receipt(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.plant_receipt(number, WIRE, "2")
    for fields, field in (({"line": 1, "rate": "19.00"}, "lines.0.rate"),
                          ({"line": 1, "discount_percent": "10"}, "lines.0.discount_percent")):
        out = door.act(eng, "change_purchase_order", {"order": number, "lines": [fields]}, owner)
        assert out["kind"] == "refusal", out
        assert out["code"] == "line_has_progress"
        assert out["field"] == field
        assert f"Line 1 of {number} has receipts or bills" in out["text"]
        assert out["choices"] == []
    card = _change(eng, owner, {"order": number, "lines": [{"line": 1, "quantity": "5"}]})
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"number": number, "total": "90.00", "revision": "2"}


def test_rate_may_change_on_a_clean_line(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"},
                                 {"item": BOARD, "quantity": "2", "rate": "30.00"}])
    shop.plant_receipt(number, WIRE, "2")
    card = _change(eng, owner, {"order": number, "lines": [{"line": 2, "rate": "31.00"}]})
    assert _rows(card)["Line 2 rate"]["value"] == "30.00 → 31.00"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "134.00"


def test_only_a_clean_line_may_be_removed(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"},
                                 {"item": BOARD, "quantity": "2", "rate": "30.00"}])
    shop.plant_receipt(number, WIRE, "2")
    out = door.act(eng, "change_purchase_order", {"order": number, "remove_lines": [1]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "line_has_progress"
    assert f"Line 1 of {number} has receipts or bills, so it cannot be removed." == out["text"]
    card = _change(eng, owner, {"order": number, "remove_lines": [2]})
    rows = _rows(card)
    assert rows["Remove"]["value"] == "Line 2: 2 x Circuit Board @ 30.00 = 60.00"
    assert rows["Old total"]["amounts"] == ["132.00"]
    assert rows["New total"]["amounts"] == ["72.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "72.00"
    assert [ln["line_no"] for ln in shop.order_lines(number)] == [1]


def test_removing_the_last_line_refuses(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    out = door.act(eng, "change_purchase_order", {"order": number, "remove_lines": [1]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "order_needs_line"
    assert number in out["text"]
    card = _change(eng, owner, {"order": number, "remove_lines": [1],
                                "add_lines": [{"item": HOUSING, "quantity": "1", "rate": "120.00"}]})
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "120.00"
    assert [(ln["line_no"], ln["item"]) for ln in shop.order_lines(number)] == [(2, HOUSING)]


def test_header_and_line_dates_change_without_moving_other_lines(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"},
                                 {"item": BOARD, "quantity": "2", "rate": "30.00"}],
                           terms_note="Net 30")
    card = _change(eng, owner, {"order": number, "delivery_date": "2026-11-25", "terms_note": "Net 15",
                                "lines": [{"line": 1, "expected_date": "2026-11-22",
                                           "description": "Urgent hookup wire"}]})
    rows = _rows(card)
    assert rows["Delivery date"]["value"] == "20 Nov 2026 → 25 Nov 2026"
    assert rows["Terms note"]["value"] == "Net 30 → Net 15"
    assert rows["Line 1 expected date"]["value"] == "20 Nov 2026 → 22 Nov 2026"
    assert rows["Line 1 description"]["value"] == "none → Urgent hookup wire"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"] == {"number": number, "total": "132.00", "revision": "2"}
    lines = shop.order_lines(number)
    assert [ln["expected_date"].isoformat() for ln in lines] == ["2026-11-22", "2026-11-20"]
    assert lines[0]["description"] == "Urgent hookup wire"
    assert shop.order_row(number)["terms_note"] == "Net 15"


def test_unknown_line_asks_with_the_line_numbers(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"},
                                 {"item": BOARD, "quantity": "2", "rate": "30.00"}])
    out = door.act(eng, "change_purchase_order", {"order": number, "lines": [{"line": 9, "quantity": "1"}]},
                   owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "line_unknown"
    assert number in out["text"] and "9" in out["text"]
    assert sorted(c["label"] for c in out["choices"]) == ["1", "2"]


def test_change_on_a_cancelled_or_closed_order_refuses(books, shop):
    eng, owner = books
    cancelled = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "cancel_purchase_order", {"order": cancelled}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "change_purchase_order", {"order": cancelled, "lines": [{"line": 1, "quantity": "5"}]},
                   owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_cancelled")
    assert cancelled in out["text"]
    closed = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    card = door.act(eng, "close_purchase_orders", {"orders": [closed]}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "change_purchase_order", {"order": closed, "lines": [{"line": 1, "quantity": "5"}]},
                   owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_closed")
    assert closed in out["text"]


def test_sent_order_warns_to_mail_again(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    shop.set_sent(number)
    card = _change(eng, owner, {"order": number, "lines": [{"line": 1, "quantity": "5"}]})
    assert card["warnings"] == ["The supplier was sent revision 1; mail the order again."]


def test_added_line_checks_item_account_and_discount(books, shop):
    eng, owner = books
    number = shop.mk_order(ELM, [{"item": WIRE, "quantity": "4", "rate": "18.00"}])
    out = door.act(eng, "change_purchase_order",
                   {"order": number, "add_lines": [{"item": "No Such Part", "quantity": "1"}]}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "item_unknown")
    out = door.act(eng, "change_purchase_order",
                   {"order": number, "add_lines": [{"item": FREIGHT, "quantity": "1"}]}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "account_missing")
    out = door.act(eng, "change_purchase_order",
                   {"order": number, "add_lines": [{"item": WIRE, "quantity": "1", "account": "6200"}]},
                   owner)
    assert (out["kind"], out["code"]) == ("refusal", "account_on_stock_line")
    out = door.act(eng, "change_purchase_order",
                   {"order": number, "add_lines": [{"item": WIRE, "quantity": "1", "rate": "18.00",
                                                   "discount_percent": "100"}]}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "bad_discount")
    card = _change(eng, owner, {"order": number, "add_lines": [{"item": FREIGHT, "quantity": "2",
                                                                "account": "Electricity"}]})
    rows = _rows(card)
    assert rows["Add"]["value"] == "2 x Freight @ 60.00 = 120.00"
    assert rows["New total"]["amounts"] == ["192.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["data"]["total"] == "192.00"


def test_added_line_of_a_blocked_item_refuses(books, shop, monkeypatch):
    from erpclaw_core import masters

    eng, owner = books
    number = shop.mk_order(ELM, [{"item": BOARD, "quantity": "2", "rate": "30.00"}])
    real_find = masters.find_item

    def blocked_find(ctx, said):
        found = real_find(ctx, said)
        if found["name"] == WIRE:
            found = dict(found, status="blocked_buy")
        return found

    monkeypatch.setattr(masters, "find_item", blocked_find)
    out = door.act(eng, "change_purchase_order",
                   {"order": number, "add_lines": [{"item": WIRE, "quantity": "1"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "item_blocked"
    assert out["field"] == "add_lines.0.item"
    assert WIRE in out["text"]
    assert out["choices"] == []
