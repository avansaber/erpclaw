"""The owner's answer about the earlier books, and how the cash report counts old invoices and old bills by it.

Old invoices and old bills (from a move by file, or typed as a start by hand) have no income or cost line of their
own. The cash report counts the money paid on them on its day, on the income and cost account of the answer, when the
owner says that the earlier books were on the cash basis; with no, or with no answer, it names the money and leaves it
out. Each case plays its documents through the door, one card on each day, and asks the cash profit of October 2026.
In every answer the change of money is the profit and every amount left out, to the cent.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import IS_SQLITE_RUN, drop_everything, empty_books
from erpclaw_core import db, door, earlier_books, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

TODAY = "2026-11-15"
CUSTOMER = "Acme Corporation"
SUPPLIER = "City Landlord"
OCT = ("2026-10-01", "2026-10-31")
NOV = ("2026-11-01", "2026-11-15")
NOT_KNOWN = ("It is not in this profit. The books do not know if your earlier books were on the cash basis. "
             "Say it once and the report is right.")
NOT_CASH = "It is not in this profit, because your earlier books were not on the cash basis and counted it before."


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Earlier Books Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        _approve(eng, owner, "add_customer", {"name": "Initech"})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {"name": "Service", "price": "100.00"})
        for name, parent, number in (("Rent income", "4000", "4110"), ("Fee income", "4000", "4115"),
                                     ("Wages", "6000", "6110")):
            _approve(eng, owner, "add_account", {"name": name, "parent": parent, "number": number})
        yield eng, owner, monkeypatch
    finally:
        drop_everything(eng)
        eng.dispose()


def _on(books, day, action, fields):
    eng, owner, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    try:
        return _approve(eng, owner, action, fields)
    finally:
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)


def _read(books, action, fields):
    eng, owner, _ = books
    res = door.act(eng, action, fields, owner)
    assert res["kind"] == "read", res
    return res


def _hold(books, name, text):
    from move_in_support import hold_csv

    eng, owner, _ = books
    hold_csv(eng, owner["name"], name, text.encode())


def _old_invoice(books, old_number: str, amount: str, customer: str = "Initech") -> str:
    """An invoice brought in from earlier books through the move-in file; its new number."""
    eng, owner, _ = books
    name = f"invoices-{old_number}.csv"
    _hold(books, name, f"Customer,Invoice No,Invoice Date,Due Date,Open Amount\n"
                       f"{customer},{old_number},2024-12-18,2025-01-17,{amount}\n")
    _approve(eng, owner, "import_movein_open_invoices", {
        "file": name, "source": "spreadsheet",
        "column_map": {"Customer": "customer", "Invoice No": "old_number", "Invoice Date": "original_date",
                       "Due Date": "due_date", "Open Amount": "open_amount"}})
    from erpclaw_sales import tables

    with eng.connect() as conn:
        return conn.execute(select(tables.invoice.c.number).where(tables.invoice.c.old_number == old_number)
                            ).scalar_one()


def _old_bill(books, old_number: str, amount: str) -> str:
    """A bill brought in from earlier books through the move-in file; its new number."""
    eng, owner, _ = books
    name = f"bills-{old_number}.csv"
    _hold(books, name, f"Supplier,Bill No,Bill Date,Due Date,Open Amount\n"
                       f"{SUPPLIER},{old_number},2024-12-18,2025-01-17,{amount}\n")
    _approve(eng, owner, "import_movein_open_bills", {
        "file": name, "source": "spreadsheet",
        "column_map": {"Supplier": "supplier", "Bill No": "old_number", "Bill Date": "original_date",
                       "Due Date": "due_date", "Open Amount": "open_amount"}})
    from erpclaw_core.payable_tables import supplier_payable

    with eng.connect() as conn:
        return conn.execute(select(supplier_payable.c.source_number).where(
            supplier_payable.c.old_reference == old_number)).scalar_one()


def _pay(books, day, amount, invoice, customer="Initech"):
    return _on(books, day, "record_payment", {
        "customer": customer, "amount": amount, "date": day, "invoice": invoice})["data"]["number"]


def _pay_bill(books, day, amount):
    return _on(books, day, "pay_supplier", {"supplier": SUPPLIER, "amount": amount, "date": day})["data"]["number"]


def _answer(books, answer, **more):
    """The answer through its own card, with today the day of the test."""
    eng, owner, _ = books
    return _approve(eng, owner, "set_earlier_books", {"earlier_books": answer, **more})


YES = {"income_account": "4110", "cost_account": "6100"}


def _pl(books, window=OCT):
    eng, owner, _ = books
    res = door.act(eng, "get_report", {"report": "profit_and_loss", "basis": "cash",
                                       "period": {"kind": "from_to", "start": window[0], "end": window[1]}}, owner)
    assert res["kind"] == "read", res
    data = res["data"]
    assert data["difference"] == "0.00", data  # the change of money is the profit and what is left out
    assert Decimal(data["money_change"]) == Decimal(data["profit"]) + sum(
        (Decimal(x["amount"]) for x in data["left_out"]), Decimal(0)), data
    return res


def _leaves(res) -> dict[str, str]:
    return {r["number"]: r["amount"] for r in res["data"]["rows"] if not r["number"].endswith("000")}


def _left_out(res) -> dict[str, str]:
    return {x["name"]: x["amount"] for x in res["data"]["left_out"] if x["name"] in (
        "Old invoices", "Old bills", "Sales tax inside old invoices", "Tax inside old bills",
        "Old bills for goods or machines")}


def _rows(card) -> list[tuple[str, str]]:
    return [(r["label"], r["value"]) for r in card["rows"]]


def _lines(res) -> list[str]:
    return res["text"].split("\n")


def _move(books, **given):
    """The sign-off of a file move, with the answer it carries."""
    eng, owner, _ = books
    return door.act(eng, "movein_sign_off", given, owner)


def _signed(books, **given):
    eng, owner, _ = books
    card = _move(books, **given)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card


def _answers_stored(books) -> list[str]:
    eng, _, _ = books
    with eng.connect() as conn:
        return [r.basis for r in conn.execute(select(m.earlier_books.c.basis).order_by(m.earlier_books.c.seq))]


def _file_move(books):
    """A move by file: an old invoice of 500.00 and an old bill of 300.00, both paid in October."""
    invoice = _old_invoice(books, "QB-501", "500.00")
    bill = _old_bill(books, "B-701", "300.00")
    _pay(books, "2026-10-20", "500.00", invoice)
    _pay_bill(books, "2026-10-25", "300.00")
    return invoice, bill


def test_the_sign_off_asks_once_and_i_do_not_know_signs_off_with_no_answer(books):
    _file_move(books)
    asked = _move(books)
    assert asked["kind"] == "refusal" and asked["code"] == "earlier_books_unknown", asked
    assert asked["text"] == (
        "Old invoices of 500.00 and old bills of 300.00 were open at the start. Did your earlier books count "
        "money on the day it came in or went out (the cash basis)? Say yes, no, or I do not know. With yes, name "
        "one income account and one cost account for them, and tell the sales tax inside each old invoice or bill "
        "that has any.")
    card = _signed(books, earlier_books="unknown")
    assert ("Earlier books", "not answered") in [(r["label"], r["value"]) for r in card["rows"]]
    assert _answers_stored(books) == []
    oct_ = _pl(books)
    assert oct_["data"]["rows"] == [] and oct_["data"]["profit"] == "0.00"
    assert _left_out(oct_) == {"Old invoices": "500.00", "Old bills": "-300.00"}
    assert ("500.00 came in on old invoices and 300.00 went out on old bills. " + NOT_KNOWN) in _lines(oct_)
    assert oct_["data"]["earlier_books"] == {
        "answer": None, "answered_on": None, "old_invoices": "500.00", "old_bills": "300.00"}


def test_yes_at_the_sign_off_counts_old_invoices_and_old_bills_on_the_day_they_are_paid(books):
    _file_move(books)
    card = _signed(books, earlier_books="yes", **YES)
    assert ("Old invoices", "500.00, count on 4110 Rent income when they are paid") in _rows(card)
    assert ("Old bills", "300.00, count on 6100 Rent when they are paid") in _rows(card)
    assert "Cash reports of all days since 1 Jan 2025 change." in card["warnings"]
    assert _answers_stored(books) == ["cash"]
    october = _pl(books)
    assert _leaves(october) == {"4110": "500.00", "6100": "300.00"}
    assert october["data"]["income_total"] == "500.00" and october["data"]["profit"] == "200.00"
    assert _left_out(october) == {}
    assert "Old invoices of 500.00 and old bills of 300.00 count here, by your answer of 15 Nov 2026." in _lines(october)
    assert NOT_KNOWN not in october["text"]
    assert _pl(books, NOV)["data"]["rows"] == []  # nothing was paid in November


def test_no_at_the_sign_off_leaves_the_old_money_out_and_says_why(books):
    _file_move(books)
    _signed(books, earlier_books="no")
    assert _answers_stored(books) == ["accrual"]
    october = _pl(books)
    assert october["data"]["rows"] == [] and october["data"]["profit"] == "0.00"
    assert _left_out(october) == {"Old invoices": "500.00", "Old bills": "-300.00"}
    assert f"500.00 came in on old invoices and 300.00 went out on old bills. {NOT_CASH}" in _lines(october)


def test_a_start_by_hand_has_no_sign_off_and_is_answered_by_its_own_card(books):
    """Old balances typed as a start: no answer, then yes, then no, each as the cash report counts them."""
    eng, owner, _ = books
    _on(books, "2025-01-01", "record_opening_position", {
        "bank_lines": [{"amount": "1000.00"}],
        "customer_lines": [{"customer": "Initech", "amount": "500.00", "old_reference": "H-1"}],
        "supplier_lines": [{"supplier": SUPPLIER, "amount": "300.00", "old_reference": "H-2"}]})
    listed = _read(books, "list_invoices", {"customer": "Initech"})
    _on(books, "2026-10-20", "record_payment", {"customer": "Initech", "amount": "500.00", "date": "2026-10-20"})
    _pay_bill(books, "2026-10-25", "300.00")
    none = _pl(books)
    assert none["data"]["rows"] == [] and _left_out(none) == {"Old invoices": "500.00", "Old bills": "-300.00"}
    assert NOT_KNOWN in none["text"]
    _answer(books, "yes", **YES)
    yes = _pl(books)
    assert _leaves(yes) == {"4110": "500.00", "6100": "300.00"} and _left_out(yes) == {}
    _answer(books, "no")
    no = _pl(books)
    assert no["data"]["rows"] == [] and NOT_CASH in no["text"]
    assert _answers_stored(books) == ["cash", "accrual"] and listed is not None


def test_each_old_balance_of_one_start_by_hand_is_named_by_its_old_reference(books):
    """The lines of one opening card share its number: the tax inside one customer balance, and one supplier
    balance left out, are told by the old reference of each line."""
    eng, owner, _ = books
    _approve(eng, owner, "add_supplier", {"name": "Office Supply"})
    _on(books, "2025-01-01", "record_opening_position", {
        "bank_lines": [{"amount": "1000.00"}],
        "customer_lines": [{"customer": "Initech", "amount": "120.00", "old_reference": "H-1"},
                           {"customer": CUSTOMER, "amount": "300.00", "old_reference": "H-2"}],
        "supplier_lines": [{"supplier": SUPPLIER, "amount": "150.00", "old_reference": "H-3"},
                           {"supplier": "Office Supply", "amount": "80.00", "old_reference": "H-4"}]})
    with eng.connect() as conn:
        batch = conn.execute(select(m.customer_opening_receivable.c.source_number)).scalars().first()
    shared = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES,
                                                 "tax_inside": [{"item": batch, "tax": "20.00"}]}, owner)
    assert shared["kind"] == "refusal" and shared["code"] == "earlier_books_item", shared
    assert shared["text"] == (
        f"More than one old item has the number {batch}. Name one of them: H-1 (Initech, 120.00); "
        f"H-2 ({CUSTOMER}, 300.00); H-3 ({SUPPLIER}, 150.00); H-4 (Office Supply, 80.00).")
    card = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES, "left_out_bills": ["H-4"],
                                               "tax_inside": [{"item": "H-1", "tax": "20.00"}]}, owner)
    assert ("Sales tax inside H-1", "20.00") in _rows(card) and ("Left out, goods or machines", "H-4") in _rows(card)
    _answer(books, "yes", **YES, left_out_bills=["h-4"], tax_inside=[{"item": "H-1", "tax": "20.00"}])
    _on(books, "2026-10-10", "record_payment", {"customer": "Initech", "amount": "120.00", "date": "2026-10-10"})
    _on(books, "2026-10-12", "record_payment", {"customer": CUSTOMER, "amount": "300.00", "date": "2026-10-12"})
    _pay_bill(books, "2026-10-14", "150.00")
    _on(books, "2026-10-16", "pay_supplier", {"supplier": "Office Supply", "amount": "80.00", "date": "2026-10-16"})
    october = _pl(books)
    assert _leaves(october) == {"4110": "400.00", "6100": "150.00"} and october["data"]["profit"] == "250.00"
    assert _left_out(october) == {"Sales tax inside old invoices": "20.00", "Old bills for goods or machines": "-80.00"}


def test_two_old_balances_of_one_customer_with_no_old_reference_are_each_named_by_their_line(books):
    """The same customer twice on one opening card, with no old reference: each balance has a name of its own, the
    place of its line on the card, so the tax inside one of them can be told."""
    eng, owner, _ = books
    _on(books, "2025-01-01", "record_opening_position", {
        "bank_lines": [{"amount": "1000.00"}],
        "customer_lines": [{"customer": "Initech", "amount": "120.00"}, {"customer": "Initech", "amount": "300.00"}]})
    with eng.connect() as conn:
        batch = conn.execute(select(m.customer_opening_receivable.c.source_number)).scalars().first()
    for said in (batch, f"{batch} Initech"):
        shared = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES,
                                                     "tax_inside": [{"item": said, "tax": "20.00"}]}, owner)
        assert shared["kind"] == "refusal" and shared["code"] == "earlier_books_item", shared
        assert shared["text"] == (
            f"More than one old item has the number {said}. Name one of them: {batch} customer line 1 (Initech, "
            f"120.00); {batch} customer line 2 (Initech, 300.00).")
    card = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES,
                                               "tax_inside": [{"item": f"{batch} customer line 1", "tax": "20.00"}]},
                    owner)
    assert (f"Sales tax inside {batch} customer line 1", "20.00") in _rows(card), _rows(card)
    _answer(books, "yes", **YES, tax_inside=[{"item": f"{batch} Customer Line 1", "tax": "20.00"}])
    _on(books, "2026-10-10", "record_payment", {"customer": "Initech", "amount": "420.00", "date": "2026-10-10"})
    october = _pl(books)
    assert _leaves(october) == {"4110": "400.00"} and october["data"]["profit"] == "400.00"
    assert _left_out(october) == {"Sales tax inside old invoices": "20.00"}


def test_an_old_balance_alone_for_its_party_with_no_old_reference_is_also_taken_by_its_line(books):
    """A supplier alone on an opening card with no old reference is named by its party, and its line on the card
    names it too, as the guide says: the bill named by its line is left out, and the tax by its line is taken."""
    eng, owner, _ = books
    _on(books, "2025-01-01", "record_opening_position", {
        "bank_lines": [{"amount": "1000.00"}], "supplier_lines": [{"supplier": SUPPLIER, "amount": "50.00"}],
        "customer_lines": [{"customer": "Initech", "amount": "120.00"}, {"customer": "Initech", "amount": "300.00"}]})
    with eng.connect() as conn:
        batch = conn.execute(select(m.customer_opening_receivable.c.source_number)).scalars().first()
    card = door.act(eng, "set_earlier_books", {
        "earlier_books": "yes", **YES, "left_out_bills": [f"{batch} supplier line 1"],
        "tax_inside": [{"item": f"{batch} customer line 2", "tax": "50.00"}]}, owner)
    assert card["kind"] == "card", card
    assert ("Left out, goods or machines", f"{batch} {SUPPLIER}") in _rows(card), _rows(card)
    _answer(books, "yes", **YES, left_out_bills=[f"{batch} Supplier Line 1"],
            tax_inside=[{"item": f"{batch} customer line 2", "tax": "50.00"}])
    _on(books, "2026-10-10", "record_payment", {"customer": "Initech", "amount": "420.00", "date": "2026-10-10"})
    _on(books, "2026-10-12", "pay_supplier", {"supplier": SUPPLIER, "amount": "50.00", "date": "2026-10-12"})
    october = _pl(books)
    assert _leaves(october) == {"4110": "370.00"} and october["data"]["profit"] == "370.00"
    assert _left_out(october) == {"Sales tax inside old invoices": "50.00", "Old bills for goods or machines": "-50.00"}


def test_two_old_invoices_one_with_tax_and_only_that_one_paid(books):
    first = _old_invoice(books, "QB-601", "120.00")
    _old_invoice(books, "QB-602", "300.00")
    _answer(books, "yes", **YES, tax_inside=[{"item": first, "tax": "20.00"}])
    _pay(books, "2026-10-10", "60.00", first)
    paid_part = _pl(books)
    assert _leaves(paid_part) == {"4110": "50.00"} and _left_out(paid_part) == {"Sales tax inside old invoices": "10.00"}
    _pay(books, "2026-10-20", "60.00", first)
    october = _pl(books)
    assert _leaves(october) == {"4110": "100.00"} and october["data"]["profit"] == "100.00"
    assert _left_out(october) == {"Sales tax inside old invoices": "20.00"}  # the other invoice was never paid
    assert "Old invoices of 100.00 count here, by your answer of 15 Nov 2026." in _lines(october)


WAGE_QUESTION = ("Wages of 1,250.00 were open too. On which cost account do they count when you pay them? The "
                 "payroll map uses 6110 Wages.")


def test_an_old_bill_and_old_wages_have_accounts_of_their_own(books):
    """The opening balance owes wages on an account of the payroll map: the sign-off asks for their cost account,
    offers the map's, and the card shows the old bill and the old wages each on its own account."""
    eng, owner, _ = books
    _approve(eng, owner, "switch_on_plugin", {"plugin": "payroll_import"})
    _approve(eng, owner, "set_payroll_map", {
        "provider": "Pay Co", "rows": [{"code": "GROSS", "account": "6110"},
                                       {"code": "NET", "account": "2120", "net_pay": True}],
        "add_accounts": [{"number": "2120", "name": "Wages owed", "parent": "2000"}]})
    _old_bill(books, "B-801", "270.00")
    _hold(books, "balances.csv", "Account,Debit,Credit\n1100,1250.00,\n2120,,1250.00\n")
    _approve(eng, owner, "import_movein_balances", {
        "file": "balances.csv", "source": "spreadsheet",
        "column_map": {"Account": "account", "Debit": "debit", "Credit": "credit"}})
    _pay_bill(books, "2026-10-12", "270.00")
    asked = _move(books)
    assert asked["kind"] == "refusal" and asked["code"] == "earlier_books_unknown", asked
    assert asked["text"] == (
        "Old bills of 270.00 were open at the start. Did your earlier books count money on the day it came in or "
        "went out (the cash basis)? Say yes, no, or I do not know. With yes, name one income account and one cost "
        f"account for them, and tell the sales tax inside each old invoice or bill that has any. {WAGE_QUESTION}")
    no_wage_account = _move(books, earlier_books="yes", **YES)
    assert no_wage_account["kind"] == "refusal" and no_wage_account["code"] == "earlier_books_wages", no_wage_account
    assert no_wage_account["text"] == WAGE_QUESTION
    card = _signed(books, earlier_books="yes", **YES, wage_account="6110")
    assert ("Old bills", "270.00, count on 6100 Rent when they are paid") in _rows(card)
    assert ("Old wages", "1,250.00, count on 6110 Wages when they are paid") in _rows(card)
    october = _pl(books)
    assert _leaves(october) == {"6100": "270.00"} and october["data"]["profit"] == "-270.00"
    assert october["data"]["expense_total"] == "270.00"
    with eng.connect() as conn:
        answer = earlier_books.earlier_books(company_ctx(conn))
        accounts = {r.id: r.number for r in conn.execute(select(m.account.c.id, m.account.c.number))}
    assert answer.basis == "cash"
    assert accounts[answer.cost_account_id] == "6100" and accounts[answer.wage_account_id] == "6110"


def test_a_bill_for_goods_is_left_out_by_name_and_counts_no_cost(books):
    goods = _old_bill(books, "B-901", "200.00")
    rent = _old_bill(books, "B-902", "100.00")
    _pay_bill(books, "2026-10-12", "300.00")
    eng, owner, _ = books
    card = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES, "left_out_bills": [goods]}, owner)
    assert ("Left out, goods or machines", goods) in _rows(card)
    _answer(books, "yes", **YES, left_out_bills=[goods])
    october = _pl(books)
    assert _leaves(october) == {"6100": "100.00"} and _left_out(october) == {"Old bills for goods or machines": "-200.00"}
    assert rent


def test_with_yes_the_report_says_what_counts_without_the_tax_and_the_bills_left_out(books):
    invoice = _old_invoice(books, "QB-951", "120.00")
    goods = _old_bill(books, "B-951", "200.00")
    _old_bill(books, "B-952", "100.00")
    _answer(books, "yes", **YES, tax_inside=[{"item": invoice, "tax": "20.00"}], left_out_bills=[goods])
    _pay(books, "2026-10-10", "120.00", invoice)
    _pay_bill(books, "2026-10-12", "300.00")
    october = _pl(books)
    assert _leaves(october) == {"4110": "100.00", "6100": "100.00"}
    assert _left_out(october) == {"Sales tax inside old invoices": "20.00", "Old bills for goods or machines": "-200.00"}
    assert "Old invoices of 100.00 and old bills of 100.00 count here, by your answer of 15 Nov 2026." in _lines(october)
    assert october["data"]["earlier_books"] == {
        "answer": "cash", "answered_on": "2026-11-15", "old_invoices": "100.00", "old_bills": "100.00"}


def test_a_tax_on_an_item_that_is_no_old_item_is_refused(books):
    eng, owner, _ = books
    old = _old_invoice(books, "QB-701", "120.00")
    new = _on(books, "2026-10-05", "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Service", "quantity": "1"}]})["data"]["number"]
    for item, tax, code in ((new, "20.00", "earlier_books_item"), ("INV-NOPE", "20.00", "earlier_books_item"),
                            (old, "120.00", "earlier_books_tax"), (old, "-1.00", "earlier_books_tax"),
                            (old, "20.001", "earlier_books_tax")):
        refused = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES,
                                                      "tax_inside": [{"item": item, "tax": tax}]}, owner)
        assert refused["kind"] == "refusal" and refused["code"] == code, (item, tax, refused)
    assert _answers_stored(books) == []


def test_a_card_made_old_by_another_answer_is_not_approved(books):
    eng, owner, _ = books
    _old_invoice(books, "QB-801", "500.00")
    card = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES}, owner)
    assert card["kind"] == "card"
    _answer(books, "no")  # another person answers in between
    late = door.approve(eng, card["card_id"], card["digest"], owner)
    assert late["kind"] != "posted", late
    assert _answers_stored(books) == ["accrual"]


def test_a_payment_undone_and_paid_again_counts_again_on_its_day(books):
    invoice = _old_invoice(books, "QB-901", "500.00")
    _answer(books, "yes", **YES)
    payment = _pay(books, "2026-10-10", "500.00", invoice)
    assert _leaves(_pl(books)) == {"4110": "500.00"}
    _on(books, "2026-10-15", "reverse_payment", {"payment": payment, "date": "2026-10-15"})
    assert _pl(books, ("2026-10-01", "2026-10-14"))["data"]["profit"] == "500.00"
    assert _pl(books)["data"]["rows"] == []
    _pay(books, "2026-11-05", "500.00", invoice)
    assert _pl(books)["data"]["rows"] == []
    assert _leaves(_pl(books, NOV)) == {"4110": "500.00"}


def test_the_answer_changed_changes_every_report_since_the_start(books):
    invoice = _old_invoice(books, "QB-1001", "500.00")
    _pay(books, "2026-10-10", "500.00", invoice)
    assert _pl(books)["data"]["rows"] == []
    _answer(books, "yes", **YES)
    assert _leaves(_pl(books)) == {"4110": "500.00"}
    _answer(books, "yes", income_account="4115", cost_account="6100")
    assert _leaves(_pl(books)) == {"4115": "500.00"}
    _answer(books, "no")
    assert _pl(books)["data"]["rows"] == []
    _on(books, "2026-12-05", "set_earlier_books", {"earlier_books": "yes", **YES})
    assert "Old invoices of 500.00 count here, by your answer of 5 Dec 2026." in _lines(_pl(books))
    assert _answers_stored(books) == ["cash", "cash", "accrual", "cash"]


def test_an_account_merged_later_is_followed_by_the_report(books):
    eng, owner, _ = books
    invoice = _old_invoice(books, "QB-1101", "500.00")
    _pay(books, "2026-10-10", "500.00", invoice)
    _answer(books, "yes", income_account="4115", cost_account="6100")
    assert _leaves(_pl(books)) == {"4115": "500.00"}
    _approve(eng, owner, "merge_accounts", {"source": "4115", "target": "4110"})
    assert _leaves(_pl(books)) == {"4110": "500.00"}
    late = door.act(eng, "record_opening_position", {
        "customer_lines": [{"customer": "Initech", "amount": "80.00", "old_reference": "FORGOT-2"}]}, owner)
    said = [w for w in late["warnings"] if "set_earlier_books" in w]
    assert said and "counts whole on 4110 Rent income" in said[0], late["warnings"]


def test_a_forgotten_old_invoice_typed_after_the_answer_counts_whole_and_its_card_says_so(books):
    eng, owner, _ = books
    _old_invoice(books, "QB-1201", "120.00")
    _answer(books, "yes", **YES)
    card = door.act(eng, "record_opening_position", {
        "customer_lines": [{"customer": "Initech", "amount": "80.00", "old_reference": "FORGOT-1"}]}, owner)
    assert card["kind"] == "card", card
    said = [w for w in card["warnings"] if "set_earlier_books" in w]
    assert said and "4110 Rent income" in said[0] and "counts whole" in said[0], card["warnings"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    _on(books, "2026-10-20", "record_payment", {"customer": "Initech", "amount": "80.00", "date": "2026-10-20"})
    assert _leaves(_pl(books)) == {"4110": "80.00"}


def test_the_tables_of_the_answer_are_there_on_old_books(engine):
    """Core revision 0051 only adds the two tables: books of revision 0050 keep every row and hold no answer."""
    from sqlalchemy import inspect, text

    from erpclaw_core.migrate import core_head, core_revisions, upgrade

    assert core_head() == "0051" and "0051" in core_revisions()
    drop_everything(engine)
    with engine.begin() as conn:
        if IS_SQLITE_RUN:  # file books are built at the head shape from the models
            upgrade(conn)
        else:
            upgrade(conn, "0050")
            assert "earlier_books" not in inspect(conn).get_table_names()
            upgrade(conn, "0051")
        names = inspect(conn).get_table_names()
        assert "earlier_books" in names and "earlier_books_item" in names
        assert {c["name"] for c in inspect(conn).get_columns("earlier_books")} == {
            "id", "company_id", "seq", "basis", "income_account_id", "cost_account_id", "wage_account_id",
            "answered_by", "answered_on", "created_at", "card_key"}
        assert {c["name"] for c in inspect(conn).get_columns("earlier_books_item")} == {
            "id", "company_id", "answer_id", "kind", "item_id", "currency", "tax", "left_out"}
        assert conn.execute(text("SELECT count(*) FROM earlier_books")).scalar_one() == 0


CHANGE_WARNING = "Cash reports of all days since 1 Jan 2025 change."


def test_a_no_with_no_answer_before_it_changes_no_report_and_warns_of_none(books):
    """"No" is what the reports do without an answer, so no figure changes and the card says nothing of it."""
    _file_move(books)
    card = _signed(books, earlier_books="no")
    assert CHANGE_WARNING not in card["warnings"]
    assert ("Earlier books", "not on the cash basis") in _rows(card)


def test_a_no_after_a_yes_changes_the_reports_and_still_warns(books):
    eng, owner, _ = books
    _file_move(books)
    _answer(books, "yes", **YES)
    card = door.act(eng, "set_earlier_books", {"earlier_books": "no"}, owner)
    assert card["kind"] == "card", card
    assert CHANGE_WARNING in card["warnings"]


def test_a_yes_with_no_answer_before_it_still_warns(books):
    eng, owner, _ = books
    _file_move(books)
    card = door.act(eng, "set_earlier_books", {"earlier_books": "yes", **YES}, owner)
    assert card["kind"] == "card", card
    assert CHANGE_WARNING in card["warnings"]
