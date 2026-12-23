"""The closing step of an order line and the price check of a bill line, run in the engine.

When every received unit of an order line is billed, what is still open on it in received not billed goes to price
variance, in whichever event brings it there: a receipt, a bill, a return, a credit, or the cancel of a bill or a
receipt. Each closing amount is a row of its own with a posting under the row's id; the cancel of its document turns
it back with an opposite row. A bill at the order's own price passes the price check, also at 0%.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_purchases import line_balance as lb
from erpclaw_purchases import match as matchbox
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t

from test_credit_on_taxed_bill import RECEIVED, ROD, SUPPLIER, VARIANCE, Books

D = Decimal


class Line(Books):
    def bill_card(self, number, quantity, **more) -> dict:
        return self.card("record_bill", supplier=SUPPLIER,
                         lines=[{"item": ROD, "quantity": quantity, "order": number, **more}])

    def bill(self, number, quantity, *taxes, **more) -> str:
        return self.approve(self.bill_card(number, quantity, **more))["data"]["number"]

    def receive_in(self, number, quantity, warehouse):
        self.play("receive_purchase_order", order=number, warehouse=warehouse,
                  lines=[{"line": 1, "received": quantity}])

    def report(self) -> Decimal:
        out = door.act(self.engine, "get_report", {"report": "received_not_billed"}, self.owner)
        return D(out["data"]["total"])

    def whole(self) -> None:
        """The received not billed account is 0.00 and the report says the same."""
        assert self.balance(RECEIVED) == 0
        assert self.report() == 0

    def rows(self) -> list[dict]:
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(select(ot.purchase_line_settlement).order_by(
                ot.purchase_line_settlement.c.created_at)).mappings()]

    def posting_of(self, row) -> tuple[str, list]:
        """The voucher type of the posting under the row's id, the first of them, and its legs."""
        with self.engine.connect() as conn:
            postings = conn.execute(select(m.posting.c.id, m.posting.c.voucher_type).where(
                m.posting.c.voucher_id == row["id"]).order_by(m.posting.c.seq)).all()
            legs = conn.execute(select(m.account.c.name, m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
                m.ledger_entry, m.ledger_entry.c.account_id == m.account.c.id).where(
                m.ledger_entry.c.posting_id == postings[0][0])).all()
        return [p[1] for p in postings], sorted((n, str(d), str(c)) for n, d, c in legs)

    def cleared(self, number) -> Decimal:
        with self.engine.connect() as conn:
            value = conn.execute(select(t.purchase_bill_line.c.cleared).join(
                t.purchase_bill, t.purchase_bill.c.id == t.purchase_bill_line.c.bill_id).where(
                t.purchase_bill.c.number == number)).scalar_one()
        return D(str(value)) if value is not None else D(0)


def _closing(books, source_type, amount) -> dict:
    """The one newest row: its source, amount, posting under its own id, and the report equal to the account."""
    row = books.rows()[-1]
    assert (row["source_type"], D(str(row["amount"]))) == (source_type, D(amount)), row
    types, legs = books.posting_of(row)
    assert types[0] == "purchase_line_settlement"
    assert {name for name, _d, _c in legs} == {RECEIVED, VARIANCE}
    assert books.report() == -books.balance(RECEIVED)
    return row


def _card_text(card) -> str:
    return json.dumps(card)


def test_parts_received_in_two_and_billed_at_once_are_taken_at_the_default_tolerance(books):
    number = books.order("3", "3.3333")
    books.receive(number, "1")
    books.receive(number, "2")
    books.bill(number, "3")
    books.whole()
    assert books.balance(VARIANCE) == 0
    assert books.rows() == []


def test_one_and_nine_hundred_ninety_nine_billed_at_once_leave_nothing_open(books):
    number = books.order("1000", "3.3333")
    books.receive(number, "1")
    books.receive(number, "999")
    books.bill(number, "1000")
    books.whole()
    assert books.balance(VARIANCE) == 0


def test_a_return_closes_the_last_cent_and_the_line_acts_again(books):
    number = books.order("2", "0.025")
    books.receive(number, "2")
    books.bill(number, "1")
    card = books.card("return_to_supplier", receipt="PRN-2026-00001", lines=[{"line": 1, "quantity": "1"}])
    assert "Rounding on PO-2026-00001 line 1: 0.01 to Purchase Price Variance" in _card_text(card)
    books.approve(card)
    _closing(books, "purchase_return", "-0.01")
    books.whole()
    books.receive(number, "1")
    books.bill(number, "1")
    books.whole()


def test_a_credit_closes_the_last_cent_and_the_line_acts_again(books):
    number = books.order("3", "3.3333")
    books.receive(number, "3")
    first, second, third = (books.bill(number, "1") for _ in range(3))
    assert [books.cleared(n) for n in (first, second, third)] == [D("3.33"), D("3.34"), D("3.33")]
    books.give_back("1")
    card, _posted = books.credit(second, "1")
    assert "Rounding on PO-2026-00001 line 1: 0.01" in _card_text(card)
    _closing(books, "supplier_credit", "0.01")
    books.whole()
    books.receive(number, "1")
    books.bill(number, "1")
    books.whole()


def test_a_cancelled_bill_closes_the_last_cent_and_the_bill_is_made_again(books):
    number = books.order("3", "3.3333")
    books.receive(number, "3")
    first = books.bill(number, "1")
    books.bill(number, "1")
    books.give_back("2")
    card = books.card("cancel_bill", bill=first)
    assert "Rounding on PO-2026-00001 line 1: 0.01" in _card_text(card)
    books.approve(card)
    row = _closing(books, "supplier_bill:reversal", "-0.01")
    assert row["reverses_id"] is None
    books.whole()
    books.receive(number, "1")
    assert books.report() == -books.balance(RECEIVED)
    books.bill(number, "1")
    books.whole()


def test_a_cancelled_receipt_closes_the_last_cent_and_the_goods_come_again(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("4", "3.3333")
    books.play("add_warehouse", name="Side Store")
    for _ in range(3):
        books.bill(number, "1")
    books.receive(number, "1")
    books.receive_in(number, "3", "Side Store")
    assert books.rows() == []
    card = books.card("cancel_purchase_receipt", receipt="PRN-2026-00001")
    assert "Rounding on PO-2026-00001 line 1: 0.01" in _card_text(card)
    books.approve(card)
    _closing(books, "purchase_receipt:reversal", "0.01")
    books.whole()
    books.receive(number, "1")
    books.bill(number, "1")
    books.whole()


def test_a_receipt_cancel_turns_back_its_closing_row_and_closes_again(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("6", "3.3333")
    for _ in range(3):
        books.bill(number, "1")
    books.receive(number, "3")
    first = _closing(books, "purchase_receipt", "0.01")
    books.whole()
    books.play("add_warehouse", name="Side Store")
    books.receive_in(number, "3", "Side Store")
    card = books.card("cancel_purchase_receipt", receipt="PRN-2026-00001")
    assert "Turned back" in _card_text(card) and "Rounding on PO-2026-00001 line 1: 0.01" in _card_text(card)
    books.approve(card)
    rows = books.rows()
    assert [(r["source_type"], str(r["amount"]), r["reverses_id"]) for r in rows] == [
        ("purchase_receipt", "0.01", None),
        ("purchase_receipt:reversal", "-0.01", first["id"]),
        ("purchase_receipt:reversal", "0.01", None)]
    types, _legs = books.posting_of(rows[0])
    assert types == ["purchase_line_settlement", "purchase_line_settlement:reversal"]
    assert books.posting_of(rows[2])[0] == ["purchase_line_settlement"]
    books.whole()


def test_a_part_bill_leaves_the_open_units_at_the_order_price_after_each_bill(books):
    number = books.order("3", "3.3333")
    books.receive(number, "1")
    books.receive(number, "2")
    first = books.bill(number, "1")
    assert books.cleared(first) == D("3.33")
    assert books.report() == D("6.67") == -books.balance(RECEIVED)
    second = books.bill(number, "1")
    assert books.cleared(second) == D("3.34")
    assert books.report() == D("3.33") == -books.balance(RECEIVED)
    books.bill(number, "1")
    books.whole()


def test_a_bill_at_the_order_price_passes_at_no_tolerance(books):
    seven = books.order("7", "1.4285")
    books.receive(seven, "7")
    books.bill(seven, "7", rate="1.4285")
    three = books.order("3", "0.105")
    books.receive(three, "3")
    books.bill(three, "3", rate="0.105")
    many = books.order("1000", "3.3333")
    books.receive(many, "1")
    books.bill(many, "1", rate="3.33")
    books.receive(many, "999")
    out = door.act(books.engine, "record_bill", {"supplier": SUPPLIER, "lines": [
        {"item": ROD, "quantity": "999", "order": many, "rate": "3.33"}]}, books.owner)
    assert out["kind"] != "card", out
    assert "billed at 3.33," in json.dumps(out) and "ordered at 3.3333" in json.dumps(out), out


def test_the_price_check_takes_two_bases_and_the_very_amount():
    matchbox.check_price(item=ROD, order="PO", bill_rate=D("1.4285"), base_rate=D("1.4286"), pct=D("0"),
                         currency="USD", quantity=D("7"), own=D("1.4285"))
    matchbox.check_price(item=ROD, order="PO", bill_rate=D("3.33"), base_rate=D("3.3333"), pct=D("0"),
                         currency="USD", quantity=D("1"), own=D("3.3333"))
    with pytest.raises(Refusal) as refused:
        matchbox.check_price(item=ROD, order="PO", bill_rate=D("3.33"), base_rate=D("3.3333"), pct=D("0"),
                             currency="USD", quantity=D("1000"), own=D("3.3333"))
    assert "billed at 3.33, ordered at 3.3333; at least 3.3333 may be billed" in refused.value.message
    assert matchbox.own_rate({"rate": "10.00", "discount_percent": "2.5"}) == D("9.7500")


def test_the_rule_of_a_bill_line_is_pure_figures():
    rows = lb.LineRows((lb.ReceiptRow("a", D("1"), D("3.33")), lb.ReceiptRow("b", D("2"), D("6.67"))))
    first = lb.clears(rows, "a", D("1"), D("3.3333"), "USD")
    rows = lb.changed(rows, bills=(lb.BillRow("a", D("1"), first),))
    second = lb.clears(rows, None, D("1"), D("3.3333"), "USD")
    rows = lb.changed(rows, bills=(lb.BillRow(None, D("1"), second),))
    assert (first, second) == (D("3.33"), D("3.34"))
    assert lb.closing(rows) == 0
    third = lb.clears(rows, None, D("2"), D("3.3333"), "USD")
    assert third == D("3.33") + D("3.33")
    ahead = lb.LineRows(bills=(lb.BillRow(None, D("3"), D("9.99")),))
    assert lb.closing(lb.changed(ahead, receipts=(lb.ReceiptRow("c", D("3"), D("10.00")),))) == D("0.01")
    assert lb.clears(lb.LineRows(), None, D("2"), D("0"), "USD") == D("0.00")


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Line(engine)
    made.set_up()
    return made
