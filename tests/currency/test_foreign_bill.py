"""Record a foreign bill and pay a foreign supplier, through the door."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from erpclaw_purchases import tables as t

TODAY = "2026-11-15"
SUPPLIER = "Berlin Supplier"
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
        card = door.act(eng, "set_up_company", {
            "name": "Foreign Bill Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "set_exchange_rate",
                        {"currency": "EUR", "rate": "1.085", "date": BILL_DATE}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def books_no_rate(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "No Rate Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        card = door.act(eng, "add_supplier", {"name": SUPPLIER}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _bill(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.number == number)).mappings().one())


def _payable(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_number == number)).mappings().one())


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: (r["number"], r["name"]) for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], accounts


def _record_bill(eng, owner, amount="800.00", currency="EUR", rate=None, bill_date=BILL_DATE):
    fields: dict = {"supplier": SUPPLIER,
                    "lines": [{"account": "Electricity", "amount": amount}],
                    "date": bill_date, "currency": currency}
    if rate is not None:
        fields["rate"] = rate
    card = door.act(eng, "record_bill", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def test_bill_posts_foreign_with_both_figures(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": BILL_DATE, "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.085 USD (stored 5 Nov 2026)"
    assert rows["Total"] == "800.00 EUR = 868.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["currency"] == "EUR"
    assert posted["data"]["rate"] == "1.085"
    assert "800.00 EUR = 868.00 USD" in posted["text"]
    bill = _bill(eng, posted["data"]["number"])
    assert bill["currency"] == "EUR"
    assert format(bill["rate"], "f") == "1.085"
    assert bill["functional_currency"] == "USD"
    assert bill["functional_total"] == Decimal("868.00")
    item = _payable(eng, posted["data"]["number"])
    assert item["currency"] == "EUR"
    assert item["outstanding"] == Decimal("800.00")
    assert item["functional_outstanding"] == Decimal("868.00")
    _, lines, accounts = _entries(eng, "supplier_bill", bill["id"])
    assert len(lines) == 2
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    expense = by_account["6200"]
    assert (expense["debit"], expense["credit"], expense["currency"], expense["functional_debit"]) == (
        Decimal("800.00"), Decimal("0.00"), "EUR", Decimal("868.00"))
    payable = by_account["2100"]
    assert (payable["credit"], payable["currency"], payable["functional_credit"]) == (
        Decimal("800.00"), "EUR", Decimal("868.00"))
    assert payable["party_id"] is not None


def test_full_payment_books_loss(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    bill_number = billed["data"]["number"]
    card = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "800.00",
        "currency": "EUR", "rate": "1.09", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.09 USD (custom)"
    assert rows["Amount"] == "800.00 EUR = 872.00 USD"
    assert rows["Exchange loss"] == "4.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "800.00 EUR = 872.00 USD" in posted["text"]
    assert "exchange loss of 4.00 USD" in posted["text"]
    with eng.connect() as conn:
        pay = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.number == posted["data"]["number"])).mappings().one())
    assert pay["currency"] == "EUR"
    assert pay["functional_amount"] == Decimal("872.00")
    _, lines, accounts = _entries(eng, "supplier_payment", pay["id"])
    assert len(lines) == 4
    by_account = {}
    for r in lines:
        by_account.setdefault(accounts[r["account_id"]][0], []).append(r)
    bank = by_account["1100"][0]
    assert (bank["credit"], bank["currency"], bank["functional_credit"]) == (
        Decimal("872.00"), "USD", Decimal("872.00"))
    payable_lines = by_account["2100"]
    assert len(payable_lines) == 2
    main = next(r for r in payable_lines if r["currency"] == "EUR")
    assert (main["debit"], main["functional_debit"]) == (Decimal("800.00"), Decimal("872.00"))
    assert main["party_id"] is not None
    extra = next(r for r in payable_lines if r["currency"] == "USD")
    assert (extra["credit"], extra["functional_credit"]) == (Decimal("4.00"), Decimal("4.00"))
    gain = by_account["6810"][0]
    assert (gain["debit"], gain["functional_debit"]) == (Decimal("4.00"), Decimal("4.00"))
    item = _payable(eng, bill_number)
    assert item["outstanding"] == Decimal("0.00")
    assert item["functional_outstanding"] == Decimal("0.00")
    assert item["status"] == "paid"


def test_full_payment_books_gain(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    card = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "800.00",
        "currency": "EUR", "rate": "1.08", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Exchange gain"] == "4.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with eng.connect() as conn:
        pay = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.number == posted["data"]["number"])).mappings().one())
    _, lines, accounts = _entries(eng, "supplier_payment", pay["id"])
    by_account = {}
    for r in lines:
        by_account.setdefault(accounts[r["account_id"]][0], []).append(r)
    assert by_account["1100"][0]["credit"] == Decimal("864.00")
    assert by_account["6810"][0]["credit"] == Decimal("4.00")
    payable_extra = next(r for r in by_account["2100"] if r["currency"] == "USD")
    assert payable_extra["debit"] == Decimal("4.00")
    item = _payable(eng, billed["data"]["number"])
    assert item["outstanding"] == Decimal("0.00")
    assert item["functional_outstanding"] == Decimal("0.00")


def test_part_payment_then_close(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    bill_number = billed["data"]["number"]
    card = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "320.00",
        "currency": "EUR", "rate": "1.09", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Exchange loss"] == "1.60 USD"
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    item = _payable(eng, bill_number)
    assert item["outstanding"] == Decimal("480.00")
    assert item["functional_outstanding"] == Decimal("520.80")
    assert item["status"] == "open"
    card2 = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "480.00",
        "currency": "EUR", "rate": "1.09", "date": "2026-11-11"}, owner)
    assert card2["kind"] == "card", card2
    assert _rows(card2)["Exchange loss"] == "2.40 USD"
    assert door.approve(eng, card2["card_id"], card2["digest"], owner)["kind"] == "posted"
    item2 = _payable(eng, bill_number)
    assert item2["outstanding"] == Decimal("0.00")
    assert item2["functional_outstanding"] == Decimal("0.00")
    assert item2["status"] == "paid"


def test_refusals(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    assert billed["data"]["number"].startswith("BILL-")
    out = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "100.00", "currency": "USD",
        "date": "2026-11-10"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "currency_mismatch"), out
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "100.00"}],
        "date": "2026-11-06"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "100.00"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "currency_mixed", "Pay bills in one currency at a time."), out
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "currency": "XXX"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "unknown_currency"), out
    out = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "10.00", "currency": "XXX"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "unknown_currency"), out
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "currency": "EUR", "rate": "0"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "bad_rate"), out
    out = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "10.00", "currency": "EUR", "rate": "1.000000001"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "bad_rate"), out
    out = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "10.00"}],
        "date": BILL_DATE, "currency": "GBP"}, owner)
    assert (out["kind"], out["code"], out["next_action"]) == (
        "refusal", "no_rate", "set_exchange_rate"), out
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "800.00"}],
        "date": BILL_DATE, "currency": "GBP", "rate": "1.25"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "800.00", "currency": "GBP",
        "date": "2026-11-10"}, owner)
    assert (out["kind"], out["code"], out["next_action"]) == (
        "refusal", "no_rate", "set_exchange_rate"), out


def test_metrics_functional_and_home(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    assert billed["data"]["number"].startswith("BILL-")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        customer_ctx = ctx
        from erpclaw_core.masters import create_party
        create_party(customer_ctx, "customer", "Berlin Dental",
                     "billing@berlin-dental.example", "Berlin")
        conn.commit()
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        cust = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer")).scalar_one()
        a1200 = ledger.account_by_number(ctx, "1200")["id"]
        a4100 = ledger.account_by_number(ctx, "4100")["id"]
        ledger.post(ctx, date(2026, 11, 5), "sales_invoice", "invoice-eur-1", [
            ledger.Line(a1200, debit=Decimal("800.00"), party_id=cust,
                        currency="EUR", rate=Decimal("1.085")),
            ledger.Line(a4100, credit=Decimal("800.00"), currency="EUR", rate=Decimal("1.085"))])
    read = door.act(eng, "get_metric", {"metric": "receivables"}, owner)
    assert read["kind"] == "read" and read["data"]["value"] == "868.00", read
    owed = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert owed["kind"] == "read" and owed["data"]["value"] == "868.00", owed
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Phone", "amount": "100.00"}],
        "date": "2026-11-06"}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    owed2 = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert owed2["data"]["value"] == "968.00", owed2


def test_home_only_metrics_match_today(books):
    eng, owner = books
    card = door.act(eng, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert "Currency" not in _rows(card)
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": posted["data"]["number"], "total": "250.00"}
    owed = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert owed["data"]["value"] == "250.00", owed
    pay = door.act(eng, "pay_supplier", {"supplier": SUPPLIER, "amount": "250.00"}, owner)
    assert pay["kind"] == "card", pay
    assert "Currency" not in _rows(pay)
    assert door.approve(eng, pay["card_id"], pay["digest"], owner)["kind"] == "posted"
    owed2 = door.act(eng, "get_metric", {"metric": "payables"}, owner)
    assert owed2["data"]["value"] is None or owed2["data"]["value"] == "0.00" or owed2["text"].startswith("Owed"), owed2


def test_reverse_restores_both_figures(books):
    eng, owner = books
    _, billed = _record_bill(eng, owner)
    bill_number = billed["data"]["number"]
    pay = door.act(eng, "pay_supplier", {
        "supplier": SUPPLIER, "amount": "800.00",
        "currency": "EUR", "rate": "1.09", "date": "2026-11-10"}, owner)
    assert pay["kind"] == "card", pay
    paid = door.approve(eng, pay["card_id"], pay["digest"], owner)
    assert paid["kind"] == "posted", paid
    pay_number = paid["data"]["number"]
    with eng.connect() as conn:
        pay_row = dict(conn.execute(select(supplier_payment).where(
            supplier_payment.c.number == pay_number)).mappings().one())
    _, original_lines, _ = _entries(eng, "supplier_payment", pay_row["id"])
    rev = door.act(eng, "reverse_supplier_payment", {"payment": pay_number}, owner)
    assert rev["kind"] == "card", rev
    done = door.approve(eng, rev["card_id"], rev["digest"], owner)
    assert done["kind"] == "posted", done
    item = _payable(eng, bill_number)
    assert item["outstanding"] == Decimal("800.00")
    assert item["functional_outstanding"] == Decimal("868.00")
    assert item["status"] == "open"
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        orig_posting = ledger.posting_for_voucher(ctx, "supplier_payment", pay_row["id"])
        rev_posting = conn.execute(select(m.posting).where(
            m.posting.c.reverses_posting_id == orig_posting["id"])).mappings().one()
        rev_lines = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == rev_posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
    assert len(rev_lines) == len(original_lines) == 4
    for o, v in zip(sorted(original_lines, key=lambda r: r["line_no"]),
                    sorted(rev_lines, key=lambda r: r["line_no"])):
        assert (v["account_id"], v["party_id"], v["currency"], v["rate"]) == (
            o["account_id"], o["party_id"], o["currency"], o["rate"])
        assert (v["debit"], v["credit"], v["functional_debit"], v["functional_credit"]) == (
            o["credit"], o["debit"], o["functional_credit"], o["functional_debit"])
