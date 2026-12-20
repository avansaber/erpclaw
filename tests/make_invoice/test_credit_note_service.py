"""A credit note made for another plugin: the same plan, figures, stock return and refusals as the owner's
`create_credit_note`, keyed by the caller's operation key.

The books sell through the made-invoice service, as a later caller does, and credit through the credit-note
service pair; the owner's tool credits the same line for the comparison.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t

import maker_plugin
from make_books import Books, books, play  # books: the fixture

D = Decimal
SUPPLIER = "Elm Bearing Foundry"


def _item_id(books: Books, name: str) -> str:
    with books.engine.connect() as conn:
        books.ids[name] = conn.execute(select(m.item.c.id).where(
            m.item.c.company_id == books.company, m.item.c.name == name)).scalar_one()
    return books.ids[name]


@pytest.fixture
def sold(books: Books, monkeypatch):
    """Hooli; VAT 10% on sales; Circuit Board, 40 received at 30.00 each (1,200.00); Pump, by serial, A-1 and
    B-1 received at 120.00 each; 3 boards sold at 45.00 with VAT through the made-invoice service on
    INV-2026-00001 (135.00 plus 13.50 tax, 148.50, nothing paid)."""
    books.customer("Hooli", "payables@hooli.example")
    for action, fields in (
            ("add_supplier", {"name": SUPPLIER}),
            ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "10"}),
            ("add_item", {"name": "Circuit Board", "price": "45.00", "unit": "each", "kind": "stock",
                          "valuation_method": "fifo"}),
            ("add_item", {"name": "Pump", "price": "180.00", "unit": "each", "kind": "stock",
                          "valuation_method": "fifo", "serial_tracked": True}),
            ("record_goods_received", {
                "supplier": SUPPLIER, "warehouse": "Main Warehouse", "settlement": "still_owed",
                "lines": [{"item": "Circuit Board", "quantity": "40", "rate": "30.00"},
                          *[{"item": "Pump", "quantity": "1", "rate": "120.00", "first_serial": number,
                             "serial_count": 1} for number in ("A-1", "B-1")]]})):
        play(books.engine, books.owner, action, fields, None, monkeypatch)
    _item_id(books, "Circuit Board")
    _item_id(books, "Pump")
    books.plant(monkeypatch)
    _, out = books.make([{"customer_id": books.ids["Hooli"], "lines": [
        {"item_id": books.ids["Circuit Board"], "quantity": "3", "rate": "45.00", "taxes": ["VAT"]}]}])
    assert out.status == "committed", out.text
    inv = books.invoice("INV-2026-00001")
    assert (inv["total"], inv["outstanding"]) == (D("148.50"), D("148.50"))
    return books


def _board(books: Books, key: str, **extra) -> dict:
    return {"invoice": "INV-2026-00001", "items": [{"item_id": books.ids["Circuit Board"], "quantity": "1"}],
            "operation_key": key, **extra}


def _ctx_call(books: Books, caller: str, service: str, inp: dict) -> dict:
    with books.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=books.company), caller, service, inp)


def _credit(books: Books, *credits: dict):
    return books.run(maker_plugin.CREDIT_CARD, credits=list(credits))


def _legs(out: dict) -> list[tuple]:
    return sorted((ln["account_number"], ln["party"], ln["debit"], ln["credit"]) for ln in out["lines"])


def _notes(books: Books) -> list[dict]:
    with books.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.credit_note).where(
            t.credit_note.c.company_id == books.company).order_by(t.credit_note.c.number)).mappings()]


def _returns(books: Books, note_id: str) -> list[tuple]:
    r, cl = t.credit_note_return, t.credit_note_line
    with books.engine.connect() as conn:
        return [tuple(row) for row in conn.execute(select(r.c.quantity, r.c.cost).join(
            cl, cl.c.id == r.c.credit_note_line_id).where(cl.c.credit_note_id == note_id))]


BOARD_LEGS = [("1200", "Hooli", D("0.00"), D("49.50")), ("1300", None, D("30.00"), D("0.00")),
              ("2210", None, D("4.50"), D("0.00")), ("4100", None, D("45.00"), D("0.00")),
              ("5100", None, D("0.00"), D("30.00"))]


def test_service_credit_equals_tool(sold: Books):
    """Test 8: the service credits 1 board: 45.00 plus 4.50 tax, 49.50 off, 99.00 still owed, the board back at
    30.00; its preview shows the posting the write makes and the tool's card rows. The tool's credit of the
    same line gives the same figures and posting; the invoice state reads both notes back."""
    preview = _ctx_call(sold, maker_plugin.NAME, "sales.preview_make_credit_note", _board(sold, "first-board"))
    assert (preview["number"], preview["invoice"], preview["total"], preview["outstanding"]) == (
        None, "INV-2026-00001", "49.50", "99.00")
    rows = [(r["label"], r["value"]) for r in preview["card_rows"]]
    assert ("Credit", "line 1: 1 x Circuit Board @ 45.00 = 45.00 plus VAT 4.50") in rows
    assert ("Back into stock", "1 into Main Warehouse against INV-2026-00001 at 30.00") in rows
    assert ("Total credit", "49.50 USD") in rows and ("Outstanding after", "99.00 USD") in rows
    assert ["sales_invoice", sold.invoice("INV-2026-00001")["id"]] in preview["read_set"]
    _, out = _credit(sold, _board(sold, "first-board"))
    assert out.status == "committed", out.text
    made = out.data["outs"][0]
    assert (made["number"], made["total"], made["outstanding"]) == ("CN-2026-00001", "49.50", "99.00")
    assert _legs(made) == _legs(preview)
    service = _notes(sold)[0]
    assert service["total"] == D("49.50")
    assert sold.posting("sales_credit_note", service["id"]) == BOARD_LEGS
    assert _returns(sold, service["id"]) == [(D("1"), D("30.00"))]
    inv = sold.invoice("INV-2026-00001")
    assert (inv["outstanding"], inv["status"]) == (D("99.00"), "submitted")
    _, posted = play(sold.engine, sold.owner, "create_credit_note", {
        "invoice": "INV-2026-00001", "items": [{"item": "Circuit Board", "quantity": "1"}]},
        None, sold.monkeypatch)
    assert posted["data"] == {"number": "CN-2026-00002", "total": "49.50"}
    tool = _notes(sold)[1]
    assert sold.posting("sales_credit_note", tool["id"]) == BOARD_LEGS
    assert _returns(sold, tool["id"]) == [(D("1"), D("30.00"))]
    state = _ctx_call(sold, maker_plugin.NAME, "sales.invoice_state", {"number": "INV-2026-00001"})
    assert (state["total"], state["credited"], state["outstanding"]) == ("148.50", "99.00", "49.50")
    assert sorted((row["number"], row["amount"]) for row in state["credit_notes"]) == [
        ("CN-2026-00001", "49.50"), ("CN-2026-00002", "49.50")]


def test_repeat_operation_key_posts_once(sold: Books):
    """Test 9: the same credit sent twice under the key credit-once makes one note, CN-2026-00001; the repeat's
    preview and write answer that note and post nothing more. Only a card that declares the write makes one,
    and a note on a line the invoice does not have is refused as the tool refuses it."""
    _, first = _credit(sold, _board(sold, "credit-once"))
    assert first.status == "committed", first.text
    assert first.data["numbers"] == ["CN-2026-00001"]
    again = _ctx_call(sold, maker_plugin.NAME, "sales.preview_make_credit_note", _board(sold, "credit-once"))
    assert (again["number"], again["total"], again["outstanding"]) == ("CN-2026-00001", "49.50", "99.00")
    _, second = _credit(sold, _board(sold, "credit-once"))
    assert second.status == "committed", second.text
    assert second.data["numbers"] == ["CN-2026-00001"]
    assert second.data["outs"][0]["credit_note_id"] == first.data["outs"][0]["credit_note_id"]
    assert len(_notes(sold)) == 1
    with sold.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.posting).where(
            m.posting.c.company_id == sold.company,
            m.posting.c.voucher_type == "sales_credit_note")).scalar_one() == 1
    assert sold.invoice("INV-2026-00001")["outstanding"] == D("99.00")
    with pytest.raises(Refusal) as exc:
        _ctx_call(sold, maker_plugin.NAME, "sales.make_credit_note", _board(sold, "outside-card"))
    assert exc.value.code == "service_outside_commit"
    with pytest.raises(Refusal) as exc:
        _ctx_call(sold, "reports", "sales.make_credit_note", _board(sold, "outside-card"))
    assert exc.value.code == "undeclared_service"
    with pytest.raises(Refusal) as exc:
        _credit(sold, {**_board(sold, "wrong-line"),
                       "items": [{"item_id": sold.ids["Pump"], "quantity": "1"}]})
    assert exc.value.code == "item_not_on_invoice"
    with pytest.raises(Refusal) as exc:
        _credit(sold, {**_board(sold, "both-ways"), "everything": True})
    assert exc.value.code == "service_input"
    assert len(_notes(sold)) == 1


def test_service_credit_returns_serial(sold: Books):
    """Test 10: Pump B-1 sold on INV-2026-00002, line 1, at 180.00 with VAT (18.00 tax, 198.00) and cost
    120.00. The service credits that line naming B-1: 180.00 plus 18.00 tax, 198.00 off, and B-1 is on hand
    again at its cost of 120.00."""
    _, posted = play(sold.engine, sold.owner, "create_invoice", {
        "customer": "Hooli", "items": [{"item": "Pump", "quantity": "1", "rate": "180.00", "serial": "B-1",
                                        "taxes": ["VAT"]}]}, None, sold.monkeypatch)
    assert posted["data"] == {"number": "INV-2026-00002", "total": "198.00"}
    credit = {"invoice": "INV-2026-00002", "operation_key": "pump-back",
              "items": [{"item_id": sold.ids["Pump"], "quantity": "1", "line": 1, "serial": "B-1"}]}
    preview = _ctx_call(sold, maker_plugin.NAME, "sales.preview_make_credit_note", credit)
    rows = [(r["label"], r["value"]) for r in preview["card_rows"]]
    assert ("Back into stock", "1 into Main Warehouse against INV-2026-00002 at 120.00") in rows
    assert ("Serial B-1", "1 each, serial B-1") in rows
    _, out = _credit(sold, credit)
    assert out.status == "committed", out.text
    made = out.data["outs"][0]
    assert (made["number"], made["total"], made["outstanding"]) == ("CN-2026-00001", "198.00", "0.00")
    note = _notes(sold)[0]
    assert sold.posting("sales_credit_note", note["id"]) == [
        ("1200", "Hooli", D("0.00"), D("198.00")), ("1300", None, D("120.00"), D("0.00")),
        ("2210", None, D("18.00"), D("0.00")), ("4100", None, D("180.00"), D("0.00")),
        ("5100", None, D("0.00"), D("120.00"))]
    assert _returns(sold, note["id"]) == [(D("1"), D("120.00"))]
    inv = sold.invoice("INV-2026-00002")
    assert (inv["outstanding"], inv["status"]) == (D("0.00"), "credited")
    back = door.act(sold.engine, "get_serial", {"serial": "B-1"}, sold.owner)
    assert back["kind"] == "read", back
    assert back["data"] == {"serial": "B-1", "item": "Pump", "status": "on_hand", "warehouse": "Main Warehouse"}
