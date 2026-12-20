"""Pay links made before the currency fix ask Stripe for the old amount: they are named with words, closed at Stripe
with close_pay_link, and replaced by a new link at the right amount.

Before the fix, a pay link asked Stripe for the books' amount in the books' places: a 1,200 TWD invoice asked for
1200 of Stripe's minor units, which Stripe reads as 12.00 TWD; a 45,000.00 MGA invoice asked for 4500000, which
Stripe, taking MGA in whole units, reads as 4,500,000 MGA. Such a link stays live at Stripe after the update. The
line is the update that took the books' payments branch across the fix: an open Stripe link in TWD, ISK, UGX or MGA
made before it is shown with words on the payments card, the lists and the daily line; a link in another currency,
a paid one, and one made after the fix never are.

The old links are planted as the old code kept them, the payments branch is put back before the fix, and the owner's
update runs; everything else goes through the door on the demo books, with Stripe scripted at the keyed transport.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from erpclaw_books_server import due_work as daily
from erpclaw_core import books_update, door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, now
from erpclaw_payments import tables as t

from pay_links_support import NO_ANSWER, links, made_answer, owner, play, rows, stripe, switch_on_payments  # noqa: F401

TODAY = "2026-11-15"
RATE_DAY = "2025-01-01"
LEAKY = "No such payment link: rk_live_words_of_the_provider"
CLOSE = "close_pay_link"
PAID_AT = int(datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc).timestamp())


def _invoice(engine, currency: str, price: str | None = None) -> str:
    """An invoice of the demo books for Hooli in the currency, one line at the price, or two at the list price of
    28.00 USD; its number."""
    line = {"item": "Copper Wire", "quantity": "1", "rate": price} if price is not None else {
        "item": "Copper Wire", "quantity": "2"}
    _, done = play(engine, "create_invoice", {"customer": "Hooli", "currency": currency, "items": [line]})
    return done["data"]["number"]


def _plant_old_link(engine, number: str, currency: str, amount: str, link_id: str, state: str = "made") -> None:
    """A Stripe pay link row as the books kept it before the currency fix."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        party = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
            m.party.c.name == "Hooli")).scalar_one()
        conn.execute(t.link.insert().values(
            id=f"row-{link_id}", company_id=ctx.company_id, provider="stripe", invoice_number=number,
            customer_id=party, currency=currency, amount=amount, idempotency_key=f"erpclaw-{link_id}",
            provider_link_id=link_id, url=f"https://buy.stripe.com/{link_id}", state=state, off_confirmed=None,
            created_at=now(), changed_at=now()))


def _update_across_the_fix(engine, runtime_login) -> None:
    """The books' payments branch put back before the fix, then the owner's update brings them to this engine."""
    with engine.begin() as conn:
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'payments_0001' "
                                 "WHERE version_num LIKE 'payments\\_%'")).rowcount == 1
    done = books_update.update(engine, make_url(runtime_login).username)
    assert done["updated"] is True and done["plugins"]["payments"][0] == "payments_0001", done


def _listed(items: list) -> tuple[int, dict]:
    return 200, {"object": "list", "data": items, "has_more": False}


def _paid_session(number: str, name: str, total: int, fee: int, created: int) -> dict:
    """Stripe's paid TWD session for the invoice through the pay link plink_<name>, in Stripe's minor units."""
    return {
        "id": f"cs_{name}", "object": "checkout.session", "amount_total": total, "created": created,
        "currency": "twd", "metadata": {"erpclaw_invoice": number}, "payment_link": f"plink_{name}",
        "payment_status": "paid", "status": "complete",
        "payment_intent": {"id": f"pi_{name}", "object": "payment_intent", "latest_charge": {
            "id": f"ch_{name}", "object": "charge",
            "balance_transaction": {"id": f"txn_{name}", "fee": fee, "net": total - fee}}},
    }


def _answer_the_check(stripe, session: dict) -> None:
    """Stripe's answers to one check, in its order: sessions, refunds, disputes, payouts, balance."""
    stripe.answer(_listed([session]), _listed([]), _listed([]), _listed([]),
                  (200, {"object": "balance", "available": [], "pending": []}))


def _words(link_id: str, number: str, asks: str, right: str) -> str:
    return (f"Pay link {link_id} for {number} asks Stripe for {asks}, not {right} (made before the currency fix). "
            f"Close it with {CLOSE} and send a new link with make_pay_link.")


def _read(engine, action: str, fields: dict | None = None) -> dict:
    out = door.act(engine, action, dict(fields or {}), owner(engine))
    assert out["kind"] == "read", out
    return out


def _daily(engine) -> str:
    """The payments sentence of the daily line, as the line shows it."""
    collected = daily.collect(engine)
    [mine] = [item for item in collected["services"] if item["service"] == "payments.due_work"]
    sentence = daily.today_sentence(mine["summary"])
    assert sentence in daily.page_line(collected), collected
    return sentence


def _link(engine, link_id: str) -> dict:
    return next(row for row in links(engine) if row["provider_link_id"] == link_id)


@pytest.fixture
def books(engine, stripe, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up, rates for TWD and MGA, and Stripe scripted at
    the transport."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    switch_on_payments(engine)
    play(engine, "set_up_payments", {})
    for currency, rate in (("TWD", "0.031"), ("MGA", "0.00022")):
        play(engine, "set_exchange_rate", {"currency": currency, "rate": rate, "date": RATE_DAY})
    return engine


@pytest.mark.postgres_only("migration history")
def test_an_old_twd_link_is_named_closed_at_stripe_and_replaced_and_its_late_payment_waits(books, stripe,
                                                                                             runtime_login):
    """Tests 1 to 5: an old TWD link is listed with its words; close_pay_link switches it off at Stripe and marks
    it closed, and refuses a closed and a paid link; a new link asks for 1,200 TWD in Stripe's scale; a payment
    through the closed link (Stripe's 1200, 12 TWD) is held for the owner's check and never posted, and the results
    card shows it as one that needs the check while the new link's payment posts; an old USD link, an old paid TWD
    link and the new link are never listed."""
    engine = books
    twd, mga, usd, paid = (_invoice(engine, "TWD", "1200"), _invoice(engine, "MGA", "45000"),
                           _invoice(engine, "USD"), _invoice(engine, "TWD", "1500"))
    _plant_old_link(engine, twd, "TWD", "1200", "plink_old_twd")
    _plant_old_link(engine, mga, "MGA", "45000.00", "plink_old_mga")
    _plant_old_link(engine, usd, "USD", "56.00", "plink_old_usd")
    _plant_old_link(engine, paid, "TWD", "1500", "plink_old_paid", state="paid")
    _update_across_the_fix(engine, runtime_login)

    # 1. The two open links in TWD and MGA are named, with the amount each asks Stripe for and the right one.
    twd_words = _words("plink_old_twd", twd, "12.00 TWD", "1,200 TWD")
    mga_words = _words("plink_old_mga", mga, "4,500,000 MGA", "45,000.00 MGA")
    listed = _read(engine, "list_pay_links")
    assert {link["invoice"]: link.get("words") for link in listed["data"]["links"]} == {
        twd: twd_words, mga: mga_words, usd: None, paid: None}, listed["data"]
    assert f"    {twd_words}" in listed["text"].splitlines(), listed["text"]
    results = _read(engine, "list_provider_results")
    assert results["data"]["pay_links"] == [
        {"provider": "stripe", "invoice": twd, "link": "plink_old_twd", "words": twd_words},
        {"provider": "stripe", "invoice": mga, "link": "plink_old_mga", "words": mga_words}], results["data"]
    assert results["text"].endswith(f" {twd_words} {mga_words}"), results["text"]
    card = door.act(engine, "post_provider_results", {}, owner(engine))
    assert (card["kind"], card["code"]) == ("refusal", "nothing_to_post"), card
    assert card["text"].endswith(f" {twd_words} {mga_words}"), card["text"]
    assert _daily(engine) == f"{twd_words} {mga_words[:-1]} today."

    # 2. close_pay_link switches the TWD link off at Stripe and marks it closed; the books make no more use of it.
    card = door.act(engine, CLOSE, {"invoice": twd.lower()}, owner(engine))
    assert card["kind"] == "card", card
    assert rows(card)["Pay link"] == f"Stripe plink_old_twd for {twd}"
    assert rows(card)["Wrong amount"] == twd_words
    assert stripe.requests == []
    stripe.answer((200, {"id": "plink_old_twd", "object": "payment_link", "active": False}))
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted" and done["ledger"] == [], done
    assert done["data"] == {"provider": "stripe", "invoice": twd, "link": "plink_old_twd", "state": "closed"}
    assert stripe.calls() == [("POST", "/v1/payment_links/plink_old_twd")]
    assert stripe.form(0) == [("active", "false")]
    assert stripe.header(0, "Idempotency-Key") == "erpclaw-plink_old_twd-close"
    assert (_link(engine, "plink_old_twd")["state"], _link(engine, "plink_old_twd")["off_confirmed"]) == (
        "closed", None)
    assert _daily(engine) == f"{mga_words[:-1]} today."
    for fields, code, said in (
            ({"invoice": twd}, "pay_link_closed", f"The Stripe pay link for {twd} is closed already"),
            ({"link": "plink_old_paid"}, "pay_link_paid", f"The Stripe pay link for {paid} is paid"),
            ({"invoice": twd, "link": "plink_old_twd"}, "close_one", "Name one")):
        refused = door.act(engine, CLOSE, fields, owner(engine))
        assert (refused["kind"], refused["code"]) == ("refusal", code), refused
        assert said in refused["text"], refused["text"]
    assert len(stripe.requests) == 1

    # 3. A new link for the same invoice asks Stripe for 1,200 TWD in Stripe's scale, and is never listed.
    stripe.answer(made_answer("plink_new_twd", "https://buy.stripe.com/new_twd"))
    play(engine, "make_pay_link", {"invoice": twd, "provider": "stripe"})
    form = dict(stripe.form(1))
    assert (form["line_items[0][price_data][currency]"], form["line_items[0][price_data][unit_amount]"]) == (
        "twd", "120000")
    listed = _read(engine, "list_pay_links", {"invoice": twd})
    assert [(link["state"], link.get("words")) for link in listed["data"]["links"]] == [
        ("closed", None), ("made", None)], listed["data"]

    # 4. A payment Stripe still takes through the closed link is held for the owner's check, never staged or posted.
    _answer_the_check(stripe, _paid_session(twd, "old_twd", 1200, 100, PAID_AT))
    checked = _read(engine, "check_payments", {"provider": "stripe"})
    held_words = (f"Stripe payment cs_old_twd of 12 TWD came through pay link plink_old_twd, which was closed, so it "
                  f"is not posted as the payment of {twd}. Check it in Stripe: record it by hand or refund it, then "
                  f"close this row with close_provider_result for cs_old_twd.")
    assert (checked["data"]["findings"], checked["data"]["held"]) == (
        [], [{"id": "cs_old_twd", "invoice": twd, "words": held_words}]), checked["data"]
    with engine.connect() as conn:
        assert conn.execute(select(t.finding)).all() == []
    assert _link(engine, "plink_new_twd")["state"] == "made"
    assert _link(engine, "plink_old_twd")["state"] == "closed"
    card = door.act(engine, "post_provider_results", {"invoice": twd}, owner(engine))
    assert (card["kind"], card["code"]) == ("refusal", "nothing_to_post"), card
    assert f"{twd}: {held_words}" in card["text"], card["text"]
    assert _daily(engine) == f"1 payment result needs your check. {mga_words[:-1]} today."
    # The new link's payment (Stripe's 120000, 1,200 TWD) posts as the invoice's payment; the one through the
    # closed link stays on the card as one that needs the owner's check.
    _answer_the_check(stripe, _paid_session(twd, "new_twd", 120000, 4300, PAID_AT + 60))
    checked = _read(engine, "check_payments", {"provider": "stripe"})
    assert (checked["data"]["findings"], checked["data"].get("held", [])) == (
        [{"kind": "paid", "invoice": twd, "amount": "1200", "currency": "TWD"}], []), checked["data"]
    card = door.act(engine, "post_provider_results", {"invoice": twd}, owner(engine))
    assert card["kind"] == "card", card
    assert rows(card)["Needs your check"] == f"{twd}: {held_words}", rows(card)
    assert "Cannot be taken" not in rows(card)
    done = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert done["kind"] == "posted" and done["ledger"], done
    assert (_link(engine, "plink_new_twd")["state"], _link(engine, "plink_old_twd")["state"]) == ("paid", "closed")
    assert _daily(engine) == f"1 payment result needs your check. {mga_words[:-1]} today."

    # 5. Only the open old links in TWD, ISK, UGX or MGA were ever listed.
    listed = _read(engine, "list_pay_links")
    assert [link["invoice"] for link in listed["data"]["links"] if link.get("words")] == [mga], listed["data"]


@pytest.mark.parametrize("answer, code, why", [
    ((400, {"error": {"message": LEAKY, "type": "invalid_request_error"}}), "provider_refused",
     "Stripe refused to switch it off"),
    ((401, {"error": {"message": LEAKY}}), "key_refused",
     "Stripe refused the books' key; check it in the ERPClaw app's settings"),
    (NO_ANSWER, "outside_no_answer", "Stripe did not answer; try again later"),
])
def test_when_stripe_does_not_switch_the_link_off_nothing_changes(books, stripe, answer, code, why):
    """Test 2's refusal: Stripe does not confirm the switch-off, so the card says so and the link stays as it was."""
    engine = books
    number = _invoice(engine, "MGA", "45000")
    _plant_old_link(engine, number, "MGA", "45000.00", "plink_old_mga")
    card = door.act(engine, CLOSE, {"link": "plink_old_mga"}, owner(engine))
    assert card["kind"] == "card", card
    stripe.answer(answer)
    out = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    assert (out["kind"], out["code"]) == ("refusal", code), out
    assert out["text"].endswith(f"The Stripe pay link for {number} is not closed: {why}. Nothing was changed in "
                                "the books."), out["text"]
    assert LEAKY not in str(out)
    assert stripe.calls() == [("POST", "/v1/payment_links/plink_old_mga")]
    assert [(row["state"], row["off_confirmed"]) for row in links(engine)] == [("made", None)]
