"""Submit a foreign draft bill; list bills in more than one currency, through the door."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.payable_tables import supplier_payable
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
def home_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        card = door.act(eng, "set_up_company", {
            "name": "Home Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for name in ("City Power", "landlord"):
            card = door.act(eng, "add_supplier", {"name": name}, owner)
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


def _record(eng, owner, fields):
    card = door.act(eng, "record_bill", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def test_submit_foreign_draft_uses_stored_rate(books):
    eng, owner = books
    _, draft = _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": BILL_DATE, "currency": "EUR", "submit": False})
    number = draft["data"]["number"]
    assert _bill(eng, number)["status"] == "draft"
    card = door.act(eng, "set_exchange_rate",
                    {"currency": "EUR", "rate": "1.09", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.085 USD (stored 5 Nov 2026)"
    assert rows["Total"] == "800.00 EUR = 868.00 USD"
    assert rows["Electricity"] == "800.00 EUR = 868.00 USD"
    assert rows["Owed to this supplier after this bill"] == "868.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Electricity (6200) +800.00 EUR = 868.00 USD",
        "Accounts Payable (Berlin Supplier) +800.00 EUR = 868.00 USD"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        f"Submitted bill {number} for Berlin Supplier: 800.00 EUR = 868.00 USD, due 05 Dec 2026.")
    assert posted["data"] == {"number": number, "total": "800.00"}
    assert [(a["what"], a["value"], a["currency"]) for a in posted["amounts"]] == [
        ("total", "868.00", "USD")]
    bill = _bill(eng, number)
    assert bill["status"] == "submitted"
    _, lines, accounts = _entries(eng, "supplier_bill", bill["id"])
    assert len(lines) == 2
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    expense = by_account["6200"]
    assert (expense["debit"], expense["currency"], expense["functional_debit"]) == (
        Decimal("800.00"), "EUR", Decimal("868.00"))
    payable = by_account["2100"]
    assert (payable["credit"], payable["currency"], payable["functional_credit"]) == (
        Decimal("800.00"), "EUR", Decimal("868.00"))
    assert payable["party_id"] is not None
    item = _payable(eng, number)
    assert item["outstanding"] == Decimal("800.00")
    assert item["functional_outstanding"] == Decimal("868.00")


def test_submit_custom_rate_draft(books):
    eng, owner = books
    _, draft = _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": BILL_DATE, "currency": "EUR", "rate": "1.09", "submit": False})
    number = draft["data"]["number"]
    card = door.act(eng, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Rate"] == "1 EUR = 1.09 USD (custom)"
    assert rows["Total"] == "800.00 EUR = 872.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "800.00 EUR = 872.00 USD" in posted["text"]
    bill = _bill(eng, number)
    _, lines, accounts = _entries(eng, "supplier_bill", bill["id"])
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    assert by_account["6200"]["functional_debit"] == Decimal("872.00")
    assert by_account["2100"]["functional_credit"] == Decimal("872.00")


def test_submit_foreign_draft_posts_remainder(books):
    eng, owner = books
    _, draft = _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "50.00"},
                  {"account": "Phone", "amount": "50.00"}],
        "date": BILL_DATE, "currency": "EUR", "rate": "3.33333333", "submit": False})
    number = draft["data"]["number"]
    card = door.act(eng, "submit_bill", {"bill": number}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Total"] == "100.00 EUR = 333.33 USD"
    assert [b["text"] for b in card["books"]] == [
        "Electricity (6200) +50.00 EUR = 166.67 USD",
        "Phone (6210) +50.00 EUR = 166.67 USD",
        "Accounts Payable (Berlin Supplier) +100.00 EUR = 333.33 USD",
        "Realized Exchange Gain/Loss (6810) +0.01"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    bill = _bill(eng, number)
    _, lines, accounts = _entries(eng, "supplier_bill", bill["id"])
    assert len(lines) == 4
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    assert by_account["6810"]["credit"] == Decimal("0.01")


def test_list_bills_totals_per_currency(books):
    eng, owner = books
    _, eur = _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": BILL_DATE, "currency": "EUR"})
    _, usd = _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Phone", "amount": "250.00"}],
        "date": "2026-11-10"})
    assert eur["data"]["number"] != usd["data"]["number"]
    out = door.act(eng, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    assert out["data"] == {"count": 2, "supplier_name": None}
    eur_line = "Submitted bills total 800.00 EUR, still owed 800.00 EUR."
    usd_line = "Submitted bills total 250.00 USD, still owed 250.00 USD."
    assert eur_line in out["text"]
    assert usd_line in out["text"]
    assert out["text"].index(eur_line) < out["text"].index(usd_line)
    assert "1,050.00" not in out["text"]
    assert "1050.00" not in out["text"]
    assert [(a["what"], a["value"], a["currency"]) for a in out["amounts"][:4]] == [
        ("total", "800.00", "EUR"), ("outstanding", "800.00", "EUR"),
        ("total", "250.00", "USD"), ("outstanding", "250.00", "USD")]
    assert eur["data"]["number"] in out["text"] and usd["data"]["number"] in out["text"]


def test_home_draft_submit_and_list_unchanged(home_books):
    eng, owner = home_books
    card = door.act(eng, "record_bill", {
        "supplier": "City Power", "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": "2026-11-10", "due_date": "2026-12-10", "submit": False}, owner)
    assert card["kind"] == "card", card
    draft = door.approve(eng, card["card_id"], card["digest"], owner)
    assert draft["kind"] == "posted", draft
    card = door.act(eng, "submit_bill", {"bill": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Submit a draft supplier bill"
    assert [(r["label"], r["value"]) for r in card["rows"]] == [
        ("Company", "Home Co"), ("Bill", "BILL-2026-00001"), ("Supplier", "City Power"),
        ("Date", "10 Nov 2026"), ("Due", "10 Dec 2026"), ("Electricity", "250.00"),
        ("Total", "250.00 USD"), ("Owed to this supplier after this bill", "250.00 USD")]
    assert [(b["text"], b["amount"]) for b in card["books"]] == [
        ("Electricity (6200) +250.00", "250.00"),
        ("Accounts Payable (City Power) +250.00", "250.00")]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        "Submitted bill BILL-2026-00001 for City Power: 250.00 USD, due 10 Dec 2026.")
    assert posted["data"] == {"number": "BILL-2026-00001", "total": "250.00"}
    assert posted["amounts"] == [
        {"what": "total", "of": "BILL-2026-00001", "value": "250.00", "currency": "USD"}]
    assert posted["ledger"][0]["lines"] == [
        {"account": "6200", "name": "Electricity", "side": "debit",
         "amount": "250.00", "party": None},
        {"account": "2100", "name": "Accounts Payable", "side": "credit",
         "amount": "250.00", "party": "City Power"}]
    card = door.act(eng, "record_bill", {
        "supplier": "landlord", "lines": [{"account": "Rent", "amount": "1200.00"}],
        "date": "2026-10-01", "due_date": "2026-11-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(eng, "pay_supplier", {"supplier": "landlord", "amount": "500.00"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    out = door.act(eng, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    assert out["text"] == (
        "Open bills: 2. Submitted bills total 1,450.00 USD, still owed 950.00 USD, "
        "700.00 USD of it overdue.\n"
        "  BILL-2026-00002  01 Oct 2026  landlord                1,200.00  "
        "outstanding     700.00  OVERDUE\n"
        "  BILL-2026-00001  10 Nov 2026  City Power                250.00  "
        "outstanding     250.00  unpaid")
    assert out["amounts"] == [
        {"what": "total", "of": None, "value": "1450.00", "currency": "USD"},
        {"what": "outstanding", "of": None, "value": "950.00", "currency": "USD"},
        {"what": "outstanding", "of": None, "value": "700.00", "currency": "USD"},
        {"what": "invoice_total", "of": "BILL-2026-00002", "value": "1200.00", "currency": "USD"},
        {"what": "invoice_outstanding", "of": "BILL-2026-00002", "value": "700.00", "currency": "USD"},
        {"what": "invoice_total", "of": "BILL-2026-00001", "value": "250.00", "currency": "USD"},
        {"what": "invoice_outstanding", "of": "BILL-2026-00001", "value": "250.00", "currency": "USD"}]
    everything = door.act(eng, "list_bills", {"status": "all"}, owner)
    assert everything["text"] == out["text"].replace("Open bills: 2.", "All bills: 2.", 1)


def test_list_bills_overdue_stays_per_currency(books):
    eng, owner = books
    _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": "2026-11-05", "due_date": "2026-11-10", "currency": "EUR"})
    _record(eng, owner, {
        "supplier": SUPPLIER,
        "lines": [{"account": "Phone", "amount": "250.00"}],
        "date": "2026-11-10"})
    out = door.act(eng, "list_bills", {}, owner)
    assert out["kind"] == "read", out
    assert "Submitted bills total 800.00 EUR, still owed 800.00 EUR, 800.00 EUR of it overdue." in out["text"]
    assert "Submitted bills total 250.00 USD, still owed 250.00 USD." in out["text"]
    assert "OVERDUE" in out["text"]
