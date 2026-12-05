"""Staging findings: paid, refund, disputes and payouts, and what a
second check stages.
"""
from __future__ import annotations

import pytest

from payments_poll_support import (INVOICE, TODAY, balance_page, check, day_start, dispute, ensure_on,
                     get_findings, get_links, link, listed, owner, payout, plant_finding,
                     plant_link, refund, session, write_replies)


@pytest.fixture
def books(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    ensure_on(engine)
    return engine


def _empty(tag: str, num: int, start: int) -> dict:
    return {
        f"GET-v1-checkout-sessions-gte-{tag}-n{num}": listed([]),
        f"GET-v1-refunds-gte-{tag}-n{num}": listed([]),
        f"GET-v1-disputes-gte-{tag}-n{num}": listed([]),
        f"GET-v1-payouts-gte-{tag}-n{num}": listed([]),
        f"GET-v1-balance-asof-{start}-n{num}": balance_page((0, "usd")),
    }


def test_paid_session_stages_one_finding_and_pays_its_link(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        "GET-v1-payment-links-n1": listed([link("plink_1", INVOICE)]),
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed([]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((13078, "usd")),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 1
    assert out["data"]["findings"] == [
        {"kind": "paid", "invoice": INVOICE, "amount": "135.00", "currency": "USD"}]
    assert out["data"]["balance"] == {"USD": "130.78"}
    assert out["data"]["seen"] == {"sessions": 1, "refunds": 0, "disputes": 0, "payouts": 0}
    assert out["amounts"] == [
        {"what": "value", "of": INVOICE, "value": "135.00", "currency": "USD"}]
    assert "135.00" in out["text"]
    (row,) = get_links(books)
    assert row["state"] == "paid"
    (found,) = get_findings(books)
    assert (found["kind"], found["object_id"], found["charge_id"]) == ("paid", "cs_1", "ch_1")
    assert found["invoice_number"] == INVOICE
    assert found["link_id"] == row["id"]
    assert found["state"] == "staged"


def test_second_check_stages_nothing_new(books, monkeypatch, tmp_path):
    made = plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
                      url=f"https://buy.stripe.com/test_{INVOICE}")
    assert made
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        **{k: v for k, v in _empty(start, 1, start).items() if "sessions" not in k},
        f"GET-v1-checkout-sessions-gte-{start + 60}-n2": listed([]),
        **{k.replace("-n1", "-n2"): v for k, v in _empty(start, 1, start).items()
           if "sessions" not in k and "balance" not in k},
        f"GET-v1-balance-asof-{start}-n2": balance_page((13078, "usd")),
    })
    first = check(books, owner(books), {"provider": "stripe"})
    assert first["data"]["staged"] == 1, first
    second = check(books, owner(books), {"provider": "stripe"})
    assert second["kind"] == "read", second
    assert second["data"]["staged"] == 0
    assert second["data"]["findings"] == []
    assert len(get_findings(books)) == 1


def test_paid_on_off_link_stays_off(books, monkeypatch, tmp_path):
    ident = plant_link(books, invoice=INVOICE, state="off", off_confirmed=True)
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        **{k: v for k, v in _empty(start, 1, start).items() if "sessions" not in k},
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["data"]["staged"] == 1, out
    (row,) = get_links(books)
    assert row["state"] == "off"
    (found,) = get_findings(books)
    assert found["link_id"] == ident


def test_refund_takes_its_invoice_from_the_paid_finding(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE, charge="ch_9")]),
        **{k: v for k, v in _empty(start, 1, start).items() if "sessions" not in k},
        f"GET-v1-checkout-sessions-gte-{start + 60}-n2": listed([]),
        f"GET-v1-refunds-gte-{start}-n2": listed([refund("re_1", start + 120, "ch_9")]),
        f"GET-v1-disputes-gte-{start}-n2": listed([]),
        f"GET-v1-payouts-gte-{start}-n2": listed([]),
        f"GET-v1-balance-asof-{start}-n2": balance_page((13078, "usd")),
    })
    first = check(books, owner(books), {"provider": "stripe"})
    assert first["data"]["staged"] == 1, first
    second = check(books, owner(books), {"provider": "stripe"})
    assert second["data"]["staged"] == 1, second
    assert second["data"]["findings"] == [
        {"kind": "refund", "invoice": INVOICE, "amount": "135.00", "currency": "USD"}]
    rows = {row["kind"]: row for row in get_findings(books)}
    assert rows["refund"]["invoice_number"] == INVOICE
    assert rows["refund"]["link_id"] == rows["paid"]["link_id"]


def test_dispute_opened_lost_won(books, monkeypatch, tmp_path):
    plant_finding(books, object_id="cs_1", charge_id="ch_1")
    plant_finding(books, object_id="cs_2", charge_id="ch_2")
    plant_finding(books, object_id="cs_3", charge_id="ch_3")
    plant_finding(books, kind="dispute_opened", object_id="du_3", charge_id="ch_3")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        **{k: v for k, v in _empty(start, 1, start).items() if "disputes" not in k},
        f"GET-v1-disputes-gte-{start}-n1": listed(
            [dispute("du_1", start + 300, "ch_1")]),
        **{k.replace("-n1", "-n2"): v for k, v in _empty(start, 1, start).items()
           if "disputes" not in k},
        f"GET-v1-disputes-gte-{start + 300}-n2": listed(
            [dispute("du_1", start + 400, "ch_1", status="lost", fee=1500)]),
        **{k.replace("-n1", "-n3"): v for k, v in _empty(start, 1, start).items()
           if "disputes" not in k},
        f"GET-v1-disputes-gte-{start + 400}-n3": listed(
            [dispute("du_2", start + 500, "ch_2", status="won"),
             dispute("du_3", start + 510, "ch_3", status="won")]),
    })
    who = owner(books)
    first = check(books, who, {"provider": "stripe"})
    assert first["data"]["staged"] == 1, first
    assert first["data"]["findings"] == [
        {"kind": "dispute_opened", "invoice": INVOICE, "amount": "120.00", "currency": "USD"}]
    second = check(books, who, {"provider": "stripe"})
    assert second["data"]["staged"] == 1, second
    assert second["data"]["findings"] == [
        {"kind": "dispute_lost", "invoice": INVOICE, "amount": "120.00", "currency": "USD"}]
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["du_1"]["kind"] == "dispute_lost"
    assert rows["du_1"]["state"] == "staged"
    assert str(rows["du_1"]["fee"]) == "15.00"
    third = check(books, who, {"provider": "stripe"})
    assert third["kind"] == "read", third
    assert third["data"]["staged"] == 0
    rows = {row["object_id"]: row for row in get_findings(books)}
    assert rows["du_3"]["state"] == "closed"
    assert "du_2" not in rows


def test_dispute_of_this_run_charge_is_found_next_run(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE, charge="ch_9")]),
        f"GET-v1-refunds-gte-{start}-n1": listed([]),
        f"GET-v1-disputes-gte-{start}-n1": listed(
            [dispute("du_9", start + 300, "ch_9")]),
        f"GET-v1-payouts-gte-{start}-n1": listed([]),
        f"GET-v1-balance-asof-{start}-n1": balance_page((0, "usd")),
        f"GET-v1-checkout-sessions-gte-{start + 60}-n2": listed([]),
        f"GET-v1-refunds-gte-{start}-n2": listed([]),
        f"GET-v1-disputes-gte-{start + 300}-n2": listed(
            [dispute("du_9", start + 300, "ch_9")]),
        f"GET-v1-payouts-gte-{start}-n2": listed([]),
        f"GET-v1-balance-asof-{start}-n2": balance_page((0, "usd")),
    })
    who = owner(books)
    first = check(books, who, {"provider": "stripe"})
    assert first["data"]["staged"] == 1, first
    assert first["data"]["findings"][0]["kind"] == "paid"
    second = check(books, who, {"provider": "stripe"})
    assert second["data"]["staged"] == 1, second
    assert second["data"]["findings"][0]["kind"] == "dispute_opened"


def test_payout_stages_without_an_invoice(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    arrival = start + 7 * 86400
    write_replies(tmp_path, monkeypatch, {
        **{k: v for k, v in _empty(start, 1, start).items() if "payouts" not in k},
        f"GET-v1-payouts-gte-{start}-n1": listed(
            [payout("po_1", start + 120, 36061, arrival)]),
    })
    out = check(books, owner(books), {"provider": "stripe"})
    assert out["data"]["staged"] == 1, out
    assert out["data"]["findings"] == [
        {"kind": "payout", "invoice": None, "amount": "360.61", "currency": "USD"}]
    assert out["amounts"] == [
        {"what": "payout", "of": "2026-11-22", "value": "360.61", "currency": "USD"}]
    (found,) = get_findings(books)
    assert found["invoice_number"] is None
    assert found["arrival_on"].isoformat() == "2026-11-22"


def test_check_without_a_provider_names_each_provider(books, monkeypatch, tmp_path):
    plant_link(books, invoice=INVOICE, state="made", provider_link_id="plink_1",
               url=f"https://buy.stripe.com/test_{INVOICE}")
    start = day_start()
    write_replies(tmp_path, monkeypatch, {
        f"GET-v1-checkout-sessions-gte-{start}-n1": listed(
            [session("cs_1", start + 60, INVOICE)]),
        **{k: v for k, v in _empty(start, 1, start).items() if "sessions" not in k},
    })
    out = check(books, owner(books), {})
    assert out["kind"] == "read", out
    assert out["data"]["staged"] == 1
    assert [entry["provider"] for entry in out["data"]["providers"]] == ["stripe"]
    assert out["data"]["providers"][0]["findings"] == [
        {"kind": "paid", "invoice": INVOICE, "amount": "135.00", "currency": "USD"}]
