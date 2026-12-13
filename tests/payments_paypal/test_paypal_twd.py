"""PayPal takes and gives amounts as decimal text, so a TWD amount goes out and comes back as the books hold it.

Through the door on the demo books: a TWD invoice of 1,200 gets a PayPal pay link whose line is "1200" TWD; PayPal's
paid invoice of "1200" TWD with a fee of "-43" TWD is staged by the check as 1200 TWD with a fee of 43 TWD.
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_payments import tables as t

import paypal_support as ps
from paypal_support import planted  # noqa: F401  (fixture)


def test_a_twd_amount_round_trips_through_paypal(engine, planted, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    ps.switch_on(engine)
    ps.post(engine, "set_exchange_rate", {"currency": "TWD", "rate": "0.031", "date": "2025-01-01"})
    number = ps.post(engine, "create_invoice", {
        "customer": "Hooli", "currency": "TWD",
        "items": [{"item": "Copper Wire", "quantity": "1", "rate": "1200"}]})["data"]["number"]
    planted.answers((201, ps.created(number, "INV2-OWN-TWD1", currency="TWD", value="1200")),
                    (200, ps.sent("INV2-OWN-TWD1")))
    done = ps.post(engine, "make_pay_link", {"invoice": number, "provider": "paypal"})
    assert done["data"]["state"] == "made", done
    create_call = planted.data_calls()[0]
    assert ps.body_of(create_call)["items"][0]["unit_amount"] == {"currency_code": "TWD", "value": "1200"}

    planted.answers((200, ps.invoice(number, "INV2-OWN-TWD1", "PAID", paid="1200", payment_id="8REOWNTWD0000001",
                                     day="2026-11-15", currency="TWD")),
                    (200, ps.transactions("8REOWNTWD0000001", "-43", value="1200", currency="TWD")))
    out = door.act(engine, "check_payments", {"provider": "paypal"}, door.person(engine))
    assert out["kind"] == "read", out
    assert out["data"]["findings"] == [{"kind": "paid", "invoice": number, "amount": "1200", "currency": "TWD"}]
    with engine.connect() as conn:
        [staged] = conn.execute(select(t.finding.c.currency, t.finding.c.amount, t.finding.c.fee).where(
            t.finding.c.provider == "paypal")).all()
    assert tuple(staged) == ("TWD", Decimal("1200"), Decimal("43"))
