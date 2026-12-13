"""A Stripe fee is booked in its own currency or held, never in the sale's; one object the books cannot take is
held, and the rest of the check stages and posts.

Through the door on the demo books (USD), with Stripe's answers scripted at the transport. Stripe takes its fee in
the balance transaction's own currency, which may differ from the sale's. A fee in the sale's currency posts as
before. A fee in the books' currency posts in books money with no rate. A fee in a third currency is held: the
payment posts without it, and the held row, with words that name the fee and the payment, stays on the results card
and the daily line until the owner records the fee by hand and closes the row; it never posts. The lost dispute's
fee follows the same three cases. A Stripe object whose amount the books cannot hold (a TWD fee with cents) is held
with words that say why, while the other objects of the same check stage and post; a later check never takes it
again. A balance the books cannot show is named in the answer. A daily check that held or could not finish
something says so in the daily line.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_payments import staged as _staged
from erpclaw_payments import tables as t

from pay_links_support import links, made_answer, owner, play, stripe, switch_on_payments  # noqa: F401

TODAY = "2026-11-15"
RATE_DAY = "2025-01-01"
PAID_AT = int(datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc).timestamp())
CLEARING, FEES, CHARGEBACKS, RECEIVABLE = "1195", "6310", "6320", "1200"
CLOSE = "close_provider_result"
POST = "post_provider_results"


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up, a EUR rate of 1.10 USD, and Stripe scripted
    at the transport."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    play(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": RATE_DAY})
    return engine


def _invoice(engine, stripe, currency: str, price: str | None) -> str:
    """An invoice for Hooli in the currency with a made Stripe pay link; its number. No price is two Copper Wire at
    the list price of 28.00 USD."""
    line = {"item": "Copper Wire", "quantity": "1", "rate": price} if price else {"item": "Copper Wire",
                                                                                 "quantity": "2"}
    _, done = play(engine, "create_invoice", {"customer": "Hooli", "currency": currency, "items": [line]})
    number = done["data"]["number"]
    stripe.answer(made_answer(f"plink_{number}", f"https://buy.stripe.com/{number}"))
    play(engine, "make_pay_link", {"invoice": number, "provider": "stripe"})
    return number


def _session(sid: str, number: str, currency: str, total: int, fee: int, fee_currency: str,
             at: int = PAID_AT) -> dict:
    """Stripe's paid checkout session for the invoice; its charge's balance transaction names its fee's currency."""
    return {
        "id": sid, "object": "checkout.session", "amount_total": total, "created": at,
        "currency": currency, "metadata": {"erpclaw_invoice": number}, "payment_status": "paid",
        "status": "complete",
        "payment_intent": {"id": f"pi_{sid}", "object": "payment_intent", "latest_charge": {
            "id": f"ch_{sid}", "object": "charge",
            "balance_transaction": {"id": f"txn_{sid}", "object": "balance_transaction", "fee": fee,
                                    "currency": fee_currency}}},
    }


def _lost(did: str, charge: str, total: int, fee: int, fee_currency: str) -> dict:
    return {"id": did, "object": "dispute", "amount": total, "charge": charge, "created": PAID_AT + 3600,
            "currency": "eur", "metadata": {}, "status": "lost",
            "balance_transactions": [{"id": f"txn_{did}", "object": "balance_transaction", "amount": -total,
                                      "fee": fee, "currency": fee_currency}]}


def _listed(*items) -> tuple[int, dict]:
    return 200, {"object": "list", "data": list(items), "has_more": False}


def _balance(available: list, pending: list | None = None) -> tuple[int, dict]:
    return 200, {"object": "balance", "available": [{"amount": a, "currency": c} for a, c in available],
                 "pending": [{"amount": a, "currency": c} for a, c in pending or []]}


def _check(engine) -> dict:
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner(engine))
    assert out["kind"] == "read", out
    return out


def _post(engine) -> tuple[dict, dict]:
    card = door.act(engine, POST, {}, owner(engine))
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    return card, done


def _lines(done: dict) -> list[tuple[str, str, str, str, str | None]]:
    """Each new ledger line: voucher type, account, side, books amount, party."""
    return [(posting["voucher_type"], line["account"], line["side"], line["amount"], line.get("party"))
            for posting in done["ledger"] for line in posting["lines"]]


def _fee_entries(engine) -> list[tuple[str, str, str | None, str, str]]:
    """Each ledger line of a provider fee: its currency, its own debit, its rate (1 for books money), and its books
    debit and credit."""
    with engine.connect() as conn:
        rows = conn.execute(select(
            m.ledger_entry.c.currency, m.ledger_entry.c.debit, m.ledger_entry.c.rate,
            m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id).where(
            m.posting.c.voucher_type == "provider_fee").order_by(
            m.posting.c.seq, m.ledger_entry.c.line_no)).all()
    return [(cur, str(debit), None if rate is None else str(rate), str(fd), str(fc))
            for cur, debit, rate, fd, fc in rows]


def _postings(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def _findings(engine) -> dict[str, dict]:
    with engine.connect() as conn:
        return {r["object_id"]: dict(r) for r in conn.execute(select(t.finding)).mappings()}


def _due(engine) -> dict:
    with engine.connect() as conn:
        return _staged.due_work_fn(company_ctx(conn), _staged.DueWorkIn())


def _rows(card: dict) -> list[tuple[str, str]]:
    return [(row["label"], row["value"]) for row in card["rows"]]


def _close(engine, held: str) -> dict:
    card = door.act(engine, CLOSE, {"held": held}, owner(engine))
    assert card["kind"] == "card", card
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}], card
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted", done
    assert done["ledger"] == [], done
    return done


def _fee_words(fee: str, fee_currency: str, sid: str) -> str:
    return (f"Stripe took a fee of {fee} {fee_currency} on this 100.00 EUR payment. Record the fee by hand, then "
            f"close this row with close_provider_result for {sid}.")


def test_a_fee_in_the_books_currency_posts_with_no_rate_and_one_in_a_third_currency_is_held_until_closed(
        books, stripe):
    """Tests (b) and (c), and the EUR sale with a USD fee. USD books, two EUR invoices of 100.00 paid by card: Stripe
    took 3.88 USD on one and 2.10 GBP on the other. Neither fee is staged in EUR. Both payments post at the EUR
    rate; the USD fee posts as 3.88 USD with no rate; the GBP fee is held with words, counted in the list and the
    daily line, closed by the owner with nothing posted, and a later check of the same answer posts nothing
    more."""
    engine = books
    usd_fee = _invoice(engine, stripe, "EUR", "100.00")
    gbp_fee = _invoice(engine, stripe, "EUR", "100.00")
    answer = (_listed(_session("cs_usd_fee", usd_fee, "eur", 10000, 388, "usd"),
                      _session("cs_gbp_fee", gbp_fee, "eur", 10000, 210, "gbp", PAID_AT + 60)),
              _listed(), _listed(), _listed(), _balance([(10000, "usd")]))
    stripe.answer(*answer)
    out = _check(engine)
    held = _fee_words("2.10", "GBP", "cs_gbp_fee")
    assert out["data"]["findings"] == [
        {"kind": "paid", "invoice": usd_fee, "amount": "100.00", "currency": "EUR"},
        {"kind": "paid", "invoice": gbp_fee, "amount": "100.00", "currency": "EUR"}]
    assert out["data"]["held"] == [{"id": "cs_gbp_fee", "invoice": gbp_fee, "words": held}]
    assert held in out["text"], out["text"]
    staged = _findings(engine)
    assert [(staged[sid]["currency"], staged[sid]["amount"], staged[sid]["fee"])
            for sid in ("cs_usd_fee", "cs_gbp_fee")] == [("EUR", Decimal("100.00"), None)] * 2

    listed = door.act(engine, "list_provider_results", {}, owner(engine))
    assert listed["data"]["count"] == 2, listed
    assert listed["data"]["held"] == [{"provider": "stripe", "id": "cs_gbp_fee", "invoice": gbp_fee,
                                       "words": held}], listed
    assert listed["text"].endswith(f"1 needs your check: {gbp_fee}: {held}"), listed["text"]
    assert _due(engine) == {"count": 3, "summary": "2 payment results to post, 1 payment result needs your check."}

    card, done = _post(engine)
    assert ("Fee", f"{usd_fee}: 3.88 USD, to Stripe") in _rows(card), card["rows"]
    assert ("Needs your check", f"{gbp_fee}: {held}") in _rows(card), card["rows"]
    assert done["text"] == "Posted 2 provider results totalling 220.00 USD.", done["text"]
    assert sorted(_lines(done)) == sorted([
        ("sales_payment", CLEARING, "debit", "110.00", None),
        ("sales_payment", RECEIVABLE, "credit", "110.00", "Hooli"),
        ("provider_fee", FEES, "debit", "3.88", None),
        ("provider_fee", CLEARING, "credit", "3.88", None),
        ("sales_payment", CLEARING, "debit", "110.00", None),
        ("sales_payment", RECEIVABLE, "credit", "110.00", "Hooli")]), done["ledger"]
    assert _fee_entries(engine) == [("USD", "3.88", "1", "3.88", "0.00"), ("USD", "0.00", "1", "0.00", "3.88")]
    for number in (usd_fee, gbp_fee):
        again = door.act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"}, owner(engine))
        assert (again["kind"], again["code"]) == ("refusal", "invoice_not_open"), again  # paid in full
    assert _due(engine) == {"count": 1, "summary": "1 payment result needs your check."}

    refused = door.act(engine, POST, {}, owner(engine))
    assert (refused["kind"], refused["code"]) == ("refusal", "nothing_to_post"), refused
    assert refused["text"].endswith(f"{gbp_fee}: {held}"), refused["text"]
    unknown = door.act(engine, CLOSE, {"held": "cs_usd_fee"}, owner(engine))
    assert (unknown["kind"], unknown["code"]) == ("refusal", "no_held_result"), unknown

    closed = _close(engine, "cs_gbp_fee")
    assert closed["data"] == {"held": "cs_gbp_fee", "provider": "stripe", "state": "closed"}, closed
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}
    gone = door.act(engine, CLOSE, {"held": "cs_gbp_fee"}, owner(engine))
    assert (gone["kind"], gone["code"]) == ("refusal", "no_held_result"), gone

    before = _postings(engine)
    stripe.answer(*answer)
    later = _check(engine)
    assert (later["data"]["staged"], later["data"]["held"]) == (0, []), later
    nothing = door.act(engine, POST, {}, owner(engine))
    assert (nothing["kind"], nothing["code"]) == ("refusal", "nothing_to_post"), nothing
    assert _postings(engine) == before
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}


@pytest.mark.parametrize("fee_currency, fee_lines, entries, held", [
    ("eur", [(FEES, "debit", "16.50"), (CLEARING, "credit", "16.50")],
     [("EUR", "15.00", "1.1", "16.50", "0.00"), ("USD", "0.00", "1", "0.00", "16.50")], False),
    ("usd", [(FEES, "debit", "15.00"), (CLEARING, "credit", "15.00")],
     [("USD", "15.00", "1", "15.00", "0.00"), ("USD", "0.00", "1", "0.00", "15.00")], False),
    ("gbp", [], [], True),
])
def test_the_lost_disputes_fee_follows_its_own_currency(books, stripe, fee_currency, fee_lines, entries, held):
    """The lost dispute's fee in another currency. A EUR payment of 100.00 with its fee in EUR posts; the dispute is
    lost with a fee of 15.00 in EUR (at the payment's rate), in USD (books money, no rate) or in GBP (held). The
    chargeback posts at the payment's rate in each case."""
    engine = books
    number = _invoice(engine, stripe, "EUR", "100.00")
    paid = _session("cs_disputed", number, "eur", 10000, 320, "eur")
    stripe.answer(_listed(paid), _listed(), _listed(), _listed(), _balance([(10000, "usd")]))
    _check(engine)
    _post(engine)
    paid_fees = _fee_entries(engine)
    assert paid_fees == [("EUR", "3.20", "1.1", "3.52", "0.00"), ("USD", "0.00", "1", "0.00", "3.52")]

    stripe.answer(_listed(paid), _listed(), _listed(_lost("du_lost", "ch_cs_disputed", 10000, 1500, fee_currency)),
                  _listed(), _balance([(0, "usd")]))
    out = _check(engine)
    assert out["data"]["findings"] == [{"kind": "dispute_lost", "invoice": number, "amount": "100.00",
                                        "currency": "EUR"}], out
    words = (f"Stripe took a dispute fee of 15.00 GBP on this 100.00 EUR chargeback. Record the fee by hand, then "
             f"close this row with close_provider_result for du_lost.")
    assert out["data"]["held"] == ([{"id": "du_lost", "invoice": number, "words": words}] if held else [])
    assert _findings(engine)["du_lost"]["fee"] == (Decimal("15.00") if fee_currency == "eur" else None)

    card, done = _post(engine)
    assert [(a, s, v) for kind, a, s, v, _ in _lines(done) if kind == "provider_chargeback"] == [
        (CHARGEBACKS, "debit", "110.00"), (CLEARING, "credit", "110.00")], done["ledger"]
    assert [(a, s, v) for kind, a, s, v, _ in _lines(done) if kind == "provider_fee"] == fee_lines
    assert _fee_entries(engine) == paid_fees + entries
    if held:
        assert ("Needs your check", f"{number}: {words}") in _rows(card), card["rows"]
        assert _due(engine) == {"count": 1, "summary": "1 payment result needs your check."}
        _close(engine, "du_lost")
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}


def _twd_why(fee: str) -> str:
    return f"Stripe gave {fee} TWD, but these books keep TWD in whole units"


def test_one_object_the_books_cannot_take_is_held_and_the_rest_of_the_check_posts(books, stripe):
    """A TWD fee with cents is held while a USD result of the same check posts; the 800.45 TWD balance and a KWD
    balance are named, not refused; a held object is not taken again at the next run; the daily check's line
    names what it held and a check that could not finish; the owner records the payment by hand and closes the
    row."""
    from erpclaw_books_server import due_work

    engine = books
    play(engine, "set_exchange_rate", {"currency": "TWD", "rate": "0.031", "date": RATE_DAY})
    twd = _invoice(engine, stripe, "TWD", "1200")
    usd = _invoice(engine, stripe, "USD", None)
    sessions = _listed(_session("cs_twd", twd, "twd", 120000, 143, "twd", PAID_AT + 60),
                       _session("cs_usd", usd, "usd", 5600, 192, "usd"))
    calls = len(stripe.requests)
    # The first read of the sessions names the object it cannot take; the check holds it and reads them again.
    stripe.answer(sessions, sessions, _listed(), _listed(), _listed(),
                  _balance([(5408, "usd"), (80045, "twd")], [(1000, "kwd")]))
    out = _check(engine)
    assert [path.split("?")[0] for _, path in stripe.calls()[calls:]] == [
        "/v1/checkout/sessions", "/v1/checkout/sessions", "/v1/refunds", "/v1/disputes", "/v1/payouts",
        "/v1/balance"]
    held = (f"Stripe payment cs_twd cannot be taken: {_twd_why('1.43')}. Record the payment by hand, then close "
            f"this row with close_provider_result for cs_twd.")
    assert out["data"]["findings"] == [{"kind": "paid", "invoice": usd, "amount": "56.00", "currency": "USD"}]
    assert out["data"]["held"] == [{"id": "cs_twd", "invoice": twd, "words": held}]
    assert out["data"]["balance"] == {"USD": "54.08"}
    kwd_why = ("Stripe gave an amount in KWD, but Stripe's page of currencies gives no rule for KWD amounts (these "
               "books keep it to 3 decimal places)")
    assert out["data"]["unshown"] == [_twd_why("800.45"), kwd_why]
    assert out["data"]["error"] == ""
    assert f"{twd}: {held}" in out["text"], out["text"]
    assert f"Balance not shown: {_twd_why('800.45')}; {kwd_why}." in out["text"], out["text"]
    assert list(_findings(engine)) == ["cs_usd"]
    assert [row["state"] for row in links(engine)] == ["made", "paid"]

    # The daily check: the held session is listed again and skipped without a second read; the dispute list
    # cannot be read, so the check ends there and says so.
    calls = len(stripe.requests)
    stripe.answer(sessions, _listed(), (200, {"object": "list", "data": "nope", "has_more": False}))
    settings = SimpleNamespace(due_hour=0, public_url="http://127.0.0.1:8001")
    notice = asyncio.run(due_work.run_tick(engine, settings, due_work.DueWorkState()))
    assert [path.split("?")[0] for _, path in stripe.calls()[calls:]] == [
        "/v1/checkout/sessions", "/v1/refunds", "/v1/disputes"]
    assert notice is not None
    assert ("1 payment result to post, 1 payment result needs your check, the last Stripe check could not finish "
            "today.") in notice["line"], notice["line"]
    assert list(_findings(engine)) == ["cs_usd"]

    card, done = _post(engine)
    assert ("Cannot be taken", f"{twd}: {held}") in _rows(card), card["rows"]
    assert sorted(_lines(done)) == sorted([
        ("sales_payment", CLEARING, "debit", "56.00", None),
        ("sales_payment", RECEIVABLE, "credit", "56.00", "Hooli"),
        ("provider_fee", FEES, "debit", "1.92", None),
        ("provider_fee", CLEARING, "credit", "1.92", None)]), done["ledger"]

    calls = len(stripe.requests)
    stripe.answer(sessions, _listed(), _listed(), _listed(), _balance([(5408, "usd")]))
    again = _check(engine)
    assert len(stripe.requests) - calls == 5
    assert (again["data"]["staged"], again["data"]["held"], again["data"]["error"]) == (0, [], ""), again
    assert _due(engine) == {"count": 1, "summary": "1 payment result needs your check."}

    play(engine, "record_payment", {"invoice": twd, "amount": "1200", "currency": "TWD", "method": "card",
                                    "account": "1100"})
    _close(engine, "cs_twd")
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}
