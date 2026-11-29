"""tax_unknown carries the active taxes valid today as choices (rule 8), and the
tax_rate_past refusal says what failed with nothing changed."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_purchases import bill_tax
from erpclaw_sales import service as sales_service


def _approve(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (contract, out.status, out.text)
    return out


@pytest.fixture
def taxed(engine):
    """Demo books with one live sale tax (OH-ST-6), one live purchase tax (OH-PT-6), one expired (OLD) and one switched off (OFF)."""
    _approve(engine, "add_tax_rate", name="OH-ST-6", kind="sale", rate="6")
    _approve(engine, "add_tax_rate", name="OH-PT-6", kind="purchase", rate="6")
    _approve(engine, "add_tax_rate", name="OLD", kind="sale", rate="20",
             start="2026-01-01", end="2026-01-31")
    _approve(engine, "add_tax_rate", name="OFF", kind="sale", rate="5")
    _approve(engine, "change_tax_rate", tax="OFF", active=False)
    return engine


def _ctx(engine):
    conn = engine.connect()
    try:
        return conn, company_ctx(conn)
    except Exception:
        conn.close()
        raise


def test_sales_tax_unknown_names_active_valid_taxes(taxed):
    conn, ctx = _ctx(taxed)
    try:
        with pytest.raises(Refusal) as e:
            sales_service._tax_accounts(ctx, [{"tax_id": "missing", "name": "Nope"}])
    finally:
        conn.close()
    assert e.value.code == "tax_unknown"
    assert e.value.message == "I can't find a tax called 'Nope'."
    assert e.value.options == ["OH-ST-6"]


def test_bill_tax_unknown_names_active_valid_taxes(taxed):
    conn, ctx = _ctx(taxed)
    try:
        with pytest.raises(Refusal) as e:
            bill_tax.input_tax_lines(ctx, [("missing", "Nope", Decimal("1.00"))])
    finally:
        conn.close()
    assert e.value.code == "tax_unknown"
    assert e.value.message == "I can't find a tax called 'Nope'."
    assert e.value.options == ["OH-PT-6"]


def test_tax_rate_past_says_nothing_changed(taxed):
    with taxed.connect() as conn:
        today = company_ctx(conn).today
    with pytest.raises(Refusal) as e:
        approvals.propose(taxed, REGISTRY.contracts["change_tax_rate"],
                          {"tax": "OH-ST-6", "rate": "8", "start": today.isoformat()})
    assert e.value.code == "tax_rate_past"
    assert e.value.message == "A new rate cannot start on or before today. Nothing was changed."
    assert e.value.options == []
