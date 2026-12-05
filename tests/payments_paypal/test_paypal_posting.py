"""A PayPal link paid and posted, through the door: the link, the check that reads the invoice and its fee, and
the results card that posts the payment to PayPal's clearing account and the fee out of it."""
from __future__ import annotations

import pytest

from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY

import paypal_support as ps
from paypal_support import replies  # noqa: F401  (fixture)


@pytest.fixture
def cards():
    for action in ("set_up_payments", "make_pay_link", "check_payments", "post_provider_results"):
        if action not in REGISTRY.contracts:
            pytest.skip(f"{action} is not registered in this tree")


def _read(engine, action, fields):
    out = door.act(engine, action, fields, door.person(engine))
    assert out["kind"] == "read", out
    return out


def test_paypal_link_paid_posts_to_paypal_clearing_and_its_fee(engine, replies, cards):
    ps.post(engine, "set_up_payments", {})
    number = ps.make_invoice(engine)
    replies.write(f"POST-v2-invoicing-invoices-{number}-n1.json", ps.created(number, "INV2-OWN-0201"))
    replies.write("POST-v2-invoicing-invoices-INV2-OWN-0201-send-n1.json", ps.sent("INV2-OWN-0201"))
    made = ps.post(engine, "make_pay_link", {"invoice": number, "provider": "paypal"})
    assert made["data"]["state"] == "made"
    assert made["data"]["url"] == "https://www.paypal.com/invoice/p/#INV2-OWN-0201"

    replies.write("GET-v2-invoicing-invoices-INV2-OWN-0201-n1.json",
                  ps.invoice(number, "INV2-OWN-0201", "PAID", paid="56.00", payment_id="8REOWN0000000201"))
    replies.write("GET-v1-reporting-transactions-txn-8REOWN0000000201-n1.json",
                  ps.transactions("8REOWN0000000201", "-1.93"))
    checked = _read(engine, "check_payments", {"provider": "paypal"})["data"]
    assert checked["staged"] == 1
    assert [{k: f[k] for k in ("kind", "invoice", "amount", "currency")} for f in checked["findings"]] == [
        {"kind": "paid", "invoice": number, "amount": "56.00", "currency": "USD"}]
    assert checked["balance"] == {}
    assert checked["seen"] == {"invoices": 1, "transaction_searches": 1}

    posted = ps.post(engine, "post_provider_results", {})
    assert posted["data"]["posted"] == 1

    clearing = _read(engine, "list_transactions", {"account": "1196"})["data"]
    assert (clearing["opening"], clearing["closing"], clearing["count"]) == ("0.00", "54.07", 2)
    fees = _read(engine, "list_transactions", {"account": "6310"})["data"]
    assert fees["closing"] == "1.93"

    again = _read(engine, "check_payments", {"provider": "paypal"})["data"]
    assert again["staged"] == 0
