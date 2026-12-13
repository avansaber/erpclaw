"""Each book line of the results card shows, in books money, exactly what the ledger posts for it.

Through the door on made-up books in USD (set 24 row 312): a GBP invoice of 1,000.00 at 1.25 paid by card
through a pay link, with a provider fee of 30.00 GBP. The receivable line of that payment is a GBP line; the
card shows it at the 1,250.00 USD it posts, with its own 1,000.00 GBP and its rate. A line in the books'
currency reads as before. After each approval, every line on the card is matched to a posted ledger line:
account, side, books amount and party, and for a line in another currency its own amount, currency and rate.

The refund paths (from the payment's credit, or by reversing the payment) carry books lines only: a refund
of a payment in another currency is refused by the sales refund service (`foreign_refund_unsupported`), and
the card leaves it out with those words. Their lines are matched to the ledger in books money.
"""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id, now

from erpclaw_payments import results as _results
from erpclaw_payments import tables as t

from results_support import (DAY, add_customer, add_item, make_invoice, plant_finding, plant_link, play,
                             post_results, set_up_provider, stage)  # noqa: F401

CUSTOMER = "Thames Tools Ltd"
LATER = "2026-11-16"

# One book line as the card prints it: the account, the side, the books amount, then for a line in another
# currency its own amount and rate, then the party.
BOOK_LINE = re.compile(
    r"^(?P<account>\d+) [^:]+: (?P<side>debit|credit) (?P<amount>[\d,]+\.\d{2}) USD"
    r"(?: \((?P<own>[\d,]+\.\d+) (?P<currency>[A-Z]{3}) at (?P<rate>\d+(?:\.\d+)?)\))?"
    r"(?: \((?P<party>[^()]+)\))?$")


def _gbp_invoice(engine, owner, monkeypatch, amount: str) -> str:
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": CUSTOMER, "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": amount}]}, DAY, monkeypatch)
    return posted["data"]["number"]


def _gbp_link(engine, number: str, amount: str) -> str:
    """A paid pay link in GBP for the invoice."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == CUSTOMER)).scalar_one()
        link_id = new_id()
        conn.execute(t.link.insert().values(
            id=link_id, company_id=ctx.company_id, provider="stripe", invoice_number=number,
            customer_id=party, currency="GBP", amount=amount, idempotency_key=new_id(),
            provider_link_id=f"plink_{link_id[:8]}", url=f"https://pay.example/{link_id[:8]}",
            state="paid", off_confirmed=None, created_at=now(), changed_at=now()))
        return link_id


def _card_lines(card: dict) -> Counter:
    """Each book line of the card: account, side, books amount, party, and own amount, currency and rate."""
    found: Counter = Counter()
    for entry in card["books"]:
        hit = BOOK_LINE.match(entry["text"])
        assert hit, entry
        amount = hit["amount"].replace(",", "")
        assert entry["amount"] == amount, entry  # the figure the card records is the books amount it prints
        own = hit["own"].replace(",", "") if hit["own"] else None
        found[(hit["account"], hit["side"], amount, hit["party"], own, hit["currency"], hit["rate"])] += 1
    return found


def _posted_lines(engine, posted: dict) -> Counter:
    """Each ledger line the approval posted, in the card's terms; own amount, currency and rate only for a
    line in another currency than the books'."""
    seqs = [posting["seq"] for posting in posted["ledger"]]
    le, post, acc, party = m.ledger_entry, m.posting, m.account, m.party
    with engine.connect() as conn:
        rows = conn.execute(select(
            acc.c.number, party.c.name, le.c.currency, le.c.rate, le.c.debit, le.c.credit,
            le.c.functional_debit, le.c.functional_credit).join(post, post.c.id == le.c.posting_id).join(
            acc, acc.c.id == le.c.account_id).outerjoin(party, party.c.id == le.c.party_id).where(
            post.c.seq.in_(seqs))).mappings().all()
    found: Counter = Counter()
    for row in rows:
        debit = row["functional_debit"] > 0
        books = format(row["functional_debit"] if debit else row["functional_credit"], "f")
        own = currency = rate = None
        if row["currency"] != "USD":
            own = format(row["debit"] if debit else row["credit"], "f")
            currency, rate = row["currency"], format(Decimal(row["rate"]).normalize(), "f")
        found[(row["number"], "debit" if debit else "credit", books, row["name"], own, currency, rate)] += 1
    return found


def _approve_matching(engine, owner, card: dict) -> dict:
    """Approve the card; every line it showed is a line the ledger posted, and nothing else posted."""
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _card_lines(card) == _posted_lines(engine, posted), (card["books"], posted["ledger"])
    return posted


def test_a_foreign_payment_card_shows_each_line_at_what_posts(stage, monkeypatch):
    """The 312 shape, then a part payment at another day's rate whose books amount rounds; a refund of the
    GBP payment is left out with the refund service's words."""
    engine, owner = stage
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY, monkeypatch)
    add_customer(engine, owner, CUSTOMER, monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    first = _gbp_invoice(engine, owner, monkeypatch, "1000.00")
    second = _gbp_invoice(engine, owner, monkeypatch, "1000.00")
    set_up_provider(engine, "stripe")
    plant_finding(engine, "stripe", "paid", "cs_312", "1000.00", charge="ch_312",
                  link_id=_gbp_link(engine, first, "1000.00"), invoice=first, fee="30.00", currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    assert [entry["text"] for entry in card["books"]] == [
        "1195 Stripe Clearing: debit 1,250.00 USD",
        f"1200 Accounts Receivable: credit 1,250.00 USD (1,000.00 GBP at 1.25) ({CUSTOMER})",
        "6310 Provider Fees: debit 37.50 USD (30.00 GBP at 1.25)",
        "1195 Stripe Clearing: credit 37.50 USD"]
    _approve_matching(engine, owner, card)

    # A part payment on a day at 1.2345: 333.33 GBP posts as 411.50 USD (411.495885 rounded half up), and the
    # invoice's own rate leaves a loss of 5.16 USD on the receivable in books money.
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.2345", "date": LATER}, LATER,
         monkeypatch)
    plant_finding(engine, "stripe", "paid", "cs_312b", "333.33", charge="ch_312b",
                  link_id=_gbp_link(engine, second, "1000.00"), invoice=second, occurred=LATER, currency="GBP")
    plant_finding(engine, "stripe", "refund", "re_312", "1000.00", charge="ch_312", invoice=first,
                  occurred=LATER, currency="GBP")
    monkeypatch.setenv("ERPCLAW_TODAY", LATER)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    assert [entry["text"] for entry in card["books"]] == [
        "1195 Stripe Clearing: debit 411.50 USD",
        f"1200 Accounts Receivable: credit 411.50 USD (333.33 GBP at 1.2345) ({CUSTOMER})",
        f"1200 Accounts Receivable: credit 5.16 USD ({CUSTOMER})",
        "6810 Realized Exchange Gain/Loss: debit 5.16 USD"]
    assert [row["value"] for row in card["rows"] if row["label"] == "Refund"] == [
        "A refund of credit in a foreign currency is not in ERPClaw yet."]
    _approve_matching(engine, owner, card)


def test_refund_cards_show_each_line_at_what_posts(stage, monkeypatch):
    """The payment, the refund from the payment's credit and the refund that reverses the payment and pays
    the rest again: each card's lines are the posted lines, in books money as before."""
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    over = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    part = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    set_up_provider(engine, "stripe")
    plant_finding(engine, "stripe", "paid", "cs_over", "150.00", charge="ch_over",
                  link_id=plant_link(engine, "stripe", over, "Hooli", "135.00"), invoice=over, fee="4.22")
    plant_finding(engine, "stripe", "paid", "cs_part", "135.00", charge="ch_part",
                  link_id=plant_link(engine, "stripe", part, "Hooli", "135.00"), invoice=part)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    _approve_matching(engine, owner, card)

    plant_finding(engine, "stripe", "refund", "re_over", "10.00", charge="ch_over", invoice=over)
    plant_finding(engine, "stripe", "refund", "re_part", "35.00", charge="ch_part", invoice=part)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    assert [entry["text"] for entry in card["books"]] == [
        "1200 Accounts Receivable: debit 10.00 USD (Hooli)",
        "1195 Stripe Clearing: credit 10.00 USD",
        "1195 Stripe Clearing: credit 135.00 USD",
        "1200 Accounts Receivable: debit 135.00 USD (Hooli)",
        "1195 Stripe Clearing: debit 100.00 USD",
        "1200 Accounts Receivable: credit 100.00 USD (Hooli)"]
    posted = _approve_matching(engine, owner, card)
    assert posted["data"] == {"posted": 2, "pending": []}, posted["data"]
