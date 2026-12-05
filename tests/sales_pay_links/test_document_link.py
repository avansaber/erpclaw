"""A read of the invoice document shows a confirmed pay link.

With a confirmed link the read's data carries `pay_link`; without one the data
is today's, and the PDF is byte-identical to before. A credit note and a quote
get no link.
"""
from __future__ import annotations

from sqlalchemy import create_engine, select

from erpclaw_core import door
from erpclaw_core import models as m
from tests.support.demo_books import seed_demo

from pay_link_standin import install_into, plant, plant_slot


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _owner(eng):
    return door.person(eng)


def _invoice(eng):
    owner = _owner(eng)
    _, posted = _play(eng, owner, "create_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1"}]})
    return posted["data"]["number"]


def _read(eng, number, fmt="text"):
    out = door.act(eng, "get_invoice_document", {"invoice": number, "format": fmt}, _owner(eng))
    assert out["kind"] == "read", out
    return out


def _pdf_sha(eng, number):
    _play(eng, _owner(eng), "email_invoice", {"invoice": number})
    with eng.connect() as conn:
        rows = conn.execute(select(m.file_object.c.sha256).where(
            m.file_object.c.voucher_type == "sales_invoice",
            m.file_object.c.media_type == "application/pdf").order_by(
            m.file_object.c.created_at)).scalars().all()
    assert len(rows) == 1, rows
    return rows[0]


def _second_books(other_database):
    """Demo books on the second database, identical to the engine fixture's."""
    eng = create_engine(other_database)
    try:
        seed_demo(eng)
        return eng
    except BaseException:
        eng.dispose()
        raise


def test_invoice_document_shows_a_confirmed_link(engine, monkeypatch):
    install_into(monkeypatch, engine)
    plant_slot(monkeypatch)
    number = _invoice(engine)
    url = "https://buy.stripe.com/demo-document"
    plant(number, url=url)
    out = _read(engine, number)
    assert out["data"]["pay_link"] == {"provider": "stripe", "url": url}, out["data"]
    html = _read(engine, number, "html")
    assert html["data"]["pay_link"] == {"provider": "stripe", "url": url}, html["data"]


def test_invoice_document_without_a_link_has_no_pay_link(engine, monkeypatch):
    install_into(monkeypatch, engine)
    plant_slot(monkeypatch)
    number = _invoice(engine)
    out = _read(engine, number)
    assert out["data"].get("pay_link") is None, out["data"]
    assert set(out["data"]) == {"number", "total", "outstanding", "due_date", "parties"}, out["data"]
    html = _read(engine, number, "html")
    assert html["data"].get("pay_link") is None, html["data"]


def test_credit_note_document_has_no_pay_link(engine, monkeypatch):
    install_into(monkeypatch, engine)
    plant_slot(monkeypatch)
    number = _invoice(engine)
    plant(number, url="https://buy.stripe.com/demo-credit")
    _, posted = _play(engine, _owner(engine), "create_credit_note",
                      {"invoice": number, "everything": True})
    out = _read(engine, posted["data"]["number"])
    assert out["data"].get("pay_link") is None, out["data"]


def test_invoice_pdf_without_a_link_is_byte_identical(engine, other_database, monkeypatch):
    install_into(monkeypatch, engine)  # payments on, but no link for the invoice
    other = _second_books(other_database)
    try:
        number = _invoice(engine)
        assert _invoice(other) == number
        assert _pdf_sha(engine, number) == _pdf_sha(other, number)
    finally:
        other.dispose()
