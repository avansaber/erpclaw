"""A bill brought in from earlier books is paid by its old number: the card and the refusals show that number, and a
number that is one bill's in these books and another's old number is refused with a working name for each."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import approvals
from erpclaw_core import supplier_payments as sp
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from tests.make_bill.test_made_bills import INITECH, _bill, _item, _make, _ok, _opening, books  # noqa: F401

PAID = "{0} of {0} owed; 0.00 remains"


def _pay(amount: str, *bills: str) -> dict:
    out = {"supplier": INITECH, "amount": amount, "date": "2026-10-26"}
    return {**out, "bills": list(bills)} if bills else out


def _card(engine, args: dict):
    card = approvals.propose(engine, REGISTRY.contracts["pay_supplier"], args)
    assert card.status == "card", card.text
    return card


def _refused(engine, args: dict) -> Refusal:
    with pytest.raises(Refusal) as caught:
        approvals.propose(engine, REGISTRY.contracts["pay_supplier"], args)
    return caught.value


def _approve(engine, card) -> None:
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text


def _applied(card) -> list[tuple[str, str]]:
    return [(label.removeprefix("Applied to "), value)
            for label, value in card.card["lines"] if label.startswith("Applied to ")]


def _brought_in(engine, amount: str, old_number: str) -> str:
    out, = _make(engine, _opening(engine, INITECH, amount, {"original_date": "2025-12-15", "old_number": old_number}))
    return out["number"]


def test_a_brought_in_bill_named_by_its_old_number_shows_that_number(books):
    first, second = _brought_in(books, "100.00", "INV-2"), _brought_in(books, "80.00", "INV-3")
    shown = f"{first} (old number INV-2)"
    card = _card(books, _pay("100.00", "inv-2"))
    assert _applied(card) == [(shown, PAID.format("100.00"))]

    short = _refused(books, _pay("100.00", "INV-3", "INV-2"))
    assert short.code == "named_bill_unpaid" and f"leave out {second} (old number INV-3)." in short.message

    _ok(books, "hold_bill", {"bill": first})
    held = _refused(books, _pay("100.00", "INV-2"))
    assert held.code == "bills_on_hold" and f"{shown}: on hold." in held.message
    skipped = _card(books, _pay("80.00"))
    assert dict(skipped.card["lines"])[f"Skipped {shown}"] == "100.00"
    _ok(books, "release_bill", {"bill": first})

    _approve(books, _card(books, _pay("100.00", "INV-2")))
    assert _item(books, _bill(books, first)["id"])["status"] == "paid"
    assert _item(books, _bill(books, second)["id"])["status"] == "open"


def test_a_number_that_is_one_bills_and_another_bills_old_number_names_neither(books, monkeypatch):
    own = _ok(books, "record_bill", {"supplier": INITECH, "date": "2026-10-01",
                                     "lines": [{"account": "6100", "amount": "100.00"}]}).data["number"]
    other = _brought_in(books, "70.00", own)

    refusal = _refused(books, _pay("70.00", own))
    assert refusal.code == "bill_ambiguous", refusal.message
    assert f"{own} is the number of an open bill of {INITECH} and also the old number of another" in refusal.message
    assert f"{other} (old number {own})" in refusal.message
    names = refusal.message.split("Name the bill you mean: ")[1].removesuffix(".").split(", ")
    assert sorted(names) == sorted([f"books number {own}", other])

    # the way on past one card offers the same names back
    with monkeypatch.context() as patch:
        patch.setattr(sp, "ALWAYS_FITS", 0)
        patch.setattr(sp, "CARD_SPARE_LINES", 92)  # one bill fits
        long = _refused(books, _pay("170.00", *names))
        assert long.code == "payment_bills_limit", long.message
        assert long.data["choices"][0]["ref"]["bills"][0] in names

    by_books = _card(books, _pay("100.00", f"books number {own}"))
    assert _applied(by_books) == [(own, PAID.format("100.00"))]
    by_new = _card(books, _pay("70.00", other))
    assert _applied(by_new) == [(f"{other} (old number {own})", PAID.format("70.00"))]
    _approve(books, by_books)
    assert _item(books, _bill(books, other)["id"])["outstanding"] == Decimal("70.00")
    _approve(books, _card(books, _pay("70.00", other)))
    assert [_item(books, _bill(books, number)["id"])["status"] for number in (own, other)] == ["paid", "paid"]
