""""Owed after this bill" never adds a foreign open bill as books money.

The figure is in books money and names it, so each open item counts at its
books figure (its functional outstanding), on record_bill, on submit_bill and
on a bill that takes over its goods receipt. Made-up books only.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_stock import service as stock

TODAY = "2026-11-15"
BILL_DATE = "2026-11-05"
SUPPLIER = "Berlin Parts"
OWED = f"Owed to {SUPPLIER} after this bill"


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _row(card, label):
    return next(r for r in card["rows"] if r["label"] == label)


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Owed Money Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _bill(eng, owner, amount, currency=None, fx=None, submit=True):
    fields = {"supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": amount}],
              "date": BILL_DATE}
    if currency is not None:
        fields["currency"] = currency
        fields["rate"] = fx
    if not submit:
        fields["submit"] = False
    return _play(eng, owner, "record_bill", fields)


def test_record_home_bill_counts_a_foreign_bill_at_its_books_figure(books):
    """The review's example: an open 100.00 EUR bill (110.00 books) and a new
    home bill of 250.00 owe 360.00 USD; main said 350.00 USD."""
    eng, owner = books
    _bill(eng, owner, "100.00", "EUR", "1.1")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    row = _row(card, OWED)
    assert (row["value"], row["amounts"]) == ("360.00 USD", ["360.00"]), row


def test_record_home_bill_with_a_three_place_foreign_bill(books):
    """A 100.125 KWD bill (325.41 books) open: main summed its 100.125 as USD,
    which is not a USD amount, and the card failed; now it owes 575.41 USD."""
    eng, owner = books
    _bill(eng, owner, "100.125", "KWD", "3.25")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": BILL_DATE}, owner)
    assert card["kind"] == "card", card
    assert _row(card, OWED)["value"] == "575.41 USD"


def test_submit_home_draft_counts_a_foreign_bill_at_its_books_figure(books):
    eng, owner = books
    _bill(eng, owner, "100.00", "EUR", "1.1")
    _, draft = _bill(eng, owner, "250.00", submit=False)
    card = door.act(eng, "submit_bill", {"bill": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    row = _row(card, "Owed to this supplier after this bill")
    assert (row["value"], row["amounts"]) == ("360.00 USD", ["360.00"]), row


def test_foreign_bill_owed_after_is_unchanged(books):
    """The foreign branch already counted books figures: 110.00 + 250.00 USD."""
    eng, owner = books
    _bill(eng, owner, "250.00")
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": BILL_DATE, "currency": "EUR", "rate": "1.1"}, owner)
    assert card["kind"] == "card", card
    assert _row(card, OWED)["value"] == "360.00 USD"


# --- the takeover branch, on the seeded books -----------------------------------------

def test_takeover_bill_counts_a_foreign_bill_at_its_books_figure(engine):
    """Goods received 300.00 still owed and an open 100.00 EUR bill (110.00
    books): the bill naming the receipt owes 410.00 USD; main said 400.00."""
    owner = door.person(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", None, default=True)
        item_id = new_id()
        conn.execute(m.item.insert().values(id=item_id, company_id=ctx.company_id, name="Copper Rod",
                                            unit="unit", standard_rate="10.00"))
        stock.make_stock_item(ctx, item_id, "moving_average", None)
        conn.execute(m.party.insert().values(id=new_id(), company_id=ctx.company_id,
                                             kind="supplier", name=SUPPLIER))
    _, received = _play(engine, owner, "record_goods_received", {
        "supplier": SUPPLIER, "lines": [{"item": "Copper Rod", "quantity": "30", "rate": "10.00"}],
        "date": "2026-10-20", "settlement": "still_owed"})
    _play(engine, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "100.00"}],
        "date": "2026-10-20", "currency": "EUR", "rate": "1.1"})
    card = door.act(engine, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "300.00"}],
        "date": "2026-10-21", "goods_received": received["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    assert _row(card, OWED)["value"] == "410.00 USD"
