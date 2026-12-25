"""What is owed is the balance of the tax account, and the parts add up to it.

Each step puts something new on a tax account: an opening, a sale, a bill, a payment and its undo, a journal and
its undo, a deposit held on the account, an account merged into it. After each step the report's end is the
balance of the account (with the accounts merged into it), the parts add up, the metric and the payment card say
the same figure. Fresh made-up books, through the door.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.accounts import merged_ids
from erpclaw_core.common import company_ctx, new_id

TODAY = "2026-11-15"
SUPPLIER = "City Power"
PERIODS = (None,
           {"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"},
           {"kind": "from_to", "start": "2026-11-01", "end": "2026-11-30"},
           {"kind": "from_to", "start": "2025-01-01", "end": "2025-12-31"})


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Tax Balance Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        for action, fields in (("add_customer", {"name": "Bright Dental"}),
                               ("add_supplier", {"name": SUPPLIER}),
                               ("add_item", {"name": "Cleaning", "price": "100.00", "kind": "service"}),
                               ("add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}),
                               ("add_tax_rate", {"name": "INPUT6", "kind": "purchase", "rate": "6"}),
                               ("add_account", {"name": "Old VAT", "parent": "2000", "number": "2290"})):
            _play(eng, owner, action, fields, monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _account_of(eng, tax):
    rate = db.metadata.tables["tax_rate"]
    with eng.connect() as conn:
        return conn.execute(select(rate.c.liability_account_id).where(rate.c.name == tax).limit(1)).scalar_one()


def _number(eng, tax):
    with eng.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.id == _account_of(eng, tax))).scalar_one()


def _ledger_owed(eng, tax, end=None):
    """Credit less debit on the tax account and every account merged into it, up to `end`."""
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        ids = merged_ids(ctx, _account_of(eng, tax))
        le, p = m.ledger_entry, m.posting
        q = select(le.c.functional_debit, le.c.functional_credit).join(p, p.c.id == le.c.posting_id).where(
            le.c.company_id == ctx.company_id, le.c.account_id.in_(ids))
        if end is not None:
            q = q.where(p.c.posting_date <= end)
        return sum((r.functional_credit - r.functional_debit for r in conn.execute(q)), Decimal("0.00"))


def _read(eng, owner, action, fields):
    out = door.act(eng, action, fields, owner)
    assert out["kind"] == "read", out
    return out


def _agree(eng, owner, taxes=("VAT", "INPUT6")):
    """The end is the ledger balance, the parts add up, the metric and the card say the same."""
    for period in PERIODS:
        sent = {"report": "sales_tax", **({"period": dict(period)} if period else {})}
        report = _read(eng, owner, "get_report", sent)
        metric = _read(eng, owner, "get_metric", {"metric": "tax_owed", **({"period": dict(period)} if period else {})})
        by_name = {r["name"]: Decimal(r["value"]) for r in metric["data"]["rows"]}
        end = date.fromisoformat(report["data"]["to"])
        for row in report["data"]["rows"]:
            if row["tax"] not in taxes:
                continue
            at_end = Decimal(row["owed_at_end"])
            assert at_end == _ledger_owed(eng, row["tax"], end), (period, row)
            assert Decimal(row["owed_before"]) + Decimal(row["owed"]) == at_end, (period, row)
            assert (Decimal(row["collected"]) - Decimal(row["on_bills"]) + Decimal(row["other"])
                    - Decimal(row["paid"])) == Decimal(row["owed"]), (period, row)
            assert by_name[row["tax"]] == at_end, (period, row)
        assert Decimal(report["data"]["total_at_end"]) == Decimal(metric["data"]["value"]), period
    for tax in taxes:
        card = door.act(eng, "record_tax_payment", {"tax": tax, "amount": "1.00"}, owner)
        assert card["kind"] == "card", card
        shown = next(r["value"] for r in card["rows"] if r["label"] == "Owed before")
        assert Decimal(shown.split()[0]) == _ledger_owed(eng, tax), (tax, card["rows"])


def _row(eng, owner, tax, period=None):
    sent = {"report": "sales_tax", **({"period": dict(period)} if period else {})}
    return next(r for r in _read(eng, owner, "get_report", sent)["data"]["rows"] if r["tax"] == tax)


def test_the_end_is_the_balance_of_the_account_after_each_step(books, monkeypatch):
    eng, owner = books
    account = _account_of(eng, "VAT")
    # this line stands in for the opening of the move: 40.00 owed from before the books started
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ledger.lock_chain(ctx)
        ledger.post(ctx, date(2025, 1, 1), "opening", new_id(), [
            ledger.Line(ledger.account_by_number(ctx, "3900")["id"], debit=Decimal("40.00")),
            ledger.Line(account, credit=Decimal("40.00"))])
    _agree(eng, owner)
    first_year = _row(eng, owner, "VAT", PERIODS[3])
    assert (first_year["before_move"], first_year["owed_before"], first_year["owed_at_end"]) == (
        "40.00", "40.00", "40.00"), first_year
    # a sale of 500.00 with tax of 100.00, and a bill with input tax of 15.00
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "5", "taxes": ["VAT"]}]},
        monkeypatch, "2026-10-20")
    _agree(eng, owner)
    _play(eng, owner, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00", "taxes": ["INPUT6"]}],
        "date": "2026-10-20", "due_date": "2026-11-20"}, monkeypatch)
    _agree(eng, owner)
    assert _ledger_owed(eng, "VAT") == Decimal("140.00")
    # a payment, and its undo
    paid = _play(eng, owner, "record_tax_payment", {"tax": "VAT", "amount": "25.00", "date": "2026-10-25"},
                 monkeypatch)
    _agree(eng, owner)
    assert _row(eng, owner, "VAT")["owed_at_end"] == "115.00"
    _play(eng, owner, "reverse_tax_payment", {"payment": paid["data"]["number"], "reason": "wrong bank"},
          monkeypatch)
    _agree(eng, owner)
    assert _row(eng, owner, "VAT")["owed_at_end"] == "140.00"
    # a journal of 7.00 on the tax account is an other entry, and so is its undo
    journal = _play(eng, owner, "record_journal", {
        "date": "2026-11-02", "memo": "tax correction",
        "lines": [{"account": "1100", "credit": "7.00"}, {"account": _number(eng, "VAT"), "debit": "7.00"}]}, monkeypatch)
    _agree(eng, owner)
    november = _row(eng, owner, "VAT", PERIODS[2])
    assert (november["other"], november["owed_at_end"]) == ("-7.00", "133.00"), november
    _play(eng, owner, "reverse_journal", {"journal": journal["data"]["number"], "date": "2026-11-03"}, monkeypatch)
    _agree(eng, owner)
    assert _row(eng, owner, "VAT")["owed_at_end"] == "140.00"
    # a customer deposit held on the tax account
    _play(eng, owner, "create_estimate", {"customer": "Bright Dental",
                                          "items": [{"item": "Cleaning", "quantity": "10"}]}, monkeypatch)
    _play(eng, owner, "request_deposit", {"estimate": "EST-2026-00001", "amount": "300.00",
                                          "account": _number(eng, "VAT")}, monkeypatch)
    _agree(eng, owner)
    assert _ledger_owed(eng, "VAT") == Decimal("440.00")
    assert _row(eng, owner, "VAT")["other"] == "300.00"
    # an account merged into the tax account brings its balance with it
    _play(eng, owner, "record_journal", {
        "date": "2026-11-04", "lines": [{"account": "1100", "credit": "20.00"}, {"account": "2290", "debit": "20.00"}]},
        monkeypatch)
    _play(eng, owner, "merge_accounts", {"source": "2290", "target": _number(eng, "VAT")}, monkeypatch)
    _agree(eng, owner)
    assert _ledger_owed(eng, "VAT") == Decimal("420.00")
    assert _row(eng, owner, "VAT")["owed_at_end"] == "420.00"


def test_a_period_with_the_opening_and_a_sale_is_shown_with_its_text(books, monkeypatch):
    eng, owner = books
    account = _account_of(eng, "VAT")
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ledger.lock_chain(ctx)
        # this line stands in for the opening of the move
        ledger.post(ctx, date(2025, 1, 1), "opening", new_id(), [
            ledger.Line(ledger.account_by_number(ctx, "3900")["id"], debit=Decimal("40.00")),
            ledger.Line(account, credit=Decimal("40.00"))])
    _play(eng, owner, "create_invoice", {
        "customer": "Bright Dental", "items": [{"item": "Cleaning", "quantity": "1", "taxes": ["VAT"]}]},
        monkeypatch, "2025-01-01")
    sent = {"report": "sales_tax", "period": {"kind": "from_to", "start": "2025-01-01", "end": "2025-01-01"}}
    report = _read(eng, owner, "get_report", sent)
    row = next(r for r in report["data"]["rows"] if r["tax"] == "VAT")
    assert (row["owed_before"], row["before_move"], row["owed"], row["owed_at_end"]) == (
        "40.00", "40.00", "20.00", "60.00"), row
    text = next(line for line in report["text"].splitlines() if line.strip().startswith("VAT:"))
    assert "owed before 40.00 (40.00 of it from before the move), owed at the end 60.00." in text, text
    assert _ledger_owed(eng, "VAT", date(2025, 1, 1)) == Decimal("60.00")
