"""An invoice in a foreign currency for goods cannot be given a discount: the discount is refused with the code
foreign_discount_unsupported, and nothing posts."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t
from erpclaw_stock import service as stock

TODAY = "2026-11-15"
WORDS = "A discount on a foreign invoice is not in ERPClaw yet."


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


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
        _play(eng, owner, "set_up_company", {
            "name": "Foreign Goods Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_customer", {"name": "Berlin Dental"})
        _play(eng, owner, "add_supplier", {"name": "Supply Co"})
        with eng.begin() as conn:
            stock.create_warehouse(company_ctx(conn), "Main Store", default=True)
        _play(eng, owner, "add_item", {"name": "Bearing", "price": "28.00", "unit": "each", "kind": "stock"})
        _play(eng, owner, "record_goods_received", {
            "supplier": "Supply Co", "warehouse": "Main Store", "settlement": "still_owed",
            "lines": [{"item": "Bearing", "quantity": "10", "rate": "12.00"}]})
        _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _counts(eng):
    with eng.connect() as conn:
        return {
            "discount": conn.execute(select(func.count()).select_from(t.discount)).scalar(),
            "approval": conn.execute(select(func.count()).select_from(m.approval)).scalar(),
            "posting": conn.execute(select(func.count()).select_from(m.posting)).scalar(),
        }


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one())


def test_a_foreign_invoice_for_goods_cannot_be_discounted(books):
    eng, owner = books
    number = _play(eng, owner, "create_invoice", {
        "customer": "Berlin Dental", "currency": "EUR",
        "items": [{"item": "Bearing", "quantity": "2", "rate": "40.00"}]})["data"]["number"]
    inv = _invoice(eng, number)
    assert inv["currency"] == "EUR" and inv["rate"] is not None
    owed, before = inv["outstanding"], _counts(eng)
    for fields in ({"amount": "10.00"}, {"percent": "10"}):
        out = door.act(eng, "apply_invoice_discount", dict(fields, invoice=number), owner)
        assert out["kind"] == "refusal", out
        assert (out["code"], out["text"]) == ("foreign_discount_unsupported", WORDS), out
    assert _invoice(eng, number)["outstanding"] == owed
    assert _counts(eng) == before
