"""A provider's refund stands on its invoice: the payment, its bank line and its closed statement stay as they are.

Through the door on made-up books (Carding Ltd, today 15 Nov 2026). A card sale of 21.60 is recorded by hand into
1100 Bank and reconciled on a statement; the provider gives 10.80 back. A payment of 110.00 on an invoice of 90.00
leaves 20.00 ahead; the provider gives 50.00 back: 20.00 comes off the money ahead, 30.00 off the invoice, which owes
30.00 again. On the results card a refund of 50.00 of a paid card charge leaves its invoice owing 50.00 again.
"""
from __future__ import annotations

from erpclaw_bank import tables as bt
from erpclaw_core import door
from erpclaw_sales import tables as st
from sqlalchemy import select

from erpclaw_payments import hand_refunds as _tool

from results_support import (DAY, add_customer, add_item, invoice_row, ledger_lines, make_invoice,  # noqa: F401
                             plant_finding, plant_link, play, post_results, set_up_provider, stage)


def _books(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _record(engine, owner, fields: dict):
    card = door.act(engine, _tool.NAME, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _bank(engine) -> tuple:
    with engine.connect() as conn:
        statement = conn.execute(select(bt.statement.c.status)).scalar_one()
        lines = conn.execute(select(bt.statement_line.c.status)).scalars().all()
        links = conn.execute(select(bt.link.c.id)).scalars().all()
    return statement, lines, links


def test_a_part_refund_of_a_card_sale_leaves_its_closed_statement_closed(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "21.60", monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", "21.60")
    _, paid = play(engine, owner, "record_payment",
                   {"invoice": number, "amount": "21.60", "method": "card", "account": "1100"}, DAY, monkeypatch)
    payment = paid["data"]["number"]
    play(engine, owner, "import_statement", {"account": "1100", "file_name": "november.csv", "content": (
        "date,amount,description,reference\n2026-11-15,21.60,Hooli card sale,CARD-1\n")}, DAY, monkeypatch)
    play(engine, owner, "reconcile_account", {"account": "1100", "statement": "november.csv",
                                              "statement_date": DAY, "closing_balance": "21.60"}, DAY, monkeypatch)
    before = _bank(engine)
    assert before[:2] == ("reconciled", ["matched"]), before
    plant_finding(engine, "stripe", "refund", "re_601", "10.80", charge="ch_601", invoice=number)
    card, posted = _record(engine, owner, {"invoice": number})
    assert _values(card, "Effect") == [f"{number} owes 10.80 again."], card["rows"]
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "10.80", None), ("1200", "debit", "10.80", "Hooli")]
    assert _bank(engine) == before
    with engine.connect() as conn:
        assert conn.execute(select(st.payment.c.status).where(st.payment.c.number == payment)).scalar_one() == \
            "submitted"
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("partly_paid", "10.80")


def test_money_ahead_goes_first_and_the_card_and_answer_name_the_invoice(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", "90.00")
    _, paid = play(engine, owner, "record_payment",
                   {"invoice": number, "amount": "110.00", "method": "card", "account": "1100"}, DAY, monkeypatch)
    payment = paid["data"]["number"]
    plant_finding(engine, "stripe", "refund", "re_1", "50.00", charge="ch_1", invoice=number)
    card, posted = _record(engine, owner, {"invoice": number})
    assert _values(card, "Effect") == [
        f"20.00 comes off {payment}'s credit, 30.00 off {number}. {number} owes 30.00 again."], card["rows"]
    assert posted["text"] == f"Recorded refund re_1 of 50.00 USD on {number}. {number} owes 30.00, partly paid."
    assert (posted["data"]["owes_after"], posted["data"]["invoice_status"]) == ("30.00", "partly_paid")
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("partly_paid", "30.00")
    with engine.connect() as conn:
        pay = conn.execute(select(st.payment).where(st.payment.c.number == payment)).mappings().one()
        rows = conn.execute(select(st.refund_allocation.c.invoice_id, st.refund_allocation.c.amount).order_by(
            st.refund_allocation.c.amount)).all()
    assert (pay["status"], str(pay["unallocated"])) == ("submitted", "0.00")
    assert [(i is not None, str(a)) for i, a in rows] == [(False, "20.00"), (True, "30.00")]


def test_the_results_card_names_what_the_invoice_owes_again(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "100.00", monkeypatch)
    link_id = plant_link(engine, "stripe", number, "Hooli", "100.00")
    plant_finding(engine, "stripe", "paid", "cs_1", "100.00", charge="ch_1", link_id=link_id, invoice=number,
                  fee="3.20")
    post_results(engine, owner)
    plant_finding(engine, "stripe", "refund", "re_1", "50.00", charge="ch_1", invoice=number)
    card, posted = post_results(engine, owner)
    assert _values(card, "Refund") == [f"{number}: 50.00 USD, {number} owes 50.00 again, partly paid"], card["rows"]
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("partly_paid", "50.00")


def test_a_provider_refund_dated_before_its_payment_names_the_payment_to_record_again(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch, day="2026-11-10")
    plant_link(engine, "stripe", number, "Hooli", "90.00")
    _, paid = play(engine, owner, "record_payment",
                   {"invoice": number, "amount": "90.00", "method": "card", "account": "1100"}, DAY, monkeypatch)
    payment = paid["data"]["number"]
    plant_finding(engine, "stripe", "refund", "re_2", "40.00", charge="ch_2", invoice=number,
                  occurred="2026-11-13")
    refused = door.act(engine, _tool.NAME, {"invoice": number}, owner)
    assert (refused["code"], refused["text"]) == ("refund_before_payment", (
        f"{payment} is dated 15 Nov, the provider gave the money back on " + "13 Nov" + f". Undo {payment} and "
        "record it with its true day.")), refused
    assert str(invoice_row(engine, number)["outstanding"]) == "0.00"
