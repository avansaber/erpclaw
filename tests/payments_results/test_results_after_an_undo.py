"""The provider results after an undo, and a foreign chargeback after the rate of its payment's day was corrected.

Through the door on made-up books in USD:

- Two payouts post as transfers to 1100 Bank. The person undoes the first one (it went to the wrong account): its
  row reads undone, the second stays posted, and the next results card posts neither again. The person moves the
  money by hand to 1110 Savings, and then undoes the second payout too: its row reads undone as well.
- The card payment those payouts paid out is then undone as well: its paid row reads undone too.
- A card payment of 1,000.00 GBP posts at the day's rate 1.25 (1,250.00 USD). The rate of that day is then corrected
  to 1.27. The chargeback of that payment posts at the payment's own rate, 1.25: 1,250.00 USD, and its dispute fee of
  15.00 GBP at 18.75 USD; clearing goes back to exactly what the payment put in it.
- Undo, then act again: the person undoes that card payment instead (it went to the wrong account) and records it
  again by hand on 20 Nov at that day's rate 1.30. The chargeback then takes the rate of the payment standing, 1.30:
  1,300.00 USD and a fee of 19.50 USD, never the undone payment's day looked up again.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now

from erpclaw_payments import results as _results
from erpclaw_payments import tables as t

from results_support import (ARRIVED, DAY, add_customer, add_item, finding_row, ledger_lines, make_invoice,
                             plant_finding, plant_link, play, post_results, set_up_provider, stage)  # noqa: F401

CLEARING = "1195"


def _balance(engine, number: str) -> Decimal:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], ctx.today)


def test_an_undone_payout_or_payment_reads_undone_and_never_posts_again(stage, monkeypatch):
    """Point 2 of the money paths: undo a payout, then post the results, move the money by hand, undo the next one."""
    engine, owner = stage
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_item(engine, owner, "Widget", "90.00", monkeypatch)
    number = make_invoice(engine, owner, "Wayne Enterprises", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    link_id = plant_link(engine, "stripe", number, "Wayne Enterprises", "135.00")
    paid_id = plant_finding(engine, "stripe", "paid", "cs_201", "135.00", charge="ch_201", link_id=link_id,
                            invoice=number)
    first = plant_finding(engine, "stripe", "payout", "po_201", "100.00", arrival=ARRIVED)
    second = plant_finding(engine, "stripe", "payout", "po_202", "35.00", arrival=ARRIVED)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    post_results(engine, owner)
    assert _balance(engine, CLEARING) == Decimal("0.00")
    sent = finding_row(engine, first)["posted_ref"]
    assert finding_row(engine, first)["state"] == "posted" and sent.startswith("TR-")

    play(engine, owner, "reverse_transfer", {"transfer": sent}, DAY, monkeypatch)
    row = finding_row(engine, first)
    assert row["state"] == "undone", row
    assert row["posted_ref"] == sent
    assert finding_row(engine, second)["state"] == "posted"
    assert _balance(engine, CLEARING) == Decimal("100.00")

    # Undo, then act again: the results card does not post the undone payout a second time.
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    again = door.act(engine, _results.NAME, {}, owner)
    assert again["kind"] == "refusal" and again["code"] == "nothing_to_post", again
    listed = door.act(engine, "list_provider_results", {}, owner)
    assert listed["data"]["count"] == 0, listed
    # The way on: the money moved by hand to the account it went to, out of clearing.
    play(engine, owner, "record_journal", {"date": DAY, "memo": "Payout po_201 to savings", "lines": [
        {"account": "1110", "debit": "100.00"}, {"account": CLEARING, "credit": "100.00"}]}, DAY, monkeypatch)
    assert _balance(engine, CLEARING) == Decimal("0.00")
    # Undo the next one: it reads undone as well, and its money is back in clearing.
    play(engine, owner, "reverse_transfer", {"transfer": finding_row(engine, second)["posted_ref"]}, DAY,
         monkeypatch)
    assert finding_row(engine, second)["state"] == "undone"
    assert _balance(engine, CLEARING) == Decimal("35.00")

    # Undo the card payment too: its paid row reads undone, so no later card takes it as a posted payment.
    play(engine, owner, "reverse_payment", {"payment": finding_row(engine, paid_id)["posted_ref"],
                                            "reason": "Entered by mistake"}, DAY, monkeypatch)
    assert finding_row(engine, paid_id)["state"] == "undone"
    assert [finding_row(engine, row)["state"] for row in (first, second)] == ["undone", "undone"]


def _gbp_link(engine, number: str, customer: str) -> str:
    """A paid pay link in GBP for the invoice."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == customer)).scalar_one()
        link_id = new_id()
        conn.execute(t.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider="stripe", invoice_number=number,
            customer_id=party, currency="GBP", amount="1000.00", idempotency_key=new_id(),
            provider_link_id=f"plink_{link_id[:8]}", url=f"https://pay.example/{link_id[:8]}",
            state="paid", off_confirmed=None, created_at=now(), changed_at=now()))
        return link_id


@pytest.mark.parametrize("paid_again_by_hand", [False, True], ids=["payment-stands", "undone-then-paid-by-hand"])
def test_a_foreign_chargeback_takes_its_payments_stored_rate_after_the_days_rate_is_corrected(
        stage, monkeypatch, paid_again_by_hand):
    """Point 3 of the money paths: the chargeback reverses the payment at the payment's own rate; with the card
    payment undone and paid again by hand, at the rate of the payment standing."""
    engine, owner = stage
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY, monkeypatch)
    add_customer(engine, owner, "Thames Optics", monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Thames Optics", "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": "1000.00"}]}, DAY, monkeypatch)
    number = posted["data"]["number"]
    set_up_provider(engine, "stripe")
    paid_id = plant_finding(engine, "stripe", "paid", "cs_gbp", "1000.00", charge="ch_gbp",
                            link_id=_gbp_link(engine, number, "Thames Optics"), invoice=number, currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    _, paid = post_results(engine, owner)
    assert (CLEARING, "debit", "1250.00", None) in ledger_lines(paid)

    # The rate of the payment's day is corrected afterwards; the payment keeps the rate it posted at.
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.27", "date": DAY}, "2026-11-20",
         monkeypatch)
    usd, fee_usd, clearing = "1250.00", "18.75", Decimal("-18.75")
    if paid_again_by_hand:
        play(engine, owner, "reverse_payment", {"payment": finding_row(engine, paid_id)["posted_ref"],
                                                "reason": "Posted to the wrong account"}, "2026-11-20", monkeypatch)
        assert finding_row(engine, paid_id)["state"] == "undone"
        play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.30", "date": "2026-11-20"},
             "2026-11-20", monkeypatch)
        play(engine, owner, "record_payment", {"invoice": number, "amount": "1000.00", "currency": "GBP",
                                               "method": "check", "account": "1100"}, "2026-11-20", monkeypatch)
        # The card payment and its undo net to zero in clearing; the chargeback and its fee take 1.30 out of it.
        usd, fee_usd, clearing = "1300.00", "19.50", Decimal("-1319.50")
    plant_finding(engine, "stripe", "dispute_lost", "dp_gbp", "1000.00", charge="ch_gbp", fee="15.00",
                  invoice=number, occurred="2026-11-20", currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    chargeback = [row["value"] for row in card["rows"] if row["label"] == "Chargeback"]
    shown = f"{Decimal(usd):,.2f}"
    assert chargeback == [f"{number}: 1,000.00 GBP = {shown} USD; the invoice stays paid"], chargeback
    lost = door.approve(engine, card["card_id"], card["digest"], owner)
    assert lost["kind"] == "posted", lost
    assert ledger_lines(lost) == [("6320", "debit", usd, None), (CLEARING, "credit", usd, None),
                                  ("6310", "debit", fee_usd, None), (CLEARING, "credit", fee_usd, None)]
    # Clearing holds what the standing payment put in, less exactly what the chargeback and its fee took out.
    assert _balance(engine, CLEARING) == clearing
