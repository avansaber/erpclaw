"""The reads of a made invoice: mail, document, export, the credit refusal, the cancel with its maker, state."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service
from erpclaw_sales import tables as t
from erpclaw_sales_documents.documents import get_invoice_model

import maker_plugin
from make_books import Books, books, play  # books: the fixture


@pytest.fixture
def made(books: Books, monkeypatch):
    books.customer("Acme Corporation", "billing@acme.example")
    books.item("Fitting Service", "90.00")
    books.opening_account()
    books.plant(monkeypatch)
    _, out = books.make([{
        "customer_id": books.ids["Acme Corporation"], "due_date": "2026-01-17",
        "lines": [{"amount": "1200.00"}],
        "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}}])
    assert out.status == "committed", out.text
    return books


def _body_lines(card) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == "Email body"]


def test_mail_document_and_export_show_the_line_text(made: Books):
    text = "Opening balance, QB-101 of 18 Dec 2025"
    play(made.engine, made.owner, "switch_on_plugin", {"plugin": "email"}, None, made.monkeypatch)
    play(made.engine, made.owner, "update_email_sender",
         {"from_address": "books@harbor.example", "display_name": "Harbor Books",
          "smtp_host": "smtp.example", "port": 587, "security": "starttls",
          "username": "books", "reply_to": "reply@harbor.example"}, None, made.monkeypatch)
    card = door.act(made.engine, "email_invoice", {"invoice": "INV-2026-00001"}, made.owner)
    assert card["kind"] == "card", card
    assert any(text in line for line in _body_lines(card)), card["rows"]
    with made.engine.connect() as conn:
        model = get_invoice_model(company_ctx(conn, company_id=made.company), "INV-2026-00001")
    assert [ln["item"] for ln in model["lines"]] == [text]
    assert model["subtotal"] == model["total"] == Decimal("1200.00")
    shown = door.act(made.engine, "get_invoice_document", {"invoice": "INV-2026-00001"}, made.owner)
    assert shown["kind"] == "read", shown
    assert text in shown["text"], shown["text"]
    read = door.act(made.engine, "export_books", {"areas": ["invoices"]}, made.owner)
    assert read["kind"] == "read", read
    with ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        rows = zf.read("invoice_lines.csv").decode("utf-8")
    assert "INV-2026-00001" in rows and text in rows, rows


def test_credit_note_is_refused(made: Books):
    card = door.act(made.engine, "create_credit_note",
                    {"invoice": "INV-2026-00001", "everything": True}, made.owner)
    assert card["kind"] == "refusal", card
    assert card["code"] == "credit_line_not_income", card
    assert card["text"] == ("Line 1 of INV-2026-00001 is not income (it is 1910 Temporary Opening), so a credit "
                            "note can't take it back. Give a discount or write the invoice off instead."), card["text"]


def test_cancel_asks_the_maker_and_reverses(made: Books):
    maker_plugin.ANSWER.update(allow=True, text="The batch stays balanced.")
    card = door.act(made.engine, "cancel_invoice", {"invoice": "INV-2026-00001"}, made.owner)
    assert card["kind"] == "card", card
    assert "INV-2026-00001 was made by Invoice Maker." in card["warnings"], card
    assert "The batch stays balanced." in card["warnings"], card
    posted = door.approve(made.engine, card["card_id"], card["digest"], made.owner)
    assert posted["kind"] == "posted", posted
    inv = made.invoice("INV-2026-00001")
    assert inv["status"] == "cancelled"
    assert made.posting("sales_invoice:reversal", inv["id"]) == [
        ("1200", "Acme Corporation", Decimal("0.00"), Decimal("1200.00")),
        ("1910", None, Decimal("1200.00"), Decimal("0.00"))]


def test_an_undone_old_invoice_frees_its_old_number_for_the_right_one(made: Books):
    """A cancelled old invoice no longer holds its old number, as a cancelled old bill does not: the right one
    goes in under the same old number, and while the first one stands the number is still refused."""
    maker_plugin.ANSWER.update(allow=True, text="The batch stays balanced.")
    right = {"customer_id": made.ids["Acme Corporation"], "due_date": "2026-01-17",
             "lines": [{"amount": "1100.00"}],
             "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}}
    with pytest.raises(Refusal) as exc:
        made.make([right])
    assert exc.value.code == "opening_number_taken"
    assert exc.value.message == "QB-101 is already an opening invoice (INV-2026-00001)."
    card = door.act(made.engine, "cancel_invoice", {"invoice": "INV-2026-00001"}, made.owner)
    posted = door.approve(made.engine, card["card_id"], card["digest"], made.owner)
    assert posted["kind"] == "posted", posted
    assert made.invoice("INV-2026-00001")["status"] == "cancelled"
    _, out = made.make([right])
    assert out.status == "committed", out.text
    assert made.invoice("INV-2026-00002")["old_number"] == "QB-101"
    again = {**right, "opening": {"original_date": "2025-12-18", "old_number": "QB-101"}}
    with pytest.raises(Refusal) as exc:
        made.make([again])
    assert exc.value.message == "QB-101 is already an opening invoice (INV-2026-00002)."


def test_maker_no_refuses_the_cancel(made: Books):
    maker_plugin.ANSWER.update(allow=False, text="Keep QB-101; the batch needs it.")
    card = door.act(made.engine, "cancel_invoice", {"invoice": "INV-2026-00001"}, made.owner)
    assert card["kind"] == "refusal", card
    assert card["code"] == "maker_refused", card
    assert card["text"] == "Keep QB-101; the batch needs it.", card["text"]
    assert made.invoice("INV-2026-00001")["status"] == "submitted"


def test_cancel_without_a_check_only_names_the_maker(books: Books, monkeypatch):
    books.customer("Acme Corporation", "billing@acme.example")
    books.opening_account()
    books.plant(monkeypatch, with_check=False)
    books.make([{"customer_id": books.ids["Acme Corporation"], "lines": [{"amount": "10.00"}],
                 "opening": {"original_date": "2025-12-18", "old_number": "QB-1"}}])
    card = door.act(books.engine, "cancel_invoice", {"invoice": "INV-2026-00001"}, books.owner)
    assert card["kind"] == "card", card
    assert "INV-2026-00001 was made by Invoice Maker." in card["warnings"], card
    posted = door.approve(books.engine, card["card_id"], card["digest"], books.owner)
    assert posted["kind"] == "posted", posted


def test_state_before_and_after_a_payment(made: Books):
    with made.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=made.company)
        before = call_service(ctx, "invoice_maker", "sales.invoice_state",
                              {"invoice_id": made.invoice("INV-2026-00001")["id"]})
    assert before["outstanding"] == "1200.00" and before["status"] == "submitted"
    assert before["opening"] is True and before["made_by"] == "invoice_maker"
    play(made.engine, made.owner, "record_payment",
         {"customer": "Acme Corporation", "amount": "200.00", "invoice": "INV-2026-00001"}, None,
         made.monkeypatch)
    with made.engine.connect() as conn:
        ctx = company_ctx(conn, company_id=made.company)
        after = call_service(ctx, "invoice_maker", "sales.invoice_state",
                             {"invoice_id": made.invoice("INV-2026-00001")["id"]})
    assert after["outstanding"] == "1000.00" and after["status"] == "partly_paid"
    assert after["total"] == "1200.00" and after["opening"] is True


def test_create_invoice_and_its_cards_are_unchanged_for_item_lines(made: Books):
    card, posted = play(made.engine, made.owner, "create_invoice",
                        {"customer": "Acme Corporation",
                         "items": [{"item": "Fitting Service", "quantity": "3"}]}, None, made.monkeypatch)
    assert posted["kind"] == "posted", posted
    inv = made.invoice("INV-2026-00002")
    assert inv["total"] == Decimal("270.00") and inv["due_date"] == date(2026, 11, 25)
    assert inv["opening"] is False and inv["made_by"] is None
    with made.engine.connect() as conn:
        actions = conn.execute(select(m.audit_log.c.action).where(
            m.audit_log.c.company_id == made.company,
            m.audit_log.c.document_id == inv["id"])).scalars().all()
    assert "submit_invoice" in actions and "make_invoice" not in actions
    with pytest.raises(Refusal):
        made.make([{"customer_id": made.ids["Acme Corporation"],
                    "lines": [{"item_id": "no-such-item", "quantity": "1"}]}])
