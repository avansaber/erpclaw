"""A payment with no invoice named, from a customer who also has open invoices in another currency: the card and the
question say so, and the card asks even inside the owner's limit. Through the door, on made-up books."""
from __future__ import annotations

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_sales import tables as t

from tests.currency.test_foreign_payment import (CUSTOMER, INVOICE_DAY, PAY_DAY, TODAY, _make_invoice,
                                                  books)  # noqa: F401 (the books fixture)

WITHIN = "Posted within the owner's limit, without a card."


def _usd_invoice(eng, owner, monkeypatch, total="300.00", day=INVOICE_DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Cleaning", "quantity": "1", "rate": total}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def _limit(eng, owner):
    card = door.act(eng, "set_policy_limit", {"amount": "500.00"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"


def _payments(eng) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(t.payment)).scalar_one()


def _pay(eng, owner, monkeypatch, **fields):
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    return door.act(eng, "record_payment", {"customer": CUSTOMER, **fields}, owner)


def test_two_eur_invoices_and_no_invoice_named_is_a_card_that_names_them_and_asks_inside_the_limit(books, monkeypatch):
    eng, owner = books
    first = _make_invoice(eng, owner, monkeypatch, total="400.00")
    second = _make_invoice(eng, owner, monkeypatch, total="200.00")
    _limit(eng, owner)
    out = _pay(eng, owner, monkeypatch, amount="50.00")
    assert out["kind"] == "card", out  # inside the limit, and still a card: it asks
    assert out["warnings"] == [
        f"50.00 USD is not applied to any invoice: {CUSTOMER} has none open in USD on that date. "
        f"{first} and {second} are open in EUR; name one to pay it. "
        f"50.00 USD stays as credit in {CUSTOMER}'s favour."]
    assert "has none open on that date" not in " ".join(out["warnings"])
    assert _payments(eng) == 0
    posted = door.approve(eng, out["card_id"], out["digest"], owner)  # the person may still leave it as credit
    assert posted["kind"] == "posted", posted
    assert _payments(eng) == 1


def test_one_eur_invoice_is_named_in_the_singular(books, monkeypatch):
    eng, owner = books
    only = _make_invoice(eng, owner, monkeypatch)
    out = _pay(eng, owner, monkeypatch, amount="50.00")
    assert out["kind"] == "card", out
    assert out["warnings"] == [
        f"50.00 USD is not applied to any invoice: {CUSTOMER} has none open in USD on that date. "
        f"{only} is open in EUR; name it to pay it. 50.00 USD stays as credit in {CUSTOMER}'s favour."]


def test_more_than_three_eur_invoices_are_counted_not_listed(books, monkeypatch):
    eng, owner = books
    numbers = [_make_invoice(eng, owner, monkeypatch, total=f"{100 + n}.00") for n in range(4)]
    out = _pay(eng, owner, monkeypatch, amount="50.00")
    assert out["kind"] == "card", out
    text = out["warnings"][0]
    assert "4 invoices are open in EUR; name one to pay it." in text
    assert not any(number in text for number in numbers)


def test_two_usd_and_two_eur_invoices_ask_which_usd_invoice_and_say_that_eur_is_open(books, monkeypatch):
    eng, owner = books
    a = _usd_invoice(eng, owner, monkeypatch, "300.00")
    b = _usd_invoice(eng, owner, monkeypatch, "120.00")
    _make_invoice(eng, owner, monkeypatch, total="400.00")
    _make_invoice(eng, owner, monkeypatch, total="200.00")
    out = _pay(eng, owner, monkeypatch, amount="50.00")
    assert out["kind"] == "refusal" and out["code"] == "invoice_ambiguous", out
    assert out["text"] == (
        f"{CUSTOMER} has 2 open invoices in USD: {a} (300.00 outstanding); {b} (120.00 outstanding). "
        "Which should it go to, or oldest first? Invoices in EUR are open too; pay them in a payment of their own.")


def test_one_usd_and_one_eur_invoice_pay_the_usd_one_and_say_in_usd_when_more_is_paid(books, monkeypatch):
    eng, owner = books
    usd = _usd_invoice(eng, owner, monkeypatch, "300.00")
    _make_invoice(eng, owner, monkeypatch, total="400.00")
    out = _pay(eng, owner, monkeypatch, amount="350.00")
    assert out["kind"] == "card", out
    assert out["warnings"] == [
        f"350.00 USD is more than {CUSTOMER} owes on open invoices in USD; 50.00 USD stays as credit in "
        f"{CUSTOMER}'s favour."]
    rows = {row["label"]: row["value"] for row in out["rows"]}
    assert rows["Applied to"] == f"{usd} (300.00 of 300.00 outstanding), now paid"


def test_only_usd_invoices_keep_the_old_words(books, monkeypatch):
    eng, owner = books
    _usd_invoice(eng, owner, monkeypatch, "300.00")
    _limit(eng, owner)
    paid = _pay(eng, owner, monkeypatch, amount="300.00")
    assert paid["kind"] == "posted" and WITHIN in paid["text"], paid
    out = _pay(eng, owner, monkeypatch, amount="50.00")
    assert out["kind"] == "posted" and WITHIN in out["text"], out  # no EUR invoice: no ask, as before
    card = _pay(eng, owner, monkeypatch, amount="900.00")  # over the limit, so a card whose words we can read
    assert card["kind"] == "card", card
    assert card["warnings"][0] == (
        f"900.00 USD is not applied to any invoice ({CUSTOMER} has none open on that date); 900.00 USD stays as "
        f"credit in {CUSTOMER}'s favour.")


def test_an_eur_invoice_dated_after_the_payment_is_not_named(books, monkeypatch):
    eng, owner = books
    _make_invoice(eng, owner, monkeypatch, total="400.00", day=PAY_DAY)  # dated 10 Nov
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "50.00", "date": INVOICE_DAY}, owner)
    assert out["kind"] == "card", out
    assert out["warnings"] == [
        f"50.00 USD is not applied to any invoice ({CUSTOMER} has none open on that date); 50.00 USD stays as "
        f"credit in {CUSTOMER}'s favour."]
