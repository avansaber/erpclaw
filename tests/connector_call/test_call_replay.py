"""Recorded replies play in call order; the count survives a server restart."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, delete, text

import call_helpers as th

from erpclaw_core import db, outside
from erpclaw_core.common import Refusal
from erpclaw_core.connector_call import call
from erpclaw_core.db import DEMO_MARK, EVAL_MARK, data_root, owner

STRIPE = "api.stripe.example"
PAYPAL = "api-m.paypal.example"
BRIDGE = "bridge.simplefin.example"

SESSIONS = {"object": "list", "url": "/v1/checkout/sessions", "has_more": False,
            "data": [{"id": "cs_probe_1", "object": "checkout.session", "amount_total": 13500,
                      "created": 1794700860, "currency": "usd", "payment_status": "paid"}]}
BALANCE = {"object": "balance", "available": [{"amount": 33409, "currency": "usd"}], "pending": []}
LINKS = {"object": "list", "url": "/v1/payment_links", "has_more": False,
         "data": [{"id": "plink_probe_1", "object": "payment_link", "active": True,
                   "url": "https://buy.stripe.example/test_1"}]}
INVOICE = {"id": "INV2-PROBE-1", "status": "PAID",
           "detail": {"invoice_number": "INV-2026-00002", "currency_code": "USD"},
           "amount": {"currency_code": "USD", "value": "90.00"}}
SEARCH = {"transaction_details": [{"transaction_info": {
    "transaction_id": "8REPROBE12345678",
    "transaction_amount": {"currency_code": "USD", "value": "90.00"}}}]}
MADE_LINK = {"id": "plink_probe_9", "object": "payment_link", "active": True,
             "url": "https://buy.stripe.example/test_9"}


def _accounts(balance):
    return {"errlist": [], "accounts": [
        {"id": "ACT-1", "name": "Checking", "currency": "USD", "balance": balance, "transactions": [
            {"id": "TXN-1", "posted": 1793880000, "amount": "10.00", "description": "Deposit one"}]}]}


@pytest.fixture
def replay_dir(monkeypatch, tmp_path):
    folder = tmp_path / "replay"
    folder.mkdir()
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(folder))
    return folder


@pytest.fixture
def stripe(monkeypatch):
    th.register(monkeypatch, th.connector("payprobe", [STRIPE], ["stripe_key"], "Probe payments"))
    return "payprobe"


def _marked_call(engine, func):
    with engine.connect() as conn:
        with outside.for_books(conn):
            return func()


def test_sessions_cursor_counts_without_tag(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-checkout-sessions-gte-1794700800-n1.json", SESSIONS)
    th.write_reply(replay_dir, STRIPE, "GET-v1-checkout-sessions-gte-1794701040-n2.json", SESSIONS)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    first = _marked_call(engine, lambda: call(
        stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/checkout/sessions?created%5Bgte%5D=1794700800",
        replay_tag="gte-1794700800"))
    assert first.status == 200
    assert first.data["data"][0]["amount_total"] == Decimal("13500")
    assert first.host == STRIPE
    assert isinstance(first.fetched_at, datetime) and first.fetched_at.tzinfo == timezone.utc
    second = _marked_call(engine, lambda: call(
        stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/checkout/sessions?created%5Bgte%5D=1794701040",
        replay_tag="gte-1794701040"))
    assert second.data["data"][0]["id"] == "cs_probe_1"
    assert calls == []


def test_balance_tagged(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-asof-1794700800-n1.json", BALANCE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(
        stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance", replay_tag="asof-1794700800"))
    assert answer.data["available"][0]["amount"] == Decimal("33409")
    assert calls == []


def test_payment_links_without_tag(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-payment-links-n1.json", LINKS)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/payment_links"))
    assert answer.data["data"][0]["id"] == "plink_probe_1"
    assert calls == []


def test_post_missing_then_present(stripe, engine, replay_dir, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with pytest.raises(Refusal) as got:
        _marked_call(engine, lambda: call(stripe, "stripe_key", "POST", f"https://{STRIPE}/v1/payment_links",
                                          form=[("active", "true")]))
    assert got.value.code == "outside_no_answer"
    assert "may have reached it" in got.value.message
    th.write_reply(replay_dir, STRIPE, "POST-v1-payment-links-n2.json", MADE_LINK)
    answer = _marked_call(engine, lambda: call(stripe, "stripe_key", "POST", f"https://{STRIPE}/v1/payment_links",
                                              form=[("active", "true")]))
    assert answer.status == 200
    assert answer.data["id"] == "plink_probe_9"
    assert calls == []


def test_paypal_invoice_without_tag(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("payprobe", [PAYPAL], ["client_id_key"], "Probe wallet"))
    th.write_reply(replay_dir, PAYPAL, "GET-v2-invoicing-invoices-INV2-PROBE-1-n1.json", INVOICE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(
        "payprobe", "client_id_key", "GET", f"https://{PAYPAL}/v2/invoicing/invoices/INV2-PROBE-1"))
    assert answer.data["status"] == "PAID"
    assert calls == []


def test_paypal_search_tagged(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("payprobe", [PAYPAL], ["client_id_key"], "Probe wallet"))
    th.write_reply(replay_dir, PAYPAL, "GET-v1-reporting-transactions-txn-8REPROBE12345678-n1.json", SEARCH)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(
        "payprobe", "client_id_key", "GET", f"https://{PAYPAL}/v1/reporting/transactions",
        params={"transaction_id": "8REPROBE12345678"}, replay_tag="txn-8REPROBE12345678"))
    assert answer.data["transaction_details"][0]["transaction_info"]["transaction_id"] == "8REPROBE12345678"
    assert calls == []


def test_address_five_calls_with_restart_before_fifth(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE], ["access_key"], "Probe feeds"))
    for number in range(1, 6):
        th.write_reply(replay_dir, BRIDGE, f"GET-accounts-bridge-112-n{number}.json",
                       _accounts(f"120{number}.00"))
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))

    def fetch():
        return call("bankprobe", "access_key", "GET", "accounts", auth="address",
                    params={"start-date": 1794700800}, replay_tag="bridge-112")

    with engine.connect() as conn:
        with outside.for_books(conn):
            for number in range(1, 5):
                assert fetch().data["accounts"][0]["balance"] == f"120{number}.00"
    th.clear_tokens()  # the restart clears the process state; the count file stays
    with engine.connect() as conn:
        with outside.for_books(conn):
            assert fetch().data["accounts"][0]["balance"] == "1205.00"
    assert calls == []


def test_two_books_count_apart(stripe, engine, other_database, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-asof-1794700800-n1.json", BALANCE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))

    def fetch():
        return call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance", replay_tag="asof-1794700800")

    first = _marked_call(engine, fetch)
    assert first.data["object"] == "balance"
    second_engine = create_engine(other_database)
    try:
        db.owner.create(second_engine)
        db.mark_demo(second_engine)
        with second_engine.connect() as conn:
            with outside.for_books(conn):
                second = fetch()
    finally:
        second_engine.dispose()
    assert second.data["object"] == "balance"
    assert calls == []


def test_no_key_needed_in_replay(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-asof-1794700800-n1.json", BALANCE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(
        stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance", replay_tag="asof-1794700800"))
    assert answer.status == 200
    with pytest.raises(ValueError):
        _marked_call(engine, lambda: call(stripe, "missing_key", "GET", f"https://{STRIPE}/v1/balance"))
    assert calls == []


def test_token_step_plays_nothing(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("payprobe", [PAYPAL], ["probe_client_id", "probe_client_secret"],
                                          "Probe wallet"))
    th.write_reply(replay_dir, PAYPAL, "GET-v2-invoicing-invoices-INV2-PROBE-1-n1.json", INVOICE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call(
        "payprobe", "probe_client_id", "GET", f"https://{PAYPAL}/v2/invoicing/invoices/INV2-PROBE-1",
        auth="token", token_path="/v1/oauth/token"))
    assert answer.data["status"] == "PAID"
    assert calls == []


def test_unmarked_books_call_the_transport(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-asof-1794700800-n1.json", BALANCE)
    th.plant_keys(monkeypatch, {(stripe, "stripe_key"): th.made_up("bearer")})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with engine.begin() as conn:
        conn.execute(delete(owner).where(owner.c.mark.in_((DEMO_MARK, EVAL_MARK))))
    answer = _marked_call(engine, lambda: call(
        stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance", replay_tag="asof-1794700800"))
    assert answer.data == {"src": "net"}
    assert len(calls) == 1


def test_switch_without_for_books_raises(stripe, replay_dir, monkeypatch):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with pytest.raises(RuntimeError) as got:
        call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance")
    assert "outside.for_books(ctx.conn)" in str(got.value)
    assert calls == []


def test_address_without_folder_refuses(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE], ["access_key"], "Probe feeds"))
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with pytest.raises(Refusal) as got:
        _marked_call(engine, lambda: call("bankprobe", "access_key", "GET", "accounts", auth="address"))
    assert got.value.code == "outside_unavailable"
    assert BRIDGE in got.value.message
    assert calls == []


def test_address_with_two_folders_rejected(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE, "beta-bridge.simplefin.example"], ["access_key"],
                                          "Probe feeds"))
    (replay_dir / BRIDGE).mkdir()
    (replay_dir / "beta-bridge.simplefin.example").mkdir()
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    with pytest.raises(ValueError):
        _marked_call(engine, lambda: call("bankprobe", "access_key", "GET", "accounts", auth="address"))
    assert calls == []


def test_address_with_key_uses_its_host(engine, replay_dir, monkeypatch):
    th.register(monkeypatch, th.connector("bankprobe", [BRIDGE, "beta-bridge.simplefin.example"], ["access_key"],
                                          "Probe feeds"))
    th.plant_keys(monkeypatch, {("bankprobe", "access_key"): th.access_url(BRIDGE, "user", "pw", "/simplefin")})
    th.write_reply(replay_dir, BRIDGE, "GET-accounts-feed-1-n1.json", _accounts("999.00"))
    (replay_dir / "beta-bridge.simplefin.example").mkdir()
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    answer = _marked_call(engine, lambda: call("bankprobe", "access_key", "GET", "accounts", auth="address",
                                              replay_tag="feed-1"))
    assert answer.host == BRIDGE
    assert answer.data["accounts"][0]["balance"] == "999.00"
    assert calls == []


@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
def test_missing_file_refuses(stripe, engine, replay_dir, monkeypatch, method, code):
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    kwargs = {"form": [("a", "1")]} if method == "POST" else {}
    with pytest.raises(Refusal) as got:
        _marked_call(engine, lambda: call(stripe, "stripe_key", method, f"https://{STRIPE}/v1/balance", **kwargs))
    assert got.value.code == code
    assert STRIPE in got.value.message
    assert calls == []


@pytest.mark.parametrize("method,code", [("GET", "outside_unavailable"), ("POST", "outside_no_answer")])
def test_broken_file_reads_as_missing(stripe, engine, replay_dir, monkeypatch, method, code):
    name = f"{method}-v1-balance-n1.json"
    th.write_reply(replay_dir, STRIPE, name, "not json{{{")
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    kwargs = {"form": [("a", "1")]} if method == "POST" else {}
    with pytest.raises(Refusal) as got:
        _marked_call(engine, lambda: call(stripe, "stripe_key", method, f"https://{STRIPE}/v1/balance", **kwargs))
    assert got.value.code == code
    assert calls == []


def test_shapes_count_apart(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-a-n1.json", {"which": "a"})
    th.write_reply(replay_dir, STRIPE, "GET-v1-b-n1.json", {"which": "b"})
    th.write_reply(replay_dir, STRIPE, "POST-v1-a-n1.json", {"which": "post-a"})
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    first = _marked_call(engine, lambda: call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/a?x=1"))
    other = _marked_call(engine, lambda: call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/b?x=2"))
    posted = _marked_call(engine, lambda: call(stripe, "stripe_key", "POST", f"https://{STRIPE}/v1/a"))
    assert (first.data["which"], other.data["which"], posted.data["which"]) == ("a", "b", "post-a")
    assert calls == []


def test_unwritable_count_folder_refuses(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n1.json", BALANCE)
    calls = th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    data_root().mkdir(parents=True, exist_ok=True)
    (data_root() / "outside-replay").write_text("not a folder", encoding="utf-8")
    with pytest.raises(Refusal) as got:
        _marked_call(engine, lambda: call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance"))
    assert got.value.code == "outside_unavailable"
    assert calls == []


def test_old_count_files_are_removed(stripe, engine, replay_dir, monkeypatch):
    th.write_reply(replay_dir, STRIPE, "GET-v1-balance-n1.json", BALANCE)
    th.fake_transport(monkeypatch, lambda req: (200, b'{"src": "net"}'))
    folder = data_root() / "outside-replay"
    folder.mkdir(parents=True, exist_ok=True)
    stale = folder / "424242.json"
    stale.write_text("{}", encoding="utf-8")
    old = time.time() - 90000
    os.utime(stale, (old, old))
    with engine.connect() as conn:
        oid = conn.execute(text("SELECT oid FROM pg_database WHERE datname = current_database()")).scalar()
    _marked_call(engine, lambda: call(stripe, "stripe_key", "GET", f"https://{STRIPE}/v1/balance"))
    assert not stale.exists()
    assert (folder / f"{oid}.json").exists()
