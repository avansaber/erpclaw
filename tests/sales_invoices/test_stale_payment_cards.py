"""A waiting card that names something which changes before the Yes posts nothing: the Yes gives a fresh card with
what the books hold now. A payment card that names an open invoice in another currency, which is then cancelled; and a
deposit card that names the default deposit account, which is then replaced by another one. Through the door, on
made-up books.
"""
from __future__ import annotations

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_sales import tables as t

from tests.currency.test_foreign_payment import CUSTOMER, PAY_DAY, _make_invoice
from tests.currency.test_foreign_payment import books as foreign_books  # noqa: F401 (the books fixture)
from tests.sales_deposits.deposit_books import DEPOSIT_ACCOUNT, TODAY, act, play, quote, rows
from tests.sales_deposits.deposit_books import books as deposit_books  # noqa: F401 (the books fixture)


def _count(eng, table) -> int:
    with eng.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar_one()


def _approved(eng, owner, card) -> dict:
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] in ("card", "posted"), out
    return out


def test_a_payment_card_whose_named_invoice_is_cancelled_posts_nothing_and_gives_a_fresh_card(foreign_books,
                                                                                               monkeypatch):
    eng, owner = foreign_books
    other = _make_invoice(eng, owner, monkeypatch, total="400.00")
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {"customer": CUSTOMER, "amount": "50.00"}, owner)
    assert card["kind"] == "card", card
    assert any(f"{other} is open in EUR" in w for w in card["warnings"]), card["warnings"]
    cancel = door.act(eng, "cancel_invoice", {"invoice": other}, owner)
    assert cancel["kind"] == "card", cancel
    assert _approved(eng, owner, cancel)["kind"] == "posted"
    fresh = _approved(eng, owner, card)
    assert fresh["kind"] == "card", fresh
    assert fresh["card_id"] != card["card_id"]
    assert not any(other in w for w in fresh["warnings"]), fresh["warnings"]
    assert _count(eng, t.payment) == 0
    assert _approved(eng, owner, fresh)["kind"] == "posted"
    assert _count(eng, t.payment) == 1


def test_a_deposit_card_whose_account_is_replaced_posts_nothing_and_gives_a_fresh_card(deposit_books, monkeypatch):
    eng, owner = deposit_books
    number = quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit", {"estimate": number, "percent": "10"}, TODAY, monkeypatch)
    old = f"{DEPOSIT_ACCOUNT['number']} {DEPOSIT_ACCOUNT['name']}"
    assert ("Account", old) in rows(card)
    invoices = _count(eng, t.invoice)
    # the account the card took by its name is renamed, and a new account takes that name
    play(eng, owner, "change_account", {"account": DEPOSIT_ACCOUNT["number"], "name": "Old Deposits"}, TODAY,
         monkeypatch)
    play(eng, owner, "add_account", {**DEPOSIT_ACCOUNT, "number": "2170"}, TODAY, monkeypatch)
    fresh = _approved(eng, owner, card)
    assert fresh["kind"] == "card", fresh
    assert fresh["card_id"] != card["card_id"]
    assert ("Account", f"2170 {DEPOSIT_ACCOUNT['name']}") in rows(fresh)
    assert _count(eng, t.invoice) == invoices
    assert _approved(eng, owner, fresh)["kind"] == "posted"
    assert _count(eng, t.invoice) == invoices + 1
