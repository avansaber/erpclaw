"""The balances of an OFX/QBO statement go through the money check of the lines, before any card.

The start and end balances went to the commit as bare `Decimal`s; a balance not at the books scale
("100.5", "0") passed the card and died on the scale CHECK at the commit, a balance of 10^15 or more was
stored, and a balance past the decimal context crashed the parser. The refusal
`statement_out_of_balance` printed an empty sum of lines as "0", not at the books scale ("0.00").
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door, setup

OFX = (Path(__file__).parent / "fixtures" / "statement.ofx").read_text()  # 1 line of +100.00, balance 500.00


def _books(currency: str):
    eng = empty_books()
    setup.create_company(eng, "Balance Co", currency=currency)
    db.mark_demo(eng)
    owner = door.person(eng)
    for action, fields in (("add_cash_account", {}),
                           ("add_bank_account", {"name": "Savings ··4421", "account_no": "··4421"})):
        _approve(eng, owner, door.act(eng, action, fields, owner))
    return eng, owner


@pytest.fixture
def fresh():
    eng, owner = _books("USD")
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def fresh_kwd():
    eng, owner = _books("KWD")
    try:
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _ofx(balance: str, amount: str = "+100.00") -> str:
    return OFX.replace("<BALAMT>500.00", f"<BALAMT>{balance}").replace("<TRNAMT>+100.00", f"<TRNAMT>{amount}")


def _import(eng, owner, content, file_name="balance.ofx"):
    return door.act(eng, "import_statement", {"account": "1120", "file_name": file_name, "content": content}, owner)


def _refused(eng, owner, content, code):
    """Refused with `code`; on a card, the approval must refuse with it too, never raise. Nothing is stored."""
    out = _import(eng, owner, content)
    if out["kind"] == "card":
        out = door.approve(eng, out["card_id"], out["digest"], owner)
    assert (out["kind"], out.get("code")) == ("refusal", code), out
    with eng.connect() as conn:
        assert conn.execute(select(t.statement.c.id)).first() is None
    return out


def _statement(eng):
    with eng.connect() as conn:
        (row,) = conn.execute(select(t.statement)).mappings().all()
    return dict(row)


# ---------------------------------------------------------------- balances at the books scale


@pytest.mark.parametrize("balance, start, end", [("100.5", "0.50", "100.50"), ("0", "-100.00", "0.00"),
                                                 ("+500", "400.00", "500.00")])
def test_short_balance_is_stored_at_the_books_scale(fresh, balance, start, end):
    eng, owner = fresh
    card = _import(eng, owner, _ofx(balance))
    rows = _rows(card)
    assert (rows["Start balance"], rows["End balance"]) == (start, end)
    assert rows["Balance check"] == f"{start} + 100.00 = {end}, matches"
    _approve(eng, owner, card)
    stored = _statement(eng)
    assert (format(stored["start_balance"], "f"), format(stored["end_balance"], "f")) == (start, end)


def test_off_scale_end_balance_refuses_before_the_card(fresh):
    eng, owner = fresh
    out = _refused(eng, owner, _ofx("100.555"), "bad_amount")
    assert out["text"] == "End balance 100.555 is not a plain amount in USD."


@pytest.mark.parametrize("balance", ["1000000000000000.00", "1E+20"])
def test_too_large_end_balance_refuses_before_the_card(fresh, balance):
    eng, owner = fresh
    out = _refused(eng, owner, _ofx(balance), "bad_amount")
    assert out["text"].startswith("End balance ")
    assert out["text"].endswith(" is not a plain amount in USD.")


def test_too_large_start_balance_refuses_before_the_card(fresh):
    """The end fits; the start (end less the lines) is 10^15 or more."""
    eng, owner = fresh
    out = _refused(eng, owner, _ofx("999999999999999.00", amount="-100.00"), "bad_amount")
    assert out["text"] == "Start balance 1000000000000099.00 is not a plain amount in USD."


@pytest.mark.parametrize("value", ["1E+9999999", "sNaN"])
@pytest.mark.parametrize("figure", ["balance", "amount"])
def test_figure_the_parser_cannot_add_is_unreadable(fresh, figure, value):
    """1E+9999999 overflowed the parser's sum and sNaN raised in it; each refuses as an unreadable file."""
    eng, owner = fresh
    content = _ofx(value) if figure == "balance" else _ofx("500.00", amount=value)
    out = _refused(eng, owner, content, "statement_unreadable")
    assert out["text"] == "balance.ofx cannot be read: bad amount."


# ---------------------------------------------------------------- the refusal prints at the books scale


def test_out_of_balance_prints_an_empty_sum_at_the_books_scale(fresh):
    """The one line is already imported, so the lines sum to nothing."""
    eng, owner = fresh
    _approve(eng, owner, _import(eng, owner, _ofx("500.00"), "february.ofx"))
    out = _import(eng, owner, _ofx("501.00"), "february-fixed.ofx")
    assert (out["kind"], out["code"]) == ("refusal", "statement_out_of_balance"), out
    assert out["text"] == "Start 401.00 plus lines 0.00 is 401.00, but the file says 501.00."


def test_out_of_balance_prints_every_figure_at_the_books_scale_kwd(fresh_kwd):
    eng, owner = fresh_kwd
    _approve(eng, owner, _import(eng, owner, _ofx("500.5", amount="+100.000"), "february.ofx"))
    out = _import(eng, owner, _ofx("501", amount="+100.000"), "february-fixed.ofx")
    assert (out["kind"], out["code"]) == ("refusal", "statement_out_of_balance"), out
    assert out["text"] == "Start 401.000 plus lines 0.000 is 401.000, but the file says 501.000."
    assert _statement(eng)["end_balance"] == Decimal("500.500")
