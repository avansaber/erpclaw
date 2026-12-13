"""A card refund of a charge these books hold no result for is staged once, never posts from the staged results,
and is recorded by hand or closed.

Through the door on made-up books, with the provider's answers played from files: the check reads a refund of
a charge no paid result names and stages it with no invoice. The results card leaves it out with words that
name its refund id, its amount, the tool that records it by hand and the tool that closes it. The list and the
daily line count it apart from what a card could post. Recorded with the invoice the owner names, or closed,
it leaves every list, and a later check of the same answer stages nothing. A charge paid and refunded between
two checks is staged with its paid result and posts on the card after the payment's.
"""
from __future__ import annotations

import json

from erpclaw_core import door
from erpclaw_core.common import company_ctx

from erpclaw_payments import hand_refunds as _hand
from erpclaw_payments import results as _results
from erpclaw_payments import staged as _staged

from results_support import (DAY, add_customer, add_item, finding_row, ledger_lines, make_invoice, plant_link,
                             play, post_results, set_up_provider, stage)  # noqa: F401

HOST = "api.stripe.com"
START = 1794700800  # 00:00 of DAY in the company's time zone (UTC)
CLOSE = "close_provider_result"


def _refund(rid: str, created: int, charge: str, amount: int = 13500) -> dict:
    return {"id": rid, "object": "refund", "amount": amount, "charge": charge, "created": created,
            "currency": "usd", "metadata": {}, "status": "succeeded"}


def _session(sid: str, created: int, invoice: str, charge: str, total: int = 13500, fee: int = 422) -> dict:
    return {"id": sid, "object": "checkout.session", "amount_total": total, "created": created,
            "currency": "usd", "metadata": {"erpclaw_invoice": invoice},
            "payment_intent": {"id": f"pi_{sid}", "object": "payment_intent",
                               "charges": {"object": "list", "data": [{
                                   "id": charge, "object": "charge",
                                   "balance_transaction": {"id": f"txn_{sid}", "fee": fee,
                                                           "net": total - fee}}]}},
            "payment_link": f"plink_{sid}", "payment_status": "paid", "status": "complete"}


def _listed(items: list) -> dict:
    return {"object": "list", "data": items, "has_more": False}


class _Provider:
    """The provider's answers, one file per call, numbered per list as the keyed call reads them."""

    def __init__(self, tmp_path, monkeypatch):
        self.folder = tmp_path / "replay" / HOST
        self.folder.mkdir(parents=True)
        self.number = 0
        monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))

    def answers(self, *, sessions=(), refunds=(), cursors=None) -> None:
        """The next check's answers: each list from its cursor (00:00 of the day unless named)."""
        self.number += 1
        cursors = cursors or {}
        lists = {"checkout-sessions": list(sessions), "refunds": list(refunds), "disputes": [], "payouts": []}
        for name, items in lists.items():
            tag = cursors.get(name, START)
            (self.folder / f"GET-v1-{name}-gte-{tag}-n{self.number}.json").write_text(
                json.dumps(_listed(items)), encoding="utf-8")
        (self.folder / f"GET-v1-balance-asof-{START}-n{self.number}.json").write_text(json.dumps(
            {"object": "balance", "available": [{"amount": 0, "currency": "usd"}], "pending": []}),
            encoding="utf-8")


def _check(engine, owner) -> dict:
    out = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert out["kind"] == "read", out
    return out


def _listed_results(engine, owner) -> dict:
    out = door.act(engine, "list_provider_results", {}, owner)
    assert out["kind"] == "read", out
    return out


def _due(engine) -> dict:
    with engine.connect() as conn:
        return _staged.due_work_fn(company_ctx(conn), _staged.DueWorkIn())


def _staged_row(engine, object_id: str) -> dict:
    from sqlalchemy import select

    from erpclaw_payments import tables as t

    with engine.connect() as conn:
        return dict(conn.execute(select(t.finding).where(t.finding.c.object_id == object_id)).mappings().one())


def _books(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _words(refund: str) -> str:
    return (f"Refund {refund} of 135.00 USD: a refund of a card payment these books hold no result for, so "
            "ERPClaw cannot post it from the staged results. If that payment was recorded by hand, record the "
            f"refund with record_hand_paid_refund for its invoice and refund {refund}, or close it with "
            f"close_provider_result if these books never held that payment. It stays in the staged results "
            "until then.")


def test_a_refund_of_a_charge_the_books_hold_no_result_for_is_staged_once_and_recorded_by_hand(
        stage, monkeypatch, tmp_path):
    """Staged once by two checks of the same answer; the card's words; counted apart in the list and the daily
    line; recorded by hand with the owner's invoice; a third check stages nothing and lists nothing."""
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    play(engine, owner, "record_payment",
         {"invoice": number, "amount": "135.00", "method": "check", "account": "1100"}, DAY, monkeypatch)
    provider = _Provider(tmp_path, monkeypatch)

    provider.answers(refunds=[_refund("re_own_31", START + 60, "ch_own_31")])
    first = _check(engine, owner)
    assert first["data"]["staged"] == 1, first
    assert first["data"]["findings"] == [{"kind": "refund", "invoice": None, "amount": "135.00",
                                          "currency": "USD"}]
    assert "refund re_own_31 135.00 USD" in first["text"], first["text"]
    row = _staged_row(engine, "re_own_31")
    assert (row["state"], row["invoice_number"], row["charge_id"]) == ("staged", None, "ch_own_31")

    provider.answers(refunds=[_refund("re_own_31", START + 60, "ch_own_31")],
                     cursors={"refunds": START + 60})
    second = _check(engine, owner)
    assert second["data"]["staged"] == 0, second
    assert second["data"]["seen"]["refunds"] == 1

    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["text"] == _words("re_own_31"), refused

    listed = _listed_results(engine, owner)
    assert listed["data"]["count"] == 0, listed
    assert [(r["kind"], r["invoice"], r["amount"]) for r in listed["data"]["results"]] == [
        ("refund", None, "135.00")]
    assert listed["text"] == ("1 staged payment result (0 to post, 1 refund to record by hand): "
                              "refund re_own_31 135.00 USD."), listed["text"]
    assert _due(engine) == {"count": 1, "summary": "1 refund to record by hand."}

    card, posted = play(engine, owner, _hand.NAME, {"invoice": number, "refund": "re_own_31"}, DAY, monkeypatch)
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "135.00", None),
                                            ("1200", "debit", "135.00", "Hooli")]
    row = _staged_row(engine, "re_own_31")
    assert row["state"] == "posted", row

    provider.answers(refunds=[_refund("re_own_31", START + 60, "ch_own_31")],
                     cursors={"refunds": START + 60})
    third = _check(engine, owner)
    assert third["data"]["staged"] == 0, third
    assert _listed_results(engine, owner)["data"]["results"] == []
    assert _due(engine) == {"count": 0, "summary": "No payment results to post."}


def test_a_refund_these_books_never_held_is_closed_and_never_staged_again(stage, monkeypatch, tmp_path):
    """The close: a card that posts nothing and sets the row closed; it refuses a refund that is not its kind."""
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", "135.00", state="made")
    provider = _Provider(tmp_path, monkeypatch)

    provider.answers(sessions=[_session("cs_own_41", START + 60, number, "ch_own_41")],
                     refunds=[_refund("re_own_41", START + 120, "ch_own_41"),
                              _refund("re_own_42", START + 180, "ch_own_42", amount=2500)])
    first = _check(engine, owner)
    assert first["data"]["staged"] == 3, first
    assert _due(engine) == {"count": 3,
                            "summary": "2 payment results to post, 1 refund to record by hand."}

    refused = door.act(engine, CLOSE, {"refund": "re_own_41"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "refund_has_payment", refused
    assert "post_provider_results" in refused["text"], refused
    unknown = door.act(engine, CLOSE, {"refund": "re_own_99"}, owner)
    assert unknown["kind"] == "refusal", unknown
    assert unknown["code"] == "no_staged_refund", unknown

    card = door.act(engine, CLOSE, {"refund": " re_own_42 "}, owner)
    assert card["kind"] == "card", card
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}], card
    text = " ".join(row["value"] for row in card["rows"])
    assert "re_own_42" in text and "25.00" in text and "ch_own_42" in text, card["rows"]
    closed = door.approve(engine, card["card_id"], card["digest"], owner)
    assert closed["kind"] == "posted", closed
    assert closed["ledger"] == [], closed
    assert closed["data"] == {"refund": "re_own_42", "amount": "25.00", "currency": "USD", "state": "closed"}
    row = _staged_row(engine, "re_own_42")
    assert (row["state"], row["posted_ref"]) == ("closed", None), row
    assert _due(engine) == {"count": 2, "summary": "2 payment results to post."}

    again = door.act(engine, CLOSE, {"refund": "re_own_42"}, owner)
    assert again["kind"] == "refusal", again
    assert again["code"] == "no_staged_refund", again

    provider.answers(refunds=[_refund("re_own_41", START + 120, "ch_own_41"),
                              _refund("re_own_42", START + 180, "ch_own_42", amount=2500)],
                     cursors={"checkout-sessions": START + 60, "refunds": START + 180})
    later = _check(engine, owner)
    assert later["data"]["staged"] == 0, later
    assert _staged_row(engine, "re_own_42")["state"] == "closed"
    card, _ = post_results(engine, owner)
    assert not any("re_own_42" in row["value"] for row in card["rows"]), card["rows"]


def test_a_charge_paid_and_refunded_between_two_checks_posts_on_the_next_card(stage, monkeypatch, tmp_path):
    """The refund of a charge first seen in the same check: staged with its paid result's invoice, it waits on the
    card that posts the payment and posts on the next."""
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", "135.00", state="made")
    provider = _Provider(tmp_path, monkeypatch)

    provider.answers(sessions=[_session("cs_own_32", START + 60, number, "ch_own_32")],
                     refunds=[_refund("re_own_32", START + 120, "ch_own_32")])
    out = _check(engine, owner)
    assert out["data"]["staged"] == 2, out
    assert [(f["kind"], f["invoice"]) for f in out["data"]["findings"]] == [("paid", number), ("refund", number)]
    refund = _staged_row(engine, "re_own_32")
    assert (refund["invoice_number"], refund["charge_id"]) == (number, "ch_own_32")

    card, posted = post_results(engine, owner)
    assert f"{number}: waits for its payment." in [row["value"] for row in card["rows"]
                                                   if row["label"] == "Refund"], card["rows"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert ("1195", "debit", "135.00", None) in ledger_lines(posted)
    assert finding_row(engine, refund["id"])["state"] == "staged"

    _, posted = post_results(engine, owner)
    assert sorted(ledger_lines(posted)) == [("1195", "credit", "135.00", None),
                                            ("1200", "debit", "135.00", "Hooli")]
    assert finding_row(engine, refund["id"])["state"] == "posted"
