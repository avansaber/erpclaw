"""The results card lists its rows in the order the check staged them, on every run.

Through the door on made-up books: the check reads three paid sessions from
recorded replies and stages them at one moment, as one check does. The check,
the list of staged results and the card then show them in one order: each
payment with what it applied and its fee, the books lines, and the postings.
The new rows' ids fall in one run and rise in the other, so a card that
followed the row ids would read differently in the two runs.
"""
from __future__ import annotations

import itertools
import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from erpclaw_core import door

from erpclaw_payments import poll
from erpclaw_payments import tables as t

from results_support import (DAY, add_customer, add_item, books_amounts, figures, ledger_lines,
                             make_invoice, plant_link, post_results, set_up_provider,
                             stage)  # noqa: F401

HOST = "api.stripe.com"
# Each paid session in the order the provider lists it: its id, customer, amount, fee in cents.
SESSIONS = (("cs_first", "Wayne Enterprises", "90.00", 291),
            ("cs_second", "Wayne Enterprises", "240.00", 726),
            ("cs_third", "Hooli", "135.00", 422))
STAGED = ["90.00", "240.00", "135.00"]


def _day_start() -> int:
    return int(datetime.fromisoformat(DAY).replace(tzinfo=timezone.utc).timestamp())


def _session(sid: str, created: int, invoice: str, amount: str, fee: int) -> dict:
    total = int(amount.replace(".", ""))
    return {
        "id": sid, "object": "checkout.session", "amount_total": total, "created": created,
        "currency": "usd", "metadata": {"erpclaw_invoice": invoice},
        "payment_intent": {
            "id": f"pi_{sid}", "object": "payment_intent",
            "charges": {"object": "list", "data": [{
                "id": f"ch_{sid}", "object": "charge",
                "balance_transaction": {"id": f"txn_{sid}", "object": "balance_transaction",
                                        "fee": fee, "net": total - fee}}]}},
        "payment_link": f"plink_{sid}", "payment_status": "paid", "status": "complete",
    }


def _listed(items: list) -> dict:
    return {"object": "list", "data": items, "has_more": False}


def _write_replies(tmp_path, monkeypatch, invoices: list[str]) -> None:
    """The provider's replies to one check: the three paid sessions, in the provider's order, and nothing else."""
    start = _day_start()
    sessions = [_session(sid, start + 60 * (place + 1), invoice, amount, fee)
                for place, ((sid, _, amount, fee), invoice) in enumerate(zip(SESSIONS, invoices))]
    files = {f"GET-v1-checkout-sessions-gte-{start}-n1": _listed(sessions),
             f"GET-v1-refunds-gte-{start}-n1": _listed([]),
             f"GET-v1-disputes-gte-{start}-n1": _listed([]),
             f"GET-v1-payouts-gte-{start}-n1": _listed([]),
             f"GET-v1-balance-asof-{start}-n1": {"object": "balance", "pending": [],
                                                 "available": [{"amount": 0, "currency": "usd"}]}}
    folder = tmp_path / "replay" / HOST
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (folder / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))


def _row_ids(direction: str):
    """The ids the check gives its new rows: rising, or falling so each new row sorts before the last."""
    count = itertools.count(1)

    def made() -> str:
        number = next(count)
        return str(uuid.UUID(int=number if direction == "rising" else (1 << 64) - number))
    return made


def _amounts_by_row_id(engine) -> list[str]:
    with engine.connect() as conn:
        rows = conn.execute(select(t.finding.c.amount).where(t.finding.c.state == "staged")
                            .order_by(t.finding.c.id)).scalars().all()
    return [format(amount, "f") for amount in rows]


@pytest.mark.parametrize("direction", ["falling", "rising"])
def test_card_rows_follow_the_staged_order(stage, monkeypatch, tmp_path, direction):
    engine, owner = stage
    add_customer(engine, owner, "Wayne Enterprises", monkeypatch)
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    invoices = [make_invoice(engine, owner, customer, amount, monkeypatch) for _, customer, amount, _ in SESSIONS]
    set_up_provider(engine, "stripe")
    for (_, customer, amount, _), invoice in zip(SESSIONS, invoices):
        plant_link(engine, "stripe", invoice, customer, amount)
    _write_replies(tmp_path, monkeypatch, invoices)
    monkeypatch.setattr(poll, "new_id", _row_ids(direction))

    checked = door.act(engine, "check_payments", {"provider": "stripe"}, owner)
    assert checked["kind"] == "read", checked
    assert [row["amount"] for row in checked["data"]["findings"]] == STAGED
    by_row_id = _amounts_by_row_id(engine)
    assert by_row_id == (STAGED if direction == "rising" else STAGED[::-1])

    listed = door.act(engine, "list_provider_results", {}, owner)
    assert listed["kind"] == "read", listed
    assert [row["amount"] for row in listed["data"]["results"]] == STAGED
    assert [row["invoice"] for row in listed["data"]["results"]] == invoices

    card, posted = post_results(engine, owner)
    assert figures(card)["Payment"] == STAGED
    assert figures(card)["Applied to"] == ["90.00", "90.00", "240.00", "240.00", "135.00", "135.00"]
    assert figures(card)["Fee"] == ["2.91", "7.26", "4.22"]
    assert books_amounts(card) == ["90.00", "90.00", "2.91", "2.91", "240.00", "240.00", "7.26", "7.26",
                                   "135.00", "135.00", "4.22", "4.22"]
    assert posted["data"] == {"posted": 3, "pending": []}
    assert ledger_lines(posted) == [("1195", "debit", "90.00", None),
                                    ("1200", "credit", "90.00", "Wayne Enterprises"),
                                    ("6310", "debit", "2.91", None),
                                    ("1195", "credit", "2.91", None),
                                    ("1195", "debit", "240.00", None),
                                    ("1200", "credit", "240.00", "Wayne Enterprises"),
                                    ("6310", "debit", "7.26", None),
                                    ("1195", "credit", "7.26", None),
                                    ("1195", "debit", "135.00", None),
                                    ("1200", "credit", "135.00", "Hooli"),
                                    ("6310", "debit", "4.22", None),
                                    ("1195", "credit", "4.22", None)]
