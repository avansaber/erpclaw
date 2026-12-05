"""Returns to suppliers through the door, on fresh made-up books."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
ITEM = "Circuit Board"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Return Test Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        _posted(eng, owner, "add_supplier", {"name": SUPPLIER})
        _posted(eng, owner, "add_item", {"name": ITEM, "unit": "each", "price": "30.00",
                                         "kind": "stock", "valuation_method": "fifo",
                                         "warehouse": "Main Warehouse"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return card, out


def _order(eng, owner, qty="10", rate="30.00"):
    _, out = _posted(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ITEM, "quantity": qty, "rate": rate}]})
    return out["data"]["number"]


def _receive(eng, owner, order, received="10", rejected="0", reason=None):
    line = {"item": ITEM, "received": received, "rejected": rejected}
    if reason is not None:
        line["reason"] = reason
    _, out = _posted(eng, owner, "receive_purchase_order", {"order": order, "lines": [line]})
    return out["data"]["number"]


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _posting_lines(eng, voucher_type):
    """(account number, side, amount) of the newest posting of the voucher type, by account number."""
    with eng.connect() as conn:
        posting = conn.execute(select(m.posting).where(
            m.posting.c.voucher_type == voucher_type).order_by(m.posting.c.seq.desc())).mappings().first()
        assert posting is not None
        rows = conn.execute(select(m.ledger_entry, m.account.c.number).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(m.account.c.number)).mappings().all()
    out = []
    for row in rows:
        side = "debit" if row["debit"] != 0 else "credit"
        out.append((row["number"], side, format(row["debit"] or row["credit"], "f")))
    return out


def test_return_before_bill_posts_2300_and_steps_back(books):
    eng, owner = books
    order = _order(eng, owner)
    receipt = _receive(eng, owner, order)
    card = door.act(eng, "return_to_supplier", {
        "receipt": receipt,
        "lines": [{"item": ITEM, "quantity": "4", "reason": "wrong revision"}]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Return goods to a supplier"
    rows = _rows(card)
    assert rows["Receipt"]["value"] == receipt
    assert rows["Supplier"]["value"] == SUPPLIER
    assert rows[ITEM]["amounts"] == ["120.00"]
    assert "wrong revision" in rows[ITEM]["value"]
    assert rows["Total"]["amounts"] == ["120.00"]
    assert [b["amount"] for b in card["books"]] == ["120.00", "120.00"]
    assert card["filled_in"] == [{"field": "date", "value": TODAY, "why": "default",
                                  "text": "No date was read from your words; the card uses its default date."}]
    out = door.approve(eng, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    assert out["data"] == {"number": "RTN-2026-00001", "total": "120.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "120.00"),
                                                      ("2300", "debit", "120.00")]
    read = door.act(eng, "get_purchase_order", {"order": order}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["status"] == "partly_received"
    got = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert got["kind"] == "read", got
    assert got["data"]["lines"][0]["returned"] == "4"


def test_return_after_bill_at_same_rate_posts_no_gap(books):
    eng, owner = books
    order = _order(eng, owner)
    receipt = _receive(eng, owner, order)
    _posted(eng, owner, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00",
                   "order": order, "receipt": receipt}]})
    card, out = _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "2", "reason": "failed testing"}]})
    assert out["data"] == {"number": "RTN-2026-00001", "total": "60.00"}
    assert _posting_lines(eng, "purchase_return") == [("1300", "credit", "60.00"),
                                                      ("2300", "debit", "60.00")]
    rows = _rows(card)
    assert rows[ITEM]["amounts"] == ["60.00"]
    assert rows["Total"]["amounts"] == ["60.00"]
    assert rows["Supplier credit"]["value"] == "The supplier credit is a second card."


def test_return_above_received_refuses_with_both_figures(books):
    eng, owner = books
    order = _order(eng, owner)
    receipt = _receive(eng, owner, order)
    out = door.act(eng, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "11"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "return_above_received"
    assert "10" in out["text"] and "11" in out["text"]
    _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "6", "reason": "scratched"}]})
    out = door.act(eng, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "5", "reason": "scratched"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "return_above_received"
    assert "4" in out["text"] and "5" in out["text"]


def test_return_of_all_received_steps_back_to_base_status(books):
    eng, owner = books
    order = _order(eng, owner)
    receipt = _receive(eng, owner, order)
    _posted(eng, owner, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "10", "reason": "wrong revision"}]})
    read = door.act(eng, "get_purchase_order", {"order": order}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["status"] == "submitted"
    got = door.act(eng, "get_goods_receipt", {"receipt": receipt}, owner)
    assert got["data"]["lines"][0]["returned"] == "10"


def test_return_of_orderless_receipt_names_its_undo(books):
    eng, owner = books
    _, out = _posted(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "settlement": "still_owed",
        "lines": [{"item": ITEM, "quantity": "10", "rate": "30.00"}]})
    number = out["data"]["number"]
    refused = door.act(eng, "return_to_supplier", {
        "receipt": number, "lines": [{"item": ITEM, "quantity": "1"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "return_needs_order_receipt"
    assert refused["next_action"] == "reverse_goods_received"


def test_return_on_cancelled_receipt_refused(books):
    eng, owner = books
    order = _order(eng, owner)
    receipt = _receive(eng, owner, order)
    _posted(eng, owner, "cancel_purchase_receipt", {"receipt": receipt})
    out = door.act(eng, "return_to_supplier", {
        "receipt": receipt, "lines": [{"item": ITEM, "quantity": "1"}]}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "receipt_cancelled"
