"""A Stripe payout posts only once it is final, and one that fails after it posted is reversed with words.

Stripe says a payout can turn from paid to failed within 5 business days, so a paid payout is final only after the
5th business day (Monday to Friday) after its arrival. Through the door on the demo books (USD), with Stripe's
answers scripted at the transport and the books' day moved on between the steps: a payout that arrived on Monday
16 Nov is shown on the results card, with words, and not posted, on the day it arrived and on the 5th business day
after it, and the check holds its cursor there, so it reads the payout again even after a newer payout; it posts
the day after. When Stripe then shows it failed, the next check stages its reversal, and the card reverses it, with
words, from the bank back to the clearing account.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_payments import staged as _staged
from erpclaw_payments import tables as t

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payments_links"))

from pay_links_support import made_answer, owner, play, stripe, switch_on_payments  # noqa: E402,F401

ARRIVED, FIFTH, FINAL, FAILED = "2026-11-16", "2026-11-23", "2026-11-24", "2026-11-26"
PAID_AT = int(datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc).timestamp())
PAYOUT_AT = int(datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc).timestamp())
LATER_AT = PAYOUT_AT + 3600
ARRIVAL = int(datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc).timestamp())
CLEARING, BANK = "1195", "1100"
POST = "post_provider_results"


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on the payout's arrival day, payments switched on and set up, Stripe scripted."""
    monkeypatch.setenv("ERPCLAW_TODAY", ARRIVED)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    return engine


def _listed(*items) -> tuple[int, dict]:
    return 200, {"object": "list", "data": list(items), "has_more": False}


def _balance(minor: int) -> tuple[int, dict]:
    return 200, {"object": "balance", "available": [{"amount": minor, "currency": "usd"}], "pending": []}


def _session(number: str) -> dict:
    return {
        "id": "cs_window", "object": "checkout.session", "amount_total": 5600, "created": PAID_AT,
        "currency": "usd", "metadata": {"erpclaw_invoice": number}, "payment_status": "paid", "status": "complete",
        "payment_intent": {"id": "pi_window", "object": "payment_intent", "latest_charge": {
            "id": "ch_window", "object": "charge",
            "balance_transaction": {"id": "txn_window", "object": "balance_transaction", "fee": 192,
                                    "currency": "usd"}}},
    }


def _payout(status: str) -> dict:
    return {"id": "po_window", "object": "payout", "amount": 10000, "arrival_date": ARRIVAL, "created": PAYOUT_AT,
            "currency": "usd", "status": status}


def _later() -> dict:
    """A newer payout that Stripe canceled: final at once, it stages nothing and holds no cursor."""
    return {"id": "po_later", "object": "payout", "amount": 2500, "arrival_date": ARRIVAL + 86400,
            "created": LATER_AT, "currency": "usd", "status": "canceled"}


def _check(engine, stripe, number: str, *payouts: dict) -> dict:
    stripe.answer(_listed(_session(number)), _listed(), _listed(), _listed(*payouts), _balance(0))
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    return out


def _payouts_cursor(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(t.provider_state.c.cursor).where(
            t.provider_state.c.provider == "stripe", t.provider_state.c.resource == "payouts")).scalar_one()


def _payout_row(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.finding).where(t.finding.c.object_id == "po_window")).mappings().one())


def _due(engine) -> dict:
    with engine.connect() as conn:
        return _staged.due_work_fn(company_ctx(conn), _staged.DueWorkIn())


def _post(engine) -> tuple[dict, dict]:
    card = door.act(engine, POST, {}, owner(engine))
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    return card, done


def _rows(card: dict) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"] if row["label"] != "Company"]


def _lines(done: dict) -> list[tuple[str, str, str, str]]:
    """Each new ledger line: voucher type, account, side, books amount."""
    return [(posting["voucher_type"], line["account"], line["side"], line["amount"])
            for posting in done["ledger"] for line in posting["lines"]]


def test_a_payout_posts_once_final_and_one_that_fails_after_posting_is_reversed(books, stripe, monkeypatch):
    engine = books
    _, made = play(engine, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                             "quantity": "2"}]})
    number = made["data"]["number"]
    stripe.answer(made_answer(f"plink_{number}", f"https://buy.stripe.com/{number}"))
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    waits = "100.00 USD from Stripe, arrived on 2026-11-16: Stripe can still fail it until then."

    # The day it arrived: the payment posts; the paid payout is shown and not posted, and the check holds it.
    out = _check(engine, stripe, number, _payout("paid"), _later())
    assert [row["kind"] for row in out["data"]["findings"]] == ["paid", "payout"], out
    assert _payouts_cursor(engine) == str(PAYOUT_AT)
    card, done = _post(engine)
    assert ("Payout posts on 2026-11-24", waits) in _rows(card), card["rows"]
    assert not [row for row in _rows(card) if row[0] == "Payout"], card["rows"]
    assert done["text"] == ("Posted 1 provider result totalling 56.00 USD. 1 payout posts once Stripe can no longer "
                            "fail it."), done["text"]
    assert done["data"] == {"posted": 1, "pending": [], "settling": [
        {"arrival": "2026-11-16", "final": "2026-11-24", "amount": "100.00", "currency": "USD"}]}, done["data"]
    assert {line[0] for line in _lines(done)} == {"sales_payment", "provider_fee"}
    assert _payout_row(engine)["state"] == "staged"

    # The 5th business day after it: still inside Stripe's window. The check reads it again; nothing posts.
    monkeypatch.setenv("ERPCLAW_TODAY", FIFTH)
    assert _check(engine, stripe, number, _payout("paid"), _later())["data"]["staged"] == 0
    assert _payouts_cursor(engine) == str(PAYOUT_AT)
    refused = door.act(engine, POST, {}, owner(engine))
    assert (refused["kind"], refused["code"]) == ("refusal", "nothing_to_post"), refused
    assert refused["text"] == ("There is nothing to post: no staged payment result can post today. The Stripe payout "
                               "of 100.00 USD posts on 2026-11-24: Stripe can still fail it until then."), refused
    listed = door.act(engine, "list_provider_results", {}, owner(engine))
    assert listed["data"]["count"] == 0, listed
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}

    # The day after: the payout is final and posts, dated the day it arrived.
    monkeypatch.setenv("ERPCLAW_TODAY", FINAL)
    assert _due(engine) == {"count": 1, "summary": "1 payment result to post."}
    card, done = _post(engine)
    assert done["text"] == "Posted 1 provider result totalling 100.00 USD.", done["text"]
    assert sorted(_lines(done)) == [("transfer", BANK, "debit", "100.00"), ("transfer", CLEARING, "credit", "100.00")]
    assert done["ledger"][0]["date"] == ARRIVED, done["ledger"]
    sent = _payout_row(engine)
    assert sent["state"] == "posted" and sent["posted_ref"].startswith("TR-"), sent

    # Stripe then shows it failed: the check stages its reversal, and the card reverses it with words.
    monkeypatch.setenv("ERPCLAW_TODAY", FAILED)
    out = _check(engine, stripe, number, _payout("failed"), _later())
    assert _payouts_cursor(engine) == str(LATER_AT)
    assert out["data"]["findings"] == [{"kind": "payout_failed", "invoice": None, "amount": "100.00",
                                        "currency": "USD"}], out
    assert "1 new result: failed payout to reverse, due 2026-11-16 100.00 USD." in out["text"], out["text"]
    card, done = _post(engine)
    bank = next(value for label, value in _rows(card) if label == "Payout failed")
    assert bank.startswith(f"Stripe payout po_window of 100.00 USD failed after it posted as {sent['posted_ref']}: "
                           f"the money is back at Stripe, so this card reverses it, from {BANK} "), bank
    assert bank.endswith(f" back to {CLEARING} Stripe Clearing."), bank
    assert done["text"] == "Posted 1 provider result totalling 100.00 USD.", done["text"]
    assert sorted(_lines(done)) == [("transfer", BANK, "credit", "100.00"), ("transfer", CLEARING, "debit", "100.00")]
    assert done["ledger"][0]["date"] == FAILED, done["ledger"]
    back = _payout_row(engine)
    assert (back["kind"], back["state"]) == ("payout_failed", "posted"), back
    assert back["posted_ref"].startswith("TR-") and back["posted_ref"] != sent["posted_ref"], back

    # Read again, it stays as it is: nothing more is staged or posted.
    assert _check(engine, stripe, number, _later())["data"]["staged"] == 0
    nothing = door.act(engine, POST, {}, owner(engine))
    assert (nothing["kind"], nothing["code"]) == ("refusal", "nothing_to_post"), nothing
