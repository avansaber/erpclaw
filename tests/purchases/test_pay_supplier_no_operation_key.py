"""The posted result of pay_supplier holds no operation key.

The books server passes the posted `data` to the model unchanged. The operation key is a value of the card,
so it stays out of that data: in the home currency, in a foreign currency, and on a replay (a second approve of
the same card, and `find_payment_by_key`, also for an outcome stored before this fix). Made-up books only.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m
from erpclaw_core import supplier_payments as payments
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY

TODAY = "2026-11-15"
SUPPLIER = "Harbor Paper Supply"
BILL_DATE = "2026-11-05"


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        for action, fields in (
                ("set_up_company", {"name": "Key Test Co", "currency": "USD", "fiscal_year_start_month": 1,
                                    "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}),
                ("add_supplier", {"name": SUPPLIER}),
                ("set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": BILL_DATE})):
            _posted(eng, owner, action, fields)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _posted(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _key_of(eng, card_id):
    with eng.connect() as conn:
        return conn.execute(select(m.approval.c.operation_key).where(m.approval.c.id == card_id)).scalar_one()


def _holds_no_key(data, key):
    assert isinstance(data, dict) and data, data
    assert "operation_key" not in data, data
    assert key not in json.dumps(data), data


def _pay_and_check(eng, owner, bill_fields, pay_fields):
    _posted(eng, owner, "record_bill", {"supplier": SUPPLIER, "date": BILL_DATE, **bill_fields})
    card, posted = _posted(eng, owner, "pay_supplier", {"supplier": SUPPLIER, **pay_fields})
    key = _key_of(eng, card["card_id"])
    assert key
    # the first answer: what the books server hands to the model as the posted data
    _holds_no_key(posted["data"], key)
    assert posted["data"]["number"].startswith("SPAY-")
    # a replay: the same card approved again reads its stored outcome back
    again = door.approve(eng, card["card_id"], card["digest"], owner)
    assert again["kind"] == "posted", again
    assert again["data"] == posted["data"]
    _holds_no_key(again["data"], key)
    # a replay through the contract's own read-back
    with eng.connect() as conn:
        found = REGISTRY.contracts["pay_supplier"].find_by_operation_key(company_ctx(conn), key)
    assert found is not None and found.text == posted["text"]
    assert found.data == posted["data"]
    _holds_no_key(found.data, key)
    return posted


def test_home_currency_payment_result_holds_no_operation_key(books):
    eng, owner = books
    posted = _pay_and_check(eng, owner, {"lines": [{"account": "Electricity", "amount": "250.00"}]},
                            {"amount": "250.00"})
    assert set(posted["data"]) == {"id", "number", "posting_id", "supplier_id"}


def test_foreign_currency_payment_result_holds_no_operation_key(books):
    eng, owner = books
    posted = _pay_and_check(eng, owner,
                            {"lines": [{"account": "Electricity", "amount": "800.00"}], "currency": "EUR"},
                            {"amount": "800.00", "currency": "EUR", "rate": "1.09", "date": "2026-11-10"})
    assert set(posted["data"]) == {"id", "number", "posting_id", "supplier_id", "currency", "rate"}
    assert (posted["data"]["currency"], posted["data"]["rate"]) == ("EUR", "1.09")


class _Stored:
    """One committed pay_supplier outcome, as a SELECT of `find_payment_by_key` reads it."""

    def __init__(self, payload):
        self.payload = payload

    def execute(self, statement):
        assert statement.is_select
        return SimpleNamespace(scalar_one_or_none=lambda: json.dumps(self.payload))


def test_replay_of_an_outcome_stored_before_the_fix_drops_the_key():
    stored = {"text": "Paid Harbor Paper Supply 250.00 USD, payment SPAY-2026-00001. Still owed: 0.00 USD.",
              "data": {"id": "payment", "number": "SPAY-2026-00001", "posting_id": "posting",
                       "supplier_id": "supplier", "operation_key": "old-card-key"},
              "figures": ["250.00", "0.00"],
              "amounts": [{"what": "amount", "of": "SPAY-2026-00001", "value": "250.00", "currency": "USD"}]}
    conn = _Stored(stored)
    found = payments.find_payment_by_key(SimpleNamespace(conn=conn, company_id="co"), "old-card-key")
    assert found.text == stored["text"] and found.figures == stored["figures"]
    assert found.data == {"id": "payment", "number": "SPAY-2026-00001", "posting_id": "posting",
                          "supplier_id": "supplier"}
    _holds_no_key(found.data, "old-card-key")
