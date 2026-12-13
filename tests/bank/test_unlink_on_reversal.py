"""The undo of a payment unlinks its bank line, so the line can be matched again.

After reconcile_account matched a payment's bank line, reversing the payment
removes every bank line link of the reversed voucher: the line is unmatched
again, a statement reconciled by that link goes back to draft with its run
removed, and each deleted row is kept in audit_log with the payment's number.
A new reconcile then works. Reversing a payment no bank line matches touches
no bank row.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup


@pytest.fixture
def fresh():
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _base(engine, owner, *, supplier=False, tax=False):
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(engine, "add_bank_account",
                                     {"name": "Savings \u00b7\u00b74421",
                                      "account_no": "\u00b7\u00b74421"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    opening: dict = {"bank_lines": [{"account": "1120", "amount": "5000.00"}]}
    if supplier:
        opening["supplier_lines"] = [{"supplier": "City Power", "amount": "262.00"}]
    _approve(engine, owner, door.act(engine, "record_opening_position", opening, owner))
    if tax:
        _approve(engine, owner, door.act(engine, "add_tax_rate",
                                         {"name": "OH-ST-6", "kind": "sale", "rate": "6"}, owner))


def _csv(rows):
    out = ["date,amount,description,reference"]
    out += [f"{day},{amount},{desc},{ref}" for day, amount, desc, ref in rows]
    return "\n".join(out) + "\n"


def _links(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link).order_by(t.link.c.id)).mappings()]


def _runs(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.run).order_by(t.run.c.id)).mappings()]


def _statement(engine):
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement)).mappings().one())


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id).order_by(
            t.statement_line.c.line_no)).mappings()]


def _audits(engine, action):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == action).order_by(m.audit_log.c.at)).mappings()]


def _reconciled_payment(engine, owner, kind):
    """Fresh books where one payment of `kind` is matched and its statement reconciled."""
    if kind == "sales":
        _base(engine, owner)
        paid = _approve(engine, owner, door.act(engine, "record_payment", {
            "customer": "Bright Dental", "amount": "270.00",
            "date": "2026-01-05", "account": "1120"}, owner))
        content = _csv([("2026-01-05", "270.00", "Bright Dental payment", "PAY-7")])
        closing = "5270.00"
    elif kind == "supplier":
        _base(engine, owner, supplier=True)
        paid = _approve(engine, owner, door.act(engine, "pay_supplier", {
            "supplier": "City Power", "amount": "250.00",
            "date": "2026-01-12", "pay_from": "1120"}, owner))
        content = _csv([("2026-01-12", "-250.00", "City Power bill", "SPAY-1")])
        closing = "4750.00"
    else:
        assert kind == "tax"
        _base(engine, owner, tax=True)
        paid = _approve(engine, owner, door.act(engine, "record_tax_payment", {
            "tax": "OH-ST-6", "amount": "100.00", "date": "2026-01-20", "account": "1120"}, owner))
        content = _csv([("2026-01-20", "-100.00", "Tax office debit", "TAX-1")])
        closing = "4900.00"
    number = paid["data"]["number"]
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": content}, owner))
    reconciled = _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": closing}, owner))
    assert reconciled["data"]["difference"] == "0.00", reconciled
    assert _statement(engine)["status"] == "reconciled"
    assert len(_links(engine)) == 1
    return number, closing


def _reverse(engine, owner, kind, number):
    action = {"sales": "reverse_payment", "supplier": "reverse_supplier_payment",
              "tax": "reverse_tax_payment"}[kind]
    return _approve(engine, owner, door.act(engine, action, {
        "payment": number, "date": "2026-02-05", "reason": "Entered by mistake"}, owner))


def _kept(detail, row, number):
    """The audit detail keeps the full deleted row and the payment's number."""
    assert detail["number"] == number
    for key, value in row.items():
        want = value if value is None or isinstance(value, (str, int, bool)) else str(value)
        assert detail[key] == want, key


@pytest.mark.parametrize("kind", ["sales", "supplier", "tax"])
def test_reversal_unlinks_its_bank_line_reopens_the_statement_and_keeps_audit(fresh, kind):
    engine, owner = fresh
    number, _ = _reconciled_payment(engine, owner, kind)
    links_before = _links(engine)
    runs_before = _runs(engine)
    assert len(links_before) == 1 and len(runs_before) == 1
    _reverse(engine, owner, kind, number)
    assert _links(engine) == []
    assert _runs(engine) == []
    statement = _statement(engine)
    assert statement["status"] == "draft"
    assert [line["status"] for line in _lines(engine, statement["id"])] == ["unmatched"]
    audits = _audits(engine, "unlink_voucher")
    assert len(audits) == 2
    by_type = {a["document_type"]: a for a in audits}
    assert set(by_type) == {"bank_line_link", "bank_reconcile_run"}
    link_audit, run_audit = by_type["bank_line_link"], by_type["bank_reconcile_run"]
    assert link_audit["document_id"] == links_before[0]["id"]
    assert run_audit["document_id"] == runs_before[0]["id"]
    _kept(json.loads(link_audit["detail"]), links_before[0], number)
    _kept(json.loads(run_audit["detail"]), runs_before[0], number)


@pytest.mark.parametrize("kind", ["sales", "supplier", "tax"])
def test_a_new_reconcile_works_after_the_reversal(fresh, kind):
    engine, owner = fresh
    number, closing = _reconciled_payment(engine, owner, kind)
    _reverse(engine, owner, kind, number)
    reconciled = _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": closing}, owner))
    assert reconciled["data"]["difference"] == "0.00", reconciled
    assert _statement(engine)["status"] == "reconciled"


def _snapshot(engine):
    statement = _statement(engine)
    return (_links(engine), _runs(engine), statement,
            _lines(engine, statement["id"]), _audits(engine, "unlink_voucher"))


def test_reversal_of_an_unmatched_payment_touches_no_bank_row(fresh):
    engine, owner = fresh
    _base(engine, owner, supplier=True, tax=True)
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00",
        "date": "2026-01-05", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "250.00",
        "date": "2026-01-12", "pay_from": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "record_tax_payment", {
        "tax": "OH-ST-6", "amount": "100.00", "date": "2026-01-20", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": _csv([
            ("2026-01-05", "270.00", "Bright Dental payment", "PAY-7"),
            ("2026-01-12", "-250.00", "City Power bill", "SPAY-1"),
            ("2026-01-20", "-100.00", "Tax office debit", "TAX-1")])}, owner))
    reconciled = _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "4920.00"}, owner))
    assert reconciled["data"]["difference"] == "0.00", reconciled
    assert _statement(engine)["status"] == "reconciled"
    assert len(_links(engine)) == 3
    sales = _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "50.00",
        "date": "2026-02-01", "account": "1120"}, owner))["data"]["number"]
    supplier = _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "12.00",
        "date": "2026-02-02", "pay_from": "1120"}, owner))["data"]["number"]
    tax = _approve(engine, owner, door.act(engine, "record_tax_payment", {
        "tax": "OH-ST-6", "amount": "30.00", "date": "2026-02-03", "account": "1120"}, owner))["data"]["number"]
    before = _snapshot(engine)
    _reverse(engine, owner, "sales", sales)
    _reverse(engine, owner, "supplier", supplier)
    _reverse(engine, owner, "tax", tax)
    assert _snapshot(engine) == before
