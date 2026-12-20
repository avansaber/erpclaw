"""The payable backstop admits the credit posting and still refuses a journal."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError

from erpclaw_core import ledger, models as m
from erpclaw_core.common import company_ctx, new_id, now

import purchases_orders_helpers as helpers


def _posting(engine, voucher_type: str):
    cid = helpers.company(engine)["id"]
    with engine.begin() as conn:
        last = conn.execute(select(func.max(m.posting.c.seq)).where(
            m.posting.c.company_id == cid)).scalar_one() or 0
        pid = new_id()
        conn.execute(m.posting.insert().values(
            id=pid, company_id=cid, seq=last + 1, posting_date=date(2026, 11, 17),
            voucher_type=voucher_type, voucher_id=new_id(), memo=None, reverses_posting_id=None,
            operation_key=new_id(), created_at=now(), created_by="owner",
            prev_hash="0" * 64, hash="1" * 64, hash_format=2, ledger="general"))
    return pid


def _entry(engine, posting_id: str):
    cid = helpers.company(engine)["id"]
    sup = helpers.supplier(engine)["id"]
    acc = helpers.payable_account(engine)["id"]
    return {"id": new_id(), "company_id": cid, "posting_id": posting_id, "line_no": 1,
            "account_id": acc, "party_id": sup, "debit": Decimal("60.00"), "credit": Decimal("0.00"),
            "currency": "USD", "rate": Decimal("1"), "functional_currency": "USD",
            "functional_debit": Decimal("60.00"), "functional_credit": Decimal("0.00"),
            "kind": "measured", "dimension_set_id": None}


def test_credit_posting_passes_the_backstop(engine):
    pid = _posting(engine, "supplier_credit")
    entry = _entry(engine, pid)
    with engine.begin() as conn:
        conn.execute(m.ledger_entry.insert().values(**entry))
    with engine.connect() as conn:
        found = conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.id == entry["id"])).scalar_one()
    assert found == entry["id"]


@pytest.mark.postgres_only("roles and grants")
def test_journal_posting_is_still_refused(engine):
    pid = _posting(engine, "journal")
    entry = _entry(engine, pid)
    with pytest.raises(DBAPIError, match="payable_source_not_allowed"):
        with engine.begin() as conn:
            conn.execute(m.ledger_entry.insert().values(**entry))
