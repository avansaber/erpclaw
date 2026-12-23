"""The closing amount on the cards: its words, the receipt and bill cards that make one, and the cancel cards that
turn one back.

A cancel turns back each closing row of its document by reversing the row's posting. Its card checks each of those
reversals as the ledger will, on the cancel's date, so a card that cannot post is never shown: a cancel dated
before the closing row, or a price variance account archived after it, is refused at the card and nothing is
written.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_purchases import line_balance as lb
from erpclaw_purchases import order_tables as ot

from test_credit_on_taxed_bill import RECEIVED, ROD, VARIANCE
from test_line_closing import Line, _card_text, _closing

D = Decimal


def _item(amount: str) -> lb.Closing:
    return lb.Closing("line", "PO-2026-00007", 2, D(amount))


@pytest.mark.parametrize(("currency", "rounding", "rest", "shown_rounding", "shown_rest"), [
    ("USD", "0.05", "0.06", "0.05", "0.06"),
    ("JPY", "5", "6", "5", "6"),
    ("KWD", "0.005", "0.006", "0.005", "0.006"),
])
def test_up_to_five_smallest_units_is_rounding_and_above_is_a_rest(currency, rounding, rest, shown_rounding,
                                                                    shown_rest):
    for amount in (rounding, "-" + rounding):
        assert lb.words(_item(amount), currency) == (
            "Rounding", f"Rounding on PO-2026-00007 line 2: {shown_rounding} to Purchase Price Variance")
    for amount in (rest, "-" + rest):
        assert lb.words(_item(amount), currency) == (
            "Rest", f"Rest of PO-2026-00007 line 2: {shown_rest} to Purchase Price Variance, because the bills "
                    "cleared another amount than the goods received were worth")


def test_a_rest_shows_every_place_of_its_currency():
    assert lb.words(_item("1234.5"), "USD")[1].startswith("Rest of PO-2026-00007 line 2: 1,234.50 to ")
    assert lb.words(_item("1234"), "JPY")[1].startswith("Rest of PO-2026-00007 line 2: 1,234 to ")
    assert lb.words(_item("1.2"), "KWD")[1].startswith("Rest of PO-2026-00007 line 2: 1.200 to ")


def test_the_receipt_card_shows_the_closing_amount_it_writes(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("3", "3.3333")
    for _ in range(3):
        books.bill(number, "1")
    card = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "3"}])
    assert "Rounding on PO-2026-00001 line 1: 0.01 to Purchase Price Variance" in _card_text(card)
    books.approve(card)
    _closing(books, "purchase_receipt", "0.01")
    assert books.balance(VARIANCE) == D("-0.01")
    books.whole()


def test_the_bill_card_shows_the_closing_amount_it_writes(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("4", "0.005")
    # Three bills ahead of the goods clear 0.01 each; the four units come in worth 0.02. The last unit's bill clears
    # nothing, and the 0.01 cleared beyond the goods' worth comes back from price variance.
    for _ in range(3):
        books.bill(number, "1")
    books.receive(number, "4")
    assert books.report() == D("-0.01")
    card = books.bill_card(number, "1")
    assert "Rounding on PO-2026-00001 line 1: 0.01 to Purchase Price Variance" in _card_text(card)
    last = books.approve(card)["data"]["number"]
    assert books.cleared(last) == 0
    _closing(books, "supplier_bill", "-0.01")
    # The last bill's own 0.01 cleared nothing, so it went to price variance with the bill; the closing row adds the
    # 0.01 the earlier bills cleared beyond the goods' worth: 0.04 billed for goods worth 0.02.
    assert books.balance(VARIANCE) == D("0.02")
    books.whole()


def _written(books) -> tuple:
    """What a refused card must leave as it was: the closing rows, the postings, and the receipts' states."""
    with books.engine.connect() as conn:
        return (conn.execute(select(func.count()).select_from(ot.purchase_line_settlement)).scalar_one(),
                conn.execute(select(func.count()).select_from(m.posting)).scalar_one(),
                sorted(conn.execute(select(ot.purchase_receipt.c.number, ot.purchase_receipt.c.status)).all()))


def _refused_at_card(books, action, **fields) -> dict:
    out = door.act(books.engine, action, fields, books.owner)
    assert out["kind"] == "refusal", out
    return out


def test_a_receipt_cancel_dated_before_its_closing_row_is_refused_at_the_card(books, monkeypatch):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("4", "3.3333")
    for _ in range(3):
        books.bill(number, "1")
    # Books as the last release left them: the receipt that brought every billed unit in left the 0.01 open.
    with monkeypatch.context() as patched:
        patched.setattr(lb, "settle", lambda *args, **kwargs: [])
        books.receive(number, "3")
    assert books.rows() == [] and books.report() == D("0.01")
    # The next receipt of the line has every unit rejected, so it posts nothing; it closes the 0.01.
    books.play("receive_purchase_order", order=number, date="2026-11-15",
               lines=[{"line": 1, "received": "1", "rejected": "1", "reason": "Bent"}])
    row = _closing(books, "purchase_receipt", "0.01")
    assert row["posting_date"].isoformat() == "2026-11-15"
    books.whole()
    before = _written(books)

    out = _refused_at_card(books, "cancel_purchase_receipt", receipt="PRN-2026-00002", date="2026-11-14")
    assert out["code"] == "reversal_before_original", out
    assert _written(books) == before

    card = books.card("cancel_purchase_receipt", receipt="PRN-2026-00002", date="2026-11-15")
    text = _card_text(card)
    assert "Turned back" in text and "Rounding on PO-2026-00001 line 1: 0.01" in text
    books.approve(card)
    rows = books.rows()
    assert [(r["source_type"], str(r["amount"]), r["reverses_id"]) for r in rows] == [
        ("purchase_receipt", "0.01", None),
        ("purchase_receipt:reversal", "-0.01", row["id"]),
        ("purchase_receipt:reversal", "0.01", None)]
    books.whole()


def test_a_receipt_cancel_after_price_variance_was_archived_is_refused_at_the_card(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("3", "3.3333")
    for _ in range(3):
        books.bill(number, "1")
    books.receive(number, "3")
    _closing(books, "purchase_receipt", "0.01")
    # The chart keeps the one holder of a role live, so the account is archived in the books themselves here.
    with books.engine.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.name == VARIANCE).values(frozen=True))
    before = _written(books)

    out = _refused_at_card(books, "cancel_purchase_receipt", receipt="PRN-2026-00001")
    assert out["code"] == "frozen_account", out
    assert VARIANCE in out["text"], out
    assert _written(books) == before
    assert books.balance(RECEIVED) == 0


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Line(engine)
    made.set_up()
    return made
