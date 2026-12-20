"""At the upgrade, a Stripe result staged at the old scale in TWD, ISK, UGX or MGA is closed with words, never posted.

Before the currency fix, Stripe's minor units were read at the books' places: 1200 TWD (Stripe's 120000) was staged
as 120000 TWD, and 10 MGA (Stripe's 10) as 0.10 MGA, a factor of 100 either way; ISK and UGX the same as TWD. The
upgrade finds each Stripe row in those currencies that is staged and not posted, closes it, and holds it with words
(the held rows of the payments check): the results card, the list and the daily line show it until the owner checks
the payment, records it by hand and closes the row. A row already posted stays as it is (the changelog asks for a
check of those). A row in another currency, and a PayPal row, which PayPal gives in decimal text, stay staged.

The rows are planted as the old code staged them, the payments branch is put back before the fix, and the upgrade's
migration runs; then everything else goes through the door on the demo books.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text

from erpclaw_core import door, migrate
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_payments import staged as _staged
from erpclaw_payments import tables as t

from results_support import finding_row, plant_finding, plant_link, play

TODAY = "2026-11-15"
CLOSE = "close_provider_result"
POST = "post_provider_results"


@pytest.fixture
def books(engine, monkeypatch):
    """The demo books on a fixed day, payments switched on and set up for Stripe."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    person = door.person(engine)
    card = door.act(engine, "switch_on_plugin", {"plugin": "payments"}, person)
    if card["kind"] == "card":
        assert door.approve(engine, card["card_id"], card["digest"], person)["kind"] == "posted"
    play(engine, person, "set_up_payments", {}, TODAY, monkeypatch)
    return engine, person


def _upgrade(engine) -> None:
    """The payments branch back at its base (books from before the fix), then the upgrade's migration run."""
    with engine.begin() as conn:
        assert conn.execute(text("UPDATE alembic_version SET version_num = 'payments_0001' "
                                 "WHERE version_num LIKE 'payments\\_%'")).rowcount == 1
        migrate.upgrade_plugin(conn, "payments")
    with engine.connect() as conn:
        head = migrate.branch_scripts(REGISTRY.plugins["payments"].migrations)[0].revision
        assert sorted(v for v in migrate.applied_revisions(conn) if v.startswith("payments_")) == [head]


def _due(engine) -> dict:
    with engine.connect() as conn:
        return _staged.due_work_fn(company_ctx(conn), _staged.DueWorkIn())


def _words(what: str, object_id: str, currency: str) -> str:
    return (f"Stripe {what} {object_id} was staged before the currency fix, at the wrong scale for {currency}, so it "
            f"never posts: read again after the currency fix; check this payment in Stripe. Record the {what} by "
            f"hand, then close this row with {CLOSE} for {object_id}.")


@pytest.mark.postgres_only("migration history")
def test_old_scale_rows_are_closed_with_words_and_never_post(books, monkeypatch):
    """Stripe rows staged at the old scale: a TWD payment with its fee, an ISK refund, a UGX payout, an MGA payment
    and a TWD dispute opened. The upgrade closes each, and holds it with words; a TWD payment already posted, a USD
    payment and a PayPal TWD payment stay as they are. The card shows the held rows and posts only the USD payment;
    the owner closes a held row after checking it."""
    engine, person = books
    _, made = play(engine, person, "create_invoice", {"customer": "Hooli", "items": [{"item": "Copper Wire",
                                                                                     "quantity": "2"}]},
                   TODAY, monkeypatch)
    number = made["data"]["number"]
    usd = plant_finding(engine, "stripe", "paid", "cs_usd_now", "56.00", charge="ch_usd_now", invoice=number,
                        link_id=plant_link(engine, "stripe", number, "Hooli", "56.00", state="paid"), fee="1.92")
    old = {
        "cs_twd_old": plant_finding(engine, "stripe", "paid", "cs_twd_old", "120000", charge="ch_twd_old",
                                    invoice="INV-2026-00090", fee="3600", currency="TWD"),
        "re_isk_old": plant_finding(engine, "stripe", "refund", "re_isk_old", "500", charge="ch_isk_old",
                                    currency="ISK"),
        "po_ugx_old": plant_finding(engine, "stripe", "payout", "po_ugx_old", "2500000", arrival="2026-11-13",
                                    currency="UGX"),
        "cs_mga_old": plant_finding(engine, "stripe", "paid", "cs_mga_old", "0.10", charge="ch_mga_old",
                                    invoice="INV-2026-00091", currency="MGA"),
        "du_twd_old": plant_finding(engine, "stripe", "dispute_opened", "du_twd_old", "120000",
                                    charge="ch_twd_old", invoice="INV-2026-00090", currency="TWD"),
    }
    posted = plant_finding(engine, "stripe", "paid", "cs_twd_posted", "120000", charge="ch_twd_posted",
                           currency="TWD", state="posted", posted_ref="PAY-2026-00077")
    paypal = plant_finding(engine, "paypal", "paid", "pp_twd_now", "1200", invoice="INV-2026-00092",
                           currency="TWD")

    _upgrade(engine)

    for row_id in old.values():
        assert finding_row(engine, row_id)["state"] == "closed"
    assert finding_row(engine, posted)["state"] == "posted"
    assert finding_row(engine, paypal)["state"] == "staged"
    assert finding_row(engine, usd)["state"] == "staged"
    held = [
        {"provider": "stripe", "id": "cs_mga_old", "invoice": "INV-2026-00091",
         "words": _words("payment", "cs_mga_old", "MGA")},
        {"provider": "stripe", "id": "cs_twd_old", "invoice": "INV-2026-00090",
         "words": _words("payment", "cs_twd_old", "TWD")},
        {"provider": "stripe", "id": "du_twd_old", "invoice": "INV-2026-00090",
         "words": _words("dispute", "du_twd_old", "TWD")},
        {"provider": "stripe", "id": "po_ugx_old", "invoice": None, "words": _words("payout", "po_ugx_old", "UGX")},
        {"provider": "stripe", "id": "re_isk_old", "invoice": None, "words": _words("refund", "re_isk_old", "ISK")},
    ]

    listed = door.act(engine, "list_provider_results", {"provider": "stripe"}, person)
    assert listed["kind"] == "read", listed
    assert [row["amount"] for row in listed["data"]["results"]] == ["56.00"], listed
    assert listed["data"]["held"] == held, listed["data"]
    assert "5 need your check" in listed["text"], listed["text"]
    assert _due(engine)["summary"].endswith("5 payment results need your check."), _due(engine)

    card = door.act(engine, POST, {}, person)
    assert card["kind"] == "card", card
    shown = [(row["label"], row["value"]) for row in card["rows"] if row["label"] == "Cannot be taken"]
    assert shown == [("Cannot be taken", f"{row['invoice']}: {row['words']}" if row["invoice"] else row["words"])
                     for row in held], card["rows"]
    done = door.approve(engine, card["card_id"], card["digest"], person)
    assert done["kind"] == "posted", done
    assert finding_row(engine, usd)["state"] == "posted"
    amounts = sorted(line["amount"] for posting in done["ledger"] for line in posting["lines"])
    assert amounts == ["1.92", "1.92", "56.00", "56.00"], done["ledger"]
    for row_id in old.values():
        assert finding_row(engine, row_id)["state"] == "closed"

    close = door.act(engine, CLOSE, {"held": "cs_twd_old"}, person)
    assert close["kind"] == "card", close
    closed = door.approve(engine, close["card_id"], close["digest"], person)
    assert (closed["kind"], closed["ledger"]) == ("posted", []), closed
    after = door.act(engine, "list_provider_results", {"provider": "stripe"}, person)
    assert [row["id"] for row in after["data"]["held"]] == ["cs_mga_old", "du_twd_old", "po_ugx_old",
                                                            "re_isk_old"], after["data"]
    with engine.connect() as conn:
        assert conn.execute(select(t.finding.c.state).where(t.finding.c.object_id == "cs_twd_old")).scalar_one() \
            == "closed"
