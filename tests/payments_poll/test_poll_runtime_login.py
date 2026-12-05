"""The check on the runtime login: each row it inserts or changes stays
within the payments tables' runtime rights.
"""
from __future__ import annotations

import pytest

from erpclaw_core.db import make_engine

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, dispute, ensure_on,
                                   get_findings, get_links, get_states, link, listed, owner,
                                   plant_finding, plant_link, plant_setting, session, write_replies)

OFF_INVOICE = "INV-2026-00006"
DISPUTED = "INV-2026-00009"


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def _run(runtime_login) -> dict:
    runtime = make_engine(runtime_login)
    try:
        return check(runtime, owner(runtime), {"provider": "stripe"})
    finally:
        runtime.dispose()


def test_check_writes_within_the_runtime_rights(books, runtime_login, monkeypatch, tmp_path):
    plant_setting(books, "stripe", clearing="1100")
    plant_link(books, invoice=INVOICE)
    plant_link(books, invoice=OFF_INVOICE, state="off", provider_link_id="plink_6")
    plant_finding(books, object_id="cs_9", charge_id="ch_9", invoice=DISPUTED)
    plant_finding(books, kind="dispute_opened", object_id="du_9", charge_id="ch_9", invoice=DISPUTED)
    plant_finding(books, kind="dispute_opened", object_id="du_8", charge_id="ch_9", invoice=DISPUTED)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_5", INVOICE),
                                           link("plink_6", OFF_INVOICE, active=False)]),
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed([session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed(
            [dispute("du_9", start + 120, "ch_9", status="lost", fee=1500)]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((13078, "usd")),
        f"GET-v1-checkout-sessions-gte-{start + 60}-n2": listed([]),
        f"GET-v1-refunds-gte-{start}-n2": listed([]),
        f"GET-v1-disputes-gte-{start + 120}-n2": listed(
            [dispute("du_8", start + 180, "ch_9", status="won")]),
        f"GET-v1-payouts-gte-{start}-n2": listed([]),
        f"GET-v1-balance-asof-{start}-n2": balance_page((13078, "usd")),
    })

    first = _run(runtime_login)
    assert first["kind"] == "read", first
    assert first["data"]["staged"] == 2, first
    assert first["data"]["clearing"]["USD"]["provider"] == "130.78"
    links = {row["invoice_number"]: row for row in get_links(books)}
    assert (links[INVOICE]["state"], links[INVOICE]["provider_link_id"]) == ("paid", "plink_5")
    assert links[INVOICE]["url"] == f"https://buy.stripe.com/test_{INVOICE}"
    assert (links[OFF_INVOICE]["state"], links[OFF_INVOICE]["off_confirmed"]) == ("off", True)
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert (rows["du_9"]["kind"], rows["du_9"]["state"]) == ("dispute_lost", "staged")
    assert rows["cs_1"]["link_id"] == links[INVOICE]["id"]
    saved = get_states(books)
    assert saved["balance"]["balance_json"] == '{"USD": "130.78"}'

    second = _run(runtime_login)
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0, second
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["du_8"]["state"] == "closed"
    again = get_states(books)
    assert again["disputes"]["cursor"] == str(start + 180)
    assert again["balance"]["balance_json"] == '{"USD": "130.78"}'
