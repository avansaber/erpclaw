"""A pay link whose payment the owner undid says what is true everywhere it shows, takes no second payment, and
each way on works.

Through the door on the demo books (USD), with Stripe's answers scripted at the transport. A Stripe pay link of
56.00 is paid (fee 1.92), the payment posts, and the next day the owner reverses that payment: the invoice owes
56.00 again. The payment really happened at Stripe, so the link is not reopened by itself: it stays paid, and the
link list, the payments list and card, the daily line, the invoice document and the invoice mail say "paid at the
provider; its posting was undone on 16 Nov 2026" with the owner's ways on. No new link is made for the invoice and
the invoice shows no pay link while it stands so. Then the owner takes one of the ways on, and the figures and the
cards follow:

- post it again: the results card for the invoice posts the payment again (its fee stands and is not posted again);
  a part refund Stripe made meanwhile waits for it, then posts against the new payment as any part refund does;
- refund it at Stripe: the full refund posts nothing, since the books hold no payment, and closes; the link reads
  refunded, and the invoice takes a new link;
- close the link: the payment stays undone in the books, nothing posts, and the invoice takes a new link; the
  results card no longer posts it again.

After posting it again or the refund, the clearing account agrees with Stripe's balance; after a close it differs by
the payment the owner keeps outside the books, as the close card says.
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
from erpclaw_sales import tables as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payments_links"))

from pay_links_support import made_answer, owner, play, stripe, switch_on_payments  # noqa: E402,F401

PAID_DAY, UNDO_DAY = "2026-11-15", "2026-11-16"
PAID_AT = int(datetime(2026, 11, 15, 9, 0, tzinfo=timezone.utc).timestamp())
NEXT_DAY_AT = int(datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc).timestamp())
CLEARING, RECEIVABLE = "1195", "1200"
POST, CLOSE = "post_provider_results", "close_provider_result"
SESSION = "cs_undo"


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on the day of the payment, payments switched on and set up, Stripe scripted."""
    monkeypatch.setenv("ERPCLAW_TODAY", PAID_DAY)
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
        "id": SESSION, "object": "checkout.session", "amount_total": 5600, "created": PAID_AT,
        "currency": "usd", "metadata": {"erpclaw_invoice": number}, "payment_status": "paid", "status": "complete",
        "payment_intent": {"id": "pi_undo", "object": "payment_intent", "latest_charge": {
            "id": "ch_undo", "object": "charge",
            "balance_transaction": {"id": "txn_undo", "object": "balance_transaction", "fee": 192,
                                    "currency": "usd"}}},
    }


def _refund(rid: str, minor: int) -> dict:
    return {"id": rid, "object": "refund", "amount": minor, "charge": "ch_undo", "created": NEXT_DAY_AT,
            "currency": "usd", "metadata": {}, "status": "succeeded"}


def _check(engine, stripe, *answers) -> dict:
    """One Stripe check: the sessions, refunds, disputes and payouts lists, then the balance."""
    stripe.answer(*answers)
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    return out


def _act(engine, action: str, fields: dict) -> dict:
    return door.act(engine, action, dict(fields), owner(engine))


def _approve(engine, card: dict) -> dict:
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    return done


def _rows(card: dict) -> list[tuple[str, str]]:
    """The card's own rows, after the company row every card starts with."""
    return [(row["label"], row["value"]) for row in card["rows"] if row["label"] != "Company"]


def _lines(done: dict) -> list[tuple[str, str, str, str, str | None]]:
    """Each new ledger line: voucher type, account, side, books amount, party."""
    return [(posting["voucher_type"], line["account"], line["side"], line["amount"], line.get("party"))
            for posting in done["ledger"] for line in posting["lines"]]


def _findings(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return {r["object_id"]: dict(r) for r in conn.execute(select(t.finding)).mappings()}


def _links(engine, number: str) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link).where(t.link.c.invoice_number == number).order_by(
            t.link.c.created_at, t.link.c.id)).mappings()]


def _invoice(engine, number: str) -> tuple[str, str]:
    with engine.connect() as conn:
        row = conn.execute(select(st.invoice.c.status, st.invoice.c.outstanding).where(
            st.invoice.c.number == number)).one()
    return row.status, str(row.outstanding)


def _due(engine) -> dict:
    with engine.connect() as conn:
        return _staged.due_work_fn(company_ctx(conn), _staged.DueWorkIn())


def _ways(number: str) -> str:
    return (f"Post it again with post_provider_results for invoice {number}, refund it at Stripe, or close the link "
            f"with close_provider_result for {SESSION} and make a new one.")


def _undone_words(number: str) -> str:
    """The words for the invoice's pay link, wherever it shows: what is true, and the owner's ways on."""
    return (f"{number}: its Stripe pay link was paid at the provider; its posting was undone on 16 Nov 2026. "
            + _ways(number))


def _link_line(engine, number: str) -> str:
    """The invoice's lines of the pay link list."""
    out = _act(engine, "list_pay_links", {"invoice": number})
    assert out["kind"] == "read", out
    return out["text"].split("\n", 1)[1]


def _paid_posted_undone(engine, stripe, monkeypatch) -> tuple[str, str]:
    """An invoice of 56.00 for Hooli with a Stripe pay link, paid at Stripe and posted on the 15th; on the 16th the
    owner reverses the payment. Its number and the reversed payment's."""
    _, made = play(engine, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                             "quantity": "2"}]})
    number = made["data"]["number"]
    stripe.answer(made_answer(f"plink_{number}", f"https://buy.stripe.com/{number}"))
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    _check(engine, stripe, _listed(_session(number)), _listed(), _listed(), _listed(), _balance(5408))
    _approve(engine, _act(engine, POST, {}))
    paid = _findings(engine)[SESSION]["posted_ref"]
    assert paid.startswith("PAY-") and _invoice(engine, number) == ("paid", "0.00"), paid
    assert [row["state"] for row in _links(engine, number)] == ["paid"]

    monkeypatch.setenv("ERPCLAW_TODAY", UNDO_DAY)
    done = _approve(engine, _act(engine, "reverse_payment", {"payment": paid}))
    assert done["text"] == f"Reversed {paid} (56.00 USD) on 16 Nov 2026: {number} owes 56.00 USD again.", done
    assert _invoice(engine, number) == ("submitted", "56.00")
    return number, paid


def _reads_say_what_is_true(engine, stripe, number: str) -> None:
    """Every place the link shows says it was paid at the provider and its posting undone, with the ways on; the
    link is not reopened and takes no second payment."""
    words = _undone_words(number)
    assert _link_line(engine, number) == (
        f"  {number} Stripe 56.00 USD, paid at the provider; its posting was undone on 16 Nov 2026. "
        + _ways(number))
    listed = _act(engine, "list_pay_links", {"invoice": number})
    assert listed["data"]["links"] == [{
        "provider": "stripe", "invoice": number, "state": "paid", "amount": "56.00", "currency": "USD", "url": "",
        "undone_on": "2026-11-16", "words": words}], listed["data"]

    results = _act(engine, "list_provider_results", {})
    assert results["text"] == f"No staged payment results. 1 pay link needs your check: {words}", results["text"]
    assert results["data"]["pay_links"] == [{"provider": "stripe", "invoice": number, "id": SESSION,
                                             "undone_on": "2026-11-16", "words": words}], results["data"]
    assert _due(engine) == {"count": 1, "summary": "1 pay link needs your check."}
    refused = _act(engine, POST, {})
    assert (refused["kind"], refused["code"]) == ("refusal", "nothing_to_post"), refused
    assert refused["text"] == f"There is nothing to post: no staged payment result can post today. {words}"

    document = _act(engine, "get_invoice_document", {"invoice": number, "format": "text"})
    assert document["kind"] == "read", document
    assert "pay_link" not in document["data"] and "Pay online" not in document["text"], document
    assert document["data"]["pay_link_note"] == words
    assert document["text"].endswith(f" {words}"), document["text"]
    mail = _act(engine, "email_invoice", {"invoice": number})
    assert ("Pay link", words) in _rows(mail), mail["rows"]

    again = _act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    assert (again["kind"], again["code"]) == ("refusal", "pay_link_paid_undone"), again
    assert again["text"] == words
    sent = len(stripe.requests)
    out = _check(engine, stripe, _listed(_session(number)), _listed(), _listed(), _listed(), _balance(5408))
    assert out["data"]["findings"] == [], out["data"]
    assert len(stripe.requests) == sent + 5, stripe.calls()  # the five reads, and no link made or changed
    assert [row["state"] for row in _links(engine, number)] == ["paid"]


@pytest.mark.parametrize("way", ["post_again", "refund", "close"])
def test_a_paid_link_whose_payment_was_undone_says_so_and_each_way_on_works(books, stripe, monkeypatch, way):
    """Paid at Stripe, posted, undone by the owner: the link reads as what is true everywhere it shows and takes no
    second payment; then each way on (post again, refund at Stripe, close and make a new link), with the figures
    after it."""
    engine = books
    number, first = _paid_posted_undone(engine, stripe, monkeypatch)
    _reads_say_what_is_true(engine, stripe, number)
    words = _undone_words(number)

    if way == "post_again":
        # Stripe refunded 10.00 of it meanwhile: the part refund waits for the payment to stand again.
        out = _check(engine, stripe, _listed(_session(number)), _listed(_refund("re_undo_part", 1000)), _listed(),
                     _listed(), _balance(4408))
        assert out["data"]["findings"] == [{"kind": "refund", "invoice": number, "amount": "10.00",
                                            "currency": "USD"}], out["data"]
        waits = (f"{number}: its payment's posting was undone on 16 Nov 2026; this refund posts once the payment "
                 f"is posted again with post_provider_results for invoice {number}.")
        refused = _act(engine, POST, {})
        assert refused["code"] == "nothing_to_post", refused
        assert words in refused["text"], refused["text"]

        card = _act(engine, POST, {"invoice": number})
        assert _rows(card) == [
            ("Payment posted again", f"{number} (Hooli): 56.00 USD, paid at Stripe on 15 Nov 2026; its posting "
                                     f"{first} was undone on 16 Nov 2026"),
            ("Applied to", f"{number} (56.00 of 56.00 outstanding), now paid"),
            ("Fee", f"{number}: the Stripe fee of 1.92 USD stands as posted; it is not posted again"),
            ("Refund", waits)], card["rows"]
        done = _approve(engine, card)
        assert done["text"] == "Posted 1 provider result totalling 56.00 USD.", done["text"]
        assert sorted(_lines(done)) == sorted([
            ("sales_payment", CLEARING, "debit", "56.00", None),
            ("sales_payment", RECEIVABLE, "credit", "56.00", "Hooli")]), done["ledger"]
        rows = _findings(engine)
        second = rows[SESSION]["posted_ref"]
        assert second.startswith("PAY-") and second != first, (first, second)
        assert (rows[SESSION]["state"], rows["re_undo_part"]["state"]) == ("posted", "staged")
        assert _invoice(engine, number) == ("paid", "0.00")
        assert _link_line(engine, number) == f"  {number} Stripe paid 56.00 USD https://buy.stripe.com/{number}"
        assert _due(engine) == {"count": 1, "summary": "1 payment result to post."}

        card = _act(engine, POST, {})
        assert _rows(card) == [("Refund", f"{number}: 10.00 USD, {number} owes 10.00 again, partly paid")], card["rows"]
        _approve(engine, card)
        assert _invoice(engine, number) == ("partly_paid", "10.00")
        nothing = _act(engine, POST, {"invoice": number})
        assert nothing["text"] == "There is nothing to post: no staged payment result can post today.", nothing
        balance, difference = 4408, "0.00"
    elif way == "refund":
        out = _check(engine, stripe, _listed(_session(number)), _listed(_refund("re_undo_full", 5600)), _listed(),
                     _listed(), _balance(-192))
        assert out["data"]["findings"] == [{"kind": "refund", "invoice": number, "amount": "56.00",
                                            "currency": "USD"}], out["data"]
        card = _act(engine, POST, {})
        assert _rows(card) == [
            ("Refund", f"{number}: 56.00 USD refunded at Stripe; its payment's posting was undone on 16 Nov 2026, "
                       "so nothing posts, and this refund closes.")], card["rows"]
        done = _approve(engine, card)
        assert done["ledger"] == [], done["ledger"]
        assert done["text"] == (f"Closed the Stripe refund re_undo_full of {number}: its payment's posting was "
                                "undone, so nothing posts for it."), done["text"]
        assert _findings(engine)["re_undo_full"]["state"] == "closed"
        assert _invoice(engine, number) == ("submitted", "56.00")
        assert _link_line(engine, number) == (
            f"  {number} Stripe 56.00 USD, paid at the provider and refunded there on 16 Nov 2026; its posting was "
            "undone on 16 Nov 2026.")
        balance, difference = -192, "0.00"
    else:
        card = _act(engine, CLOSE, {"held": SESSION})
        assert _rows(card) == [
            ("Pay link", f"{number}: its Stripe pay link was paid at the provider; its posting was undone on "
                         "16 Nov 2026."),
            ("Closed", "The link stays paid and takes no payment; nothing posts, and the invoice can take a new "
                       "pay link.")], card["rows"]
        assert card["books"] == [{"text": "Nothing is posted.", "amount": None}], card
        done = _approve(engine, card)
        assert done["ledger"] == [], done["ledger"]
        assert done["text"] == (f"Closed the Stripe pay link of {number}: its payment stays undone in the books, "
                                "and the invoice can take a new pay link."), done["text"]
        assert _findings(engine)[SESSION]["state"] == "closed"
        assert _link_line(engine, number) == (
            f"  {number} Stripe 56.00 USD, paid at the provider; its posting was undone on 16 Nov 2026, and the "
            "link is closed.")
        nothing = _act(engine, POST, {"invoice": number})
        assert nothing["text"] == "There is nothing to post: no staged payment result can post today.", nothing
        balance, difference = 5408, "-56.00"

    if way != "post_again":
        # The invoice is owed and nothing stands open at Stripe: it takes a new link, and its document shows it.
        assert _due(engine) == {"count": 0, "summary": "No payment results to post."}
        stripe.answer(made_answer(f"plink_new_{number}", f"https://buy.stripe.com/new_{number}"))
        play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
        assert [row["state"] for row in _links(engine, number)] == ["paid", "made"]
        document = _act(engine, "get_invoice_document", {"invoice": number, "format": "text"})
        assert document["data"]["pay_link"] == {"provider": "stripe", "url": f"https://buy.stripe.com/new_{number}"}
        assert "pay_link_note" not in document["data"], document["data"]
    # What the books hold of the card money against what Stripe holds: equal, but for a payment closed outside them.
    out = _check(engine, stripe, _listed(), _listed(), _listed(), _listed(), _balance(balance))
    assert out["data"]["clearing"]["USD"]["difference"] == difference, out["data"]["clearing"]
