"""Two part refunds of one card payment both post, each on the invoice the payment paid.

Through the door on the demo books (USD), with Stripe's answers scripted at the transport. A card payment of 56.00
posts against its invoice; Stripe then refunds 10.00 and 6.00 of it. A refund stands on the invoice: the invoice
owes the money again and the payment stays as it is, so the paid row keeps its payment and the second refund posts
against the same payment. Two refunds of one payment never post on one card, since the second one's figures depend
on the first: the second waits, with words, and posts on the next card.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_payments import tables as t
from erpclaw_sales import tables as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payments_links"))

from pay_links_support import made_answer, owner, play, stripe, switch_on_payments  # noqa: E402,F401

TODAY = "2026-11-15"
PAID_AT = int(datetime(2026, 11, 15, 9, 0, tzinfo=timezone.utc).timestamp())
CLEARING, RECEIVABLE = "1195", "1200"
POST = "post_provider_results"


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up, and Stripe scripted at the transport."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    return engine


def _listed(*items) -> tuple[int, dict]:
    return 200, {"object": "list", "data": list(items), "has_more": False}


def _balance(minor: int) -> tuple[int, dict]:
    return 200, {"object": "balance", "available": [{"amount": minor, "currency": "usd"}], "pending": []}


def _session(number: str) -> dict:
    """Stripe's paid checkout session of 56.00 USD for the invoice, with a fee of 1.92 USD."""
    return {
        "id": "cs_part", "object": "checkout.session", "amount_total": 5600, "created": PAID_AT,
        "currency": "usd", "metadata": {"erpclaw_invoice": number}, "payment_status": "paid", "status": "complete",
        "payment_intent": {"id": "pi_part", "object": "payment_intent", "latest_charge": {
            "id": "ch_part", "object": "charge",
            "balance_transaction": {"id": "txn_part", "object": "balance_transaction", "fee": 192,
                                    "currency": "usd"}}},
    }


def _refund(rid: str, minor: int, minutes: int) -> dict:
    return {"id": rid, "object": "refund", "amount": minor, "charge": "ch_part", "created": PAID_AT + 60 * minutes,
            "currency": "usd", "metadata": {}, "status": "succeeded"}


def _post(engine) -> tuple[dict, dict]:
    card = door.act(engine, POST, {}, owner(engine))
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    return card, done


def _refunds(card: dict) -> list[str]:
    """The card's refund rows, in order."""
    return [row["value"] for row in card["rows"] if row["label"] == "Refund"]


def _lines(done: dict) -> list[tuple[str, str, str, str, str | None]]:
    """Each new ledger line: voucher type, account, side, books amount, party."""
    return [(posting["voucher_type"], line["account"], line["side"], line["amount"], line.get("party"))
            for posting in done["ledger"] for line in posting["lines"]]


def _findings(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return {r["object_id"]: dict(r) for r in conn.execute(select(t.finding)).mappings()}


def _invoice(engine, number: str) -> tuple[str, str]:
    with engine.connect() as conn:
        row = conn.execute(select(st.invoice.c.status, st.invoice.c.outstanding).where(
            st.invoice.c.number == number)).one()
    return row.status, str(row.outstanding)


def _payment_status(engine, number: str) -> str:
    with engine.connect() as conn:
        return conn.execute(select(st.payment.c.status).where(st.payment.c.number == number)).scalar_one()


def test_two_part_refunds_of_one_card_payment_both_post(books, stripe):
    """A card payment of 56.00 posts; one check stages two part refunds of it, 10.00 and 6.00. The next card posts
    the first: it stands on the invoice, which owes 10.00 again, and the payment stays as it is. The second refund
    waits on that card with words, and posts on the card after it, against the same payment; each refund row
    names its own refund. The invoice owes 16.00
    at the end, and every refund row is posted."""
    engine = books
    _, made = play(engine, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                             "quantity": "2"}]})
    number = made["data"]["number"]
    stripe.answer(made_answer(f"plink_{number}", f"https://buy.stripe.com/{number}"))
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})

    stripe.answer(_listed(_session(number)), _listed(), _listed(), _listed(), _balance(5408))
    door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    _post(engine)
    first_pay = _findings(engine)["cs_part"]["posted_ref"]
    assert first_pay.startswith("PAY-"), first_pay
    assert _invoice(engine, number) == ("paid", "0.00")

    stripe.answer(_listed(_session(number)), _listed(_refund("re_part_a", 1000, 30), _refund("re_part_b", 600, 40)),
                  _listed(), _listed(), _balance(3808))
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["data"]["findings"] == [
        {"kind": "refund", "invoice": number, "amount": "10.00", "currency": "USD"},
        {"kind": "refund", "invoice": number, "amount": "6.00", "currency": "USD"}], out

    card, done = _post(engine)
    assert _refunds(card) == [
        f"{number}: 10.00 USD, {number} owes 10.00 again, partly paid",
        f"{number}: waits for refund re_part_a of the same payment, and posts on the next card."], card["rows"]
    assert done["text"] == "Posted 1 provider result totalling 10.00 USD.", done["text"]
    rows = _findings(engine)
    assert rows["cs_part"]["posted_ref"] == first_pay, rows["cs_part"]
    first_refund = rows["re_part_a"]["posted_ref"]
    assert (rows["re_part_a"]["state"], first_refund[:4]) == ("posted", "REF-"), rows["re_part_a"]
    assert rows["re_part_b"]["state"] == "staged"
    assert _payment_status(engine, first_pay) == "submitted"
    assert _invoice(engine, number) == ("partly_paid", "10.00")
    assert sorted(_lines(done)) == sorted([
        ("sales_refund", CLEARING, "credit", "10.00", None),
        ("sales_refund", RECEIVABLE, "debit", "10.00", "Hooli")]), done["ledger"]

    card, done = _post(engine)
    assert _refunds(card) == [f"{number}: 6.00 USD, {number} owes 16.00 again, partly paid"], card["rows"]
    assert done["text"] == "Posted 1 provider result totalling 6.00 USD.", done["text"]
    rows = _findings(engine)
    assert rows["cs_part"]["posted_ref"] == first_pay, rows["cs_part"]
    second_refund = rows["re_part_b"]["posted_ref"]
    assert (rows["re_part_b"]["state"], second_refund[:4]) == ("posted", "REF-"), rows["re_part_b"]
    assert second_refund != first_refund, (first_refund, second_refund)
    assert _payment_status(engine, first_pay) == "submitted"
    assert _invoice(engine, number) == ("partly_paid", "16.00")
    assert sorted(_lines(done)) == sorted([
        ("sales_refund", CLEARING, "credit", "6.00", None),
        ("sales_refund", RECEIVABLE, "debit", "6.00", "Hooli")]), done["ledger"]

    nothing = door.act(engine, POST, {}, owner(engine))
    assert (nothing["kind"], nothing["code"]) == ("refusal", "nothing_to_post"), nothing
