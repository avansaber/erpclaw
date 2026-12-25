"""The undo of a payment leaves its bank line, and never changes a closing.

A pair that a closing counts stays, and so does the closing: the undone payment and its undo wait on the list of
the next card. A pair that no closing counts is deleted, with the full row and the payment's number in audit_log,
and the bank line is "matched" only when the pairs left make the whole line. A link that a person set between two
books lines goes with the undo of either line. A payment that no bank line holds touches no bank row.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import outstanding as rule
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


def _reconciled_payment(engine, owner, kind, wrong=None):
    """Fresh books where one payment of `kind` is matched and its statement reconciled. With `wrong`, the typed
    closing balance is that wrong amount: the pair is made and the statement stays a draft."""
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
        "statement_date": "2026-01-31", "closing_balance": closing if wrong is None else wrong}, owner))
    if wrong is None:
        assert reconciled["data"]["difference"] == "0.00", reconciled
        assert _statement(engine)["status"] == "reconciled"
    else:
        assert reconciled["data"]["difference"] != "0.00", reconciled
        assert _statement(engine)["status"] == "draft"
    assert len(_links(engine)) == 1
    return number, closing


def _paired_in_a_draft(engine, owner, kind):
    return _reconciled_payment(engine, owner, kind, wrong="4000.00")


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
def test_reversal_after_the_closing_leaves_the_pair_and_the_closing(fresh, kind):
    engine, owner = fresh
    number, _ = _reconciled_payment(engine, owner, kind)
    before = _snapshot(engine)
    _reverse(engine, owner, kind, number)
    assert _snapshot(engine) == before
    assert len(_links(engine)) == 1 and len(_runs(engine)) == 1
    assert _statement(engine)["status"] == "reconciled"
    assert [line["status"] for line in _lines(engine, _statement(engine)["id"])] == ["matched"]
    assert _audits(engine, "unlink_voucher") == []


@pytest.mark.parametrize("kind", ["sales", "supplier", "tax"])
def test_reversal_in_an_open_month_unlinks_its_bank_line_and_keeps_audit(fresh, kind):
    """The statement is a draft (the closing balance was not right): no closing counts the line."""
    engine, owner = fresh
    number, closing = _paired_in_a_draft(engine, owner, kind)
    links_before = _links(engine)
    assert len(links_before) == 1 and _runs(engine) == []
    _reverse(engine, owner, kind, number)
    assert _links(engine) == []
    assert _runs(engine) == []
    statement = _statement(engine)
    assert statement["status"] == "draft"
    assert [line["status"] for line in _lines(engine, statement["id"])] == ["unmatched"]
    audits = _audits(engine, "unlink_voucher")
    assert len(audits) == 1 and audits[0]["document_type"] == "bank_line_link"
    assert audits[0]["document_id"] == links_before[0]["id"]
    _kept(json.loads(audits[0]["detail"]), links_before[0], number)


@pytest.mark.parametrize("kind", ["sales", "supplier", "tax"])
def test_a_new_reconcile_works_after_the_reversal_in_an_open_month(fresh, kind):
    engine, owner = fresh
    number, closing = _paired_in_a_draft(engine, owner, kind)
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


# ---------------------------------------------------------------- the rule, read from the stored rows


def _account_of_rows(engine, number="1120"):
    """The bank account as the plain data of the rule: books lines, bank lines with their pairs, statements,
    closings, and the lines a person set against each other."""
    le, p = m.ledger_entry, m.posting
    with engine.connect() as conn:
        account_id = conn.execute(select(m.account.c.id).where(m.account.c.number == number)).scalar_one()
        rows = conn.execute(select(le.c.posting_id, le.c.line_no, le.c.functional_debit, le.c.functional_credit,
                                   p.c.posting_date, p.c.created_at, p.c.reverses_posting_id, p.c.voucher_type)
                            .join(p, p.c.id == le.c.posting_id).where(le.c.account_id == account_id)
                            .order_by(p.c.seq, le.c.line_no)).all()
        opening = sum((r.functional_debit - r.functional_credit for r in rows if r.voucher_type == "opening"),
                      Decimal(0))
        books = tuple(rule.BooksLine((r.posting_id, r.line_no), r.posting_date, r.functional_debit - r.functional_credit,
                                     r.created_at,
                                     (r.reverses_posting_id, r.line_no) if r.reverses_posting_id else None)
                      for r in rows if r.voucher_type != "opening")
        statements = conn.execute(select(t.statement).order_by(t.statement.c.created_at, t.statement.c.id)).mappings().all()
        bank = []
        for st in statements:
            for ln in conn.execute(select(t.statement_line).where(t.statement_line.c.statement_id == st["id"])
                                   .order_by(t.statement_line.c.line_no)).mappings():
                pairs = tuple(rule.Pair((x["posting_id"], x["books_line_no"]), x["allocated_amount"], x["pair_kind"])
                              for x in conn.execute(select(t.link).where(
                                  t.link.c.statement_line_id == ln["id"]).order_by(t.link.c.id)).mappings())
                bank.append(rule.BankLine(ln["id"], st["id"], ln["line_no"], ln["line_date"], ln["amount"],
                                          ln["added_at"] or st["created_at"], pairs))
        closings = tuple(rule.Closing(r["statement_id"], r["statement_date"], r["closing_balance"], r["created_at"],
                                      r["lines_to"] is None, None, r["lines_to"])
                         for r in conn.execute(select(t.run).order_by(t.run.c.created_at, t.run.c.id)).mappings())
        against: dict = {}
        for r in conn.execute(select(t.set_against)).mappings():
            a, b = (r["posting_id_a"], r["books_line_no_a"]), (r["posting_id_b"], r["books_line_no_b"])
            against[a], against[b] = b, a
    return rule.Account(opening, date(2026, 1, 1), books, tuple(bank),
                        tuple(rule.Statement(st["id"], st["created_at"], st["status"] == "reconciled")
                              for st in statements), closings, against)


def _bank_line_no_of(engine, posting_id, number="1120"):
    with engine.connect() as conn:
        return conn.execute(select(m.ledger_entry.c.line_no).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.posting_id == posting_id, m.account.c.number == number)).scalar_one()


def _posting_of(engine, number, voucher_type):
    """The posting id of a payment by its number (tests read it from the payment's own table)."""
    with engine.connect() as conn:
        return conn.execute(select(m.posting.c.id).where(
            m.posting.c.voucher_type == voucher_type, m.posting.c.voucher_id == _payment_id(conn, number))).scalar_one()


def _payment_id(conn, number):
    from erpclaw_sales import tables as sales
    return conn.execute(select(sales.payment.c.id).where(sales.payment.c.number == number)).scalar_one()


def _set_against(engine, ref_a, ref_b):
    """What the action that sets two lines against each other stores."""
    from datetime import datetime, timezone
    with engine.begin() as conn:
        company, account_id = conn.execute(select(t.run.c.company_id, t.run.c.account_id)).first()
        conn.execute(t.set_against.insert().values(
            id="a" * 36, company_id=company, account_id=account_id, posting_id_a=ref_a[0], books_line_no_a=ref_a[1],
            posting_id_b=ref_b[0], books_line_no_b=ref_b[1], created_at=datetime.now(timezone.utc)))


def test_undo_after_the_closings_then_book_again_then_set_against(fresh):
    """January and February are closed. The January payment is undone in March and booked again: the undone
    payment and its undo are two lines of the list. Set against each other, the list is empty, the two closings
    are as they were, and the next closing has an empty list."""
    engine, owner = fresh
    _base(engine, owner)
    # 5000.00 opening. January: a payment of 270.00. February: one of 50.00.
    first = _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00", "date": "2026-01-05", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv",
        "content": _csv([("2026-01-05", "270.00", "Bright Dental payment", "PAY-1")])}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv", "statement_date": "2026-01-31",
        "closing_balance": "5270.00"}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "50.00", "date": "2026-02-10", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "february.csv",
        "content": _csv([("2026-02-10", "50.00", "Bright Dental payment", "PAY-2")])}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "february.csv", "statement_date": "2026-02-28",
        "closing_balance": "5320.00"}, owner))
    assert len(_runs(engine)) == 2 and len(_links(engine)) == 2
    closings = _runs(engine)
    links = _links(engine)

    # March: the January payment is undone, and booked again.
    undone = _posting_of(engine, first["data"]["number"], "sales_payment")
    _approve(engine, owner, door.act(engine, "reverse_payment", {
        "payment": first["data"]["number"], "date": "2026-03-05", "reason": "Entered by mistake"}, owner))
    assert _runs(engine) == closings and _links(engine) == links
    again = _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00", "date": "2026-03-06", "account": "1120"}, owner))
    a_new = _posting_of(engine, again["data"]["number"], "sales_payment")
    with engine.connect() as conn:
        undo = conn.execute(select(m.posting.c.id).where(m.posting.c.reverses_posting_id == undone)).scalar_one()
    undo_ref = (undo, _bank_line_no_of(engine, undo))
    new_ref = (a_new, _bank_line_no_of(engine, a_new))

    # Both closings still hold their sums: January's payment is at the bank in both.
    acc = _account_of_rows(engine)
    assert rule.difference(acc, "2026-01-31", "5270.00") == 0
    assert rule.difference(acc, "2026-02-28", "5320.00") == 0
    # March: the undo of 270.00 and the new payment of 270.00 are on the list, and their sum is 0.00.
    not_yet, _, _ = rule.the_list(acc, "2026-03-31")
    assert sorted(x for _, x in not_yet) == [Decimal("-270.00"), Decimal("270.00")]

    _set_against(engine, undo_ref, new_ref)
    assert _runs(engine) == closings and _links(engine) == links
    acc = _account_of_rows(engine)
    assert rule.the_list(acc, "2026-03-31") == ([], [], [])
    # The next closing: a payment of 40.00 on 12 March is at the bank. The books hold 5000 + 270 + 50 + 40.
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "40.00", "date": "2026-03-12", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "march.csv",
        "content": _csv([("2026-03-12", "40.00", "Bright Dental payment", "PAY-3")])}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "march.csv", "statement_date": "2026-03-31",
        "closing_balance": "5360.00"}, owner))
    acc = _account_of_rows(engine)
    assert rule.the_list(acc, "2026-03-31") == ([], [], [])
    assert rule.difference(acc, "2026-03-31", "5360.00") == 0

    # The undo of the new payment takes the link away: the line it was set against is back on the list.
    _approve(engine, owner, door.act(engine, "reverse_payment", {
        "payment": again["data"]["number"], "date": "2026-03-20", "reason": "Entered by mistake"}, owner))
    with engine.connect() as conn:
        assert conn.execute(select(t.set_against)).all() == []
    audits = [a for a in _audits(engine, "unlink_voucher") if a["document_type"] == "bank_set_against"]
    assert len(audits) == 1 and json.loads(audits[0]["detail"])["number"] == again["data"]["number"]


def test_two_checks_in_one_bank_line_one_undone_leaves_the_line_open_with_100(fresh):
    engine, owner = fresh
    _base(engine, owner)
    numbers = []
    for _ in range(2):
        paid = _approve(engine, owner, door.act(engine, "record_payment", {
            "customer": "Bright Dental", "amount": "100.00", "date": "2026-01-05", "account": "1120"}, owner))
        numbers.append(paid["data"]["number"])
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv",
        "content": _csv([("2026-01-05", "200.00", "Deposit of two checks", "DEP-1")])}, owner))
    statement = _statement(engine)
    line = _lines(engine, statement["id"])[0]
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        for n, number in enumerate(numbers):
            posting = _posting_of(engine, number, "sales_payment")
            conn.execute(t.link.insert().values(
                id=f"{n}" * 36, company_id=company, statement_line_id=line["id"], currency=line["currency"],
                posting_id=posting, books_line_no=_bank_line_no_of(engine, posting),
                allocated_amount=Decimal("100.00"), pair_kind="named"))
        conn.execute(t.statement_line.update().where(t.statement_line.c.id == line["id"]).values(status="matched"))
    _approve(engine, owner, door.act(engine, "reverse_payment", {
        "payment": numbers[1], "date": "2026-01-20", "reason": "Entered by mistake"}, owner))
    left = _links(engine)
    assert [x["allocated_amount"] for x in left] == [Decimal("100.00")]
    line = _lines(engine, statement["id"])[0]
    assert line["status"] == "unmatched"
    assert rule.rest_of(_account_of_rows(engine), line["id"]) == Decimal("100.00")
    assert _statement(engine)["status"] == "draft"
