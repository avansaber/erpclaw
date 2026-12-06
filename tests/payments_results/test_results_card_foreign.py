"""A card payment in a foreign currency: its fee posts at the payment's rate, and the card shows its currency.

Through the door on made-up books in USD: an invoice in GBP for 1,000.00, paid by card through a pay link,
with a provider fee of 30.00 GBP, on a day whose stored rate is 1.2500 USD for 1 GBP. The fee posts as
37.50 USD with 30.00 GBP as its foreign amount, the card shows each figure in GBP, and the card's
approval amount is the payment in USD.
"""
from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m

from erpclaw_payments import results as _results

from results_support import (DAY, add_customer, add_item, ledger_lines, plant_finding, play,
                             set_up_provider, stage)  # noqa: F401

CUSTOMER = "Thames Optics"
FEE_ACCOUNT = "6310"
CLEARING = "1195"


def _gbp_books(engine, owner, monkeypatch) -> str:
    """The GBP rate of the day, the customer and a GBP invoice of 1,000.00; its number."""
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY, monkeypatch)
    add_customer(engine, owner, CUSTOMER, monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": CUSTOMER, "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": "1000.00"}]}, DAY, monkeypatch)
    return posted["data"]["number"]


def _gbp_link(engine, number: str) -> str:
    """A paid pay link in GBP for the invoice."""
    from erpclaw_core.common import company_ctx, new_id, now
    from erpclaw_payments import tables as t

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == CUSTOMER)).scalar_one()
        link_id = new_id()
        conn.execute(t.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider="stripe", invoice_number=number,
            customer_id=party, currency="GBP", amount="1000.00", idempotency_key=new_id(),
            provider_link_id=f"plink_{link_id[:8]}", url=f"https://pay.example/{link_id[:8]}",
            state="paid", off_confirmed=None, created_at=now(), changed_at=now()))
        return link_id


def _fee_entries(engine) -> list[dict]:
    """The ledger lines of the provider fee posting, in line order."""
    with engine.connect() as conn:
        rows = conn.execute(select(
            m.account.c.number, m.ledger_entry.c.currency, m.ledger_entry.c.debit, m.ledger_entry.c.credit,
            m.ledger_entry.c.rate, m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.posting.c.voucher_type == _results.FEE_VOUCHER).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return [dict(row) for row in rows]


def _row_values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _gbp_card(engine, owner, monkeypatch) -> dict:
    """The results card of a GBP card payment of 1,000.00 with a fee of 30.00 GBP."""
    number = _gbp_books(engine, owner, monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = _gbp_link(engine, number)
    plant_finding(engine, "stripe", "paid", "cs_gbp", "1000.00", charge="ch_gbp", link_id=link_id,
                  invoice=number, fee="30.00", currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    return card


def test_foreign_fee_posts_at_the_payment_rate(stage, monkeypatch):
    engine, owner = stage
    card = _gbp_card(engine, owner, monkeypatch)
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    lines = ledger_lines(posted)
    assert (FEE_ACCOUNT, "debit", "37.50", None) in lines, lines
    assert (CLEARING, "credit", "37.50", None) in lines, lines
    fee_line = next(line for line in _fee_entries(engine) if line["number"] == FEE_ACCOUNT)
    assert fee_line["currency"] == "GBP", fee_line
    assert Decimal(fee_line["debit"]) == Decimal("30.00"), fee_line
    assert Decimal(fee_line["functional_debit"]) == Decimal("37.50"), fee_line
    assert Decimal(fee_line["rate"]) == Decimal("1.25"), fee_line


def test_foreign_card_shows_each_figure_in_its_currency(stage, monkeypatch):
    engine, owner = stage
    card = _gbp_card(engine, owner, monkeypatch)
    assert any("1,000.00 GBP" in value for value in _row_values(card, "Payment")), card["rows"]
    assert any("30.00 GBP" in value for value in _row_values(card, "Fee")), card["rows"]


def test_foreign_card_approval_amount_is_in_books_money(stage, monkeypatch):
    engine, owner = stage
    card = _gbp_card(engine, owner, monkeypatch)
    with engine.connect() as conn:
        stored = conn.execute(select(m.approval.c.card_json).where(
            m.approval.c.id == card["card_id"])).scalar_one()
    needs = json.loads(stored).get("needs")
    assert needs == {"amount": "1250.00"}, needs


def test_foreign_chargeback_posts_at_its_payment_rate(stage, monkeypatch):
    engine, owner = stage
    card = _gbp_card(engine, owner, monkeypatch)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.40", "date": "2026-11-20"},
         "2026-11-20", monkeypatch)
    plant_finding(engine, "stripe", "dispute_lost", "dp_gbp", "1000.00", charge="ch_gbp", fee="15.00",
                  occurred="2026-11-20", currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    lost = door.act(engine, _results.NAME, {}, owner)
    assert lost["kind"] == "card", lost
    assert any("1,000.00 GBP" in value for value in _row_values(lost, "Chargeback")), lost["rows"]
    assert any("15.00 GBP" in value for value in _row_values(lost, "Dispute fee")), lost["rows"]
    posted = door.approve(engine, lost["card_id"], lost["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert ledger_lines(posted) == [("6320", "debit", "1250.00", None), (CLEARING, "credit", "1250.00", None),
                                    (FEE_ACCOUNT, "debit", "18.75", None), (CLEARING, "credit", "18.75", None)]
