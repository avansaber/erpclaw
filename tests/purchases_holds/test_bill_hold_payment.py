"""The supplier payment skips a waiting bill: the refusal above what is not waiting, the skip row on the card
with the still-owed figure counting the waiting bill too, and the payment that clears it after the release.

Also: every open bill waiting, a wait until tomorrow that ends overnight, a wait with a past release date that
holds nothing, and the supplier-payment service skipping a waiting bill the same way.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import REGISTRY, call_service

import services_caller as caller
from hold_helpers import (SUPPLIER, bill, bill_item, card_figures, card_lines, dated, owing, run, supplier)
from service_plugins import install

PAY = {"pay_from": "1100", "date": "2026-11-15"}


def propose(engine, contract, args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", (contract, card.status, card.text)
    return card


def test_hold_skips_payment_and_release_pays(engine, dated):
    first, second = owing(engine)
    run(engine, "hold_bill", {"bill": first, "reason": "count looks short"})
    with pytest.raises(Refusal) as found:
        propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "200.00", **PAY})
    assert found.value.code == "payment_above_unheld"
    assert found.value.message == (f"{SUPPLIER} is owed 300.00, of which 120.00 is not on hold; "
                                   f"the payment is 200.00. {first} is on hold.")
    assert found.value.data.get("next_action") == "release_bill"
    card = propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "120.00", **PAY})
    figures = card_figures(card.card)
    assert figures["Amount"] == ["120.00"]
    assert figures[f"Applied to {second}"] == ["120.00", "120.00", "0.00"]
    assert figures["Total still owed"] == ["180.00"]
    assert figures[f"Skipped {first}"] == ["180.00"]
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert to_decimal(bill_item(engine, second)["outstanding"]) == to_decimal("0.00")
    assert bill_item(engine, second)["status"] == "paid"
    assert to_decimal(bill_item(engine, first)["outstanding"]) == to_decimal("180.00")
    run(engine, "release_bill", {"bill": first})
    out = run(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "180.00", **PAY})
    assert out.status == "committed", (out.status, out.text)
    assert bill_item(engine, first)["status"] == "paid"
    alone = bill(engine, "50.00")
    card = propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "50.00", **PAY})
    assert [label for label in card_figures(card.card) if label.startswith("Skipped")] == []


def test_every_open_bill_waiting_is_refused_together(engine, dated):
    first, second = owing(engine)
    run(engine, "hold_bill", {"bill": first})
    run(engine, "hold_bill", {"bill": second})
    with pytest.raises(Refusal) as found:
        propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "10.00", **PAY})
    assert found.value.code == "bills_on_hold"
    assert found.value.message == (f"Every open bill of {SUPPLIER} is on hold: {first}, {second}. "
                                   "Release one first.")
    assert found.value.data.get("next_action") == "release_bill"


def test_a_wait_until_tomorrow_skips_today_and_pays_tomorrow(engine, dated, monkeypatch):
    supplier(engine)
    number = bill(engine, "100.00")
    run(engine, "hold_bill", {"bill": number, "release_date": "2026-11-16"})
    with pytest.raises(Refusal) as found:
        propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", **PAY})
    assert found.value.code == "bills_on_hold"
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    card = propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00",
                                            "pay_from": "1100", "date": "2026-11-16"})
    assert [label for label in card_figures(card.card) if label.startswith("Skipped")] == []
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)
    assert bill_item(engine, number)["status"] == "paid"


def test_a_wait_with_a_past_release_date_holds_nothing(engine, dated):
    supplier(engine)
    number = bill(engine, "100.00")
    run(engine, "hold_bill", {"bill": number, "release_date": "2026-11-14"})
    card = propose(engine, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00", **PAY})
    figures = card_figures(card.card)
    assert figures[f"Applied to {number}"] == ["100.00", "100.00", "0.00"]
    assert figures["Total still owed"] == ["0.00"]
    assert [label for label in figures if label.startswith("Skipped")] == []
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text)


def _ids(engine, name):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == name)).scalar_one()
        return supplier_id, ledger.account_by_number(ctx, "1100")["id"]


def test_the_supplier_payment_service_skips_a_waiting_bill(engine, dated, monkeypatch):
    install(monkeypatch, engine, caller.plugin())
    first, second = owing(engine)
    run(engine, "hold_bill", {"bill": first})
    supplier_id, bank_id = _ids(engine, SUPPLIER)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        out = call_service(ctx, "caller", "core.preview_supplier_payment",
                           {"supplier_id": supplier_id, "account_id": bank_id,
                            "amount": {"value": "120.00", "currency": "USD"}, "date": "2026-11-15",
                            "reference": None})
    assert out["owed_after"] == "180.00"
    assert [(row["bill"], row["applied"], row["remains"]) for row in out["allocations"]] == [(second, "120.00", "0.00")]
    rows = {row["label"]: row["value"] for row in out["card_rows"]}
    assert rows[f"Skipped {first}"] == "180.00"
    out = run(engine, "caller_pay_supplier",
              {"supplier_id": supplier_id, "account_id": bank_id, "amount": "120.00",
               "currency": "USD", "date": "2026-11-15"})
    assert out.status == "committed", (out.status, out.text)
    assert bill_item(engine, second)["status"] == "paid"
    assert to_decimal(bill_item(engine, first)["outstanding"]) == to_decimal("180.00")
