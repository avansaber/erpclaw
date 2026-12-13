"""The reports plugin works with the purchases plugin switched off: its own ten reports run with the same figures,
and a purchases report is offered back by naming purchases."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger
from erpclaw_core.common import company_ctx, new_id
from erpclaw_core.plugins import disable_plugin
from erpclaw_core.setup import create_company

OWN = ["account_balances", "aged_payables", "aged_receivables", "balance_sheet", "cash_flow", "general_ledger",
       "income_by_customer", "profit_and_loss", "purchases_by_vendor", "trial_balance"]


@pytest.fixture
def books():
    eng = empty_books()
    try:
        create_company(eng, "Reports Co")
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _post(eng, posting_date: date, voucher_type: str, debit: str, credit: str, amount: str) -> None:
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        acc = {n: ledger.account_by_number(ctx, n)["id"] for n in {debit, credit}}
        amt = Decimal(amount)
        ledger.post(ctx, posting_date, voucher_type, new_id(),
                    [ledger.Line(acc[debit], debit=amt), ledger.Line(acc[credit], credit=amt)])


def _fields(report: str) -> dict:
    if report in ("aged_payables", "aged_receivables", "balance_sheet", "account_balances", "trial_balance"):
        return {"report": report, "as_of": "2026-12-31"}
    if report == "open_purchase_orders":
        return {"report": report}
    return {"report": report, "period": {"kind": "year", "year": 2026}}


def _reports(eng, owner) -> dict:
    out = {}
    for name in OWN:
        read = door.act(eng, "get_report", _fields(name), owner)
        assert read["kind"] == "read", (name, read)
        out[name] = read
    return out


def _purchases_off(eng) -> None:
    with eng.begin() as conn:
        disable_plugin(conn, "purchases")


def test_ten_reports_with_purchases_off(books):
    owner = door.person(books)
    _post(books, date(2026, 3, 10), "journal", "1100", "4100", "500.00")
    # a posting of the purchases plugin: its number comes from purchases, so with purchases off it shows type and id
    _post(books, date(2026, 4, 2), "supplier_bill", "6100", "1100", "120.00")
    on = _reports(books, owner)
    _purchases_off(books)
    off = _reports(books, owner)
    for name in OWN:
        if name == "general_ledger":
            continue
        assert off[name]["data"] == on[name]["data"], name
        assert off[name]["text"] == on[name]["text"], name
    note = "Document numbers are not shown: the purchases plugin is switched off."
    assert note not in on["general_ledger"]["text"]
    assert note in off["general_ledger"]["text"], off["general_ledger"]["text"]
    assert off["general_ledger"]["amounts"] == on["general_ledger"]["amounts"]
    assert "supplier_bill " in off["general_ledger"]["text"], off["general_ledger"]["text"]
    # a supplier credit posted while purchases is off cannot be read, so aged payables is refused naming purchases
    # instead of showing the payables without it
    _post(books, date(2026, 5, 4), "supplier_credit", "1100", "6100", "20.00")
    out = door.act(books, "get_report", _fields("aged_payables"), owner)
    assert out["kind"] == "switch_on", out
    assert out["plugin"] == "purchases", out
    assert out["next_fields"] == {"plugin": "purchases"}, out


def test_purchases_report_offer_names_purchases(books):
    owner = door.person(books)
    _purchases_off(books)
    out = door.act(books, "get_report", _fields("open_purchase_orders"), owner)
    assert out["kind"] == "switch_on", out
    assert out["plugin"] == "purchases", out
    assert out["next_action"] == "switch_on_plugin", out
    assert out["next_fields"] == {"plugin": "purchases"}, out
