"""Invoice a foreign customer in their money, through the door on made-up books."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_sales import tables as t

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"
INVOICE_DAY = "2026-11-05"


def _setup(monkeypatch, eng, name="Foreign Invoice Co"):
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": name, "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    for action, fields in (("add_customer", {"name": CUSTOMER}),
                           ("add_item", {"name": "Checkup", "price": "50.00"}),
                           ("add_item", {"name": "Cleaning", "price": "50.00"})):
        card = door.act(eng, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    return owner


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
        owner = _setup(monkeypatch, eng)
        card = door.act(eng, "set_exchange_rate",
                        {"currency": "EUR", "rate": "1.085", "date": INVOICE_DAY}, owner)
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
        owner = _setup(monkeypatch, eng, "No Rate Co")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _invoice(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.number == number)).mappings().one())


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: (r["number"], r["name"]) for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], accounts


def _create(eng, owner, fields, day=INVOICE_DAY, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, "create_invoice", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def test_stored_rate_card_and_posting(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.085 USD (stored 5 Nov 2026)"
    assert rows["Total"] == "800.00 EUR = 868.00 USD"
    assert rows["Item"] == "1 x Checkup @ 800.00 = 800.00 EUR = 868.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +800.00 EUR = 868.00 USD",
        "Sales +800.00 EUR = 868.00 USD"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        f"Saved and submitted invoice {posted['data']['number']} for Berlin Dental: "
        "800.00 EUR = 868.00 USD, due 05 Dec 2026.")
    assert posted["data"] == {"number": posted["data"]["number"], "total": "800.00",
                              "currency": "EUR", "rate": "1.085"}
    assert [(a["what"], a["value"], a["currency"]) for a in posted["amounts"]] == [
        ("total", "868.00", "USD")]
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["currency"] == "EUR"
    assert format(inv["rate"], "f") == "1.085"
    assert inv["functional_currency"] == "USD"
    assert inv["functional_total"] == Decimal("868.00")
    assert inv["functional_outstanding"] == Decimal("868.00")
    assert inv["outstanding"] == Decimal("800.00")
    _, lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 2
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    assert (by_account["1200"]["debit"], by_account["1200"]["currency"],
            by_account["1200"]["functional_debit"], by_account["1200"]["rate"]) == (
        Decimal("800.00"), "EUR", Decimal("868.00"), Decimal("1.085"))
    assert by_account["1200"]["party_id"] is not None
    assert (by_account["4100"]["credit"], by_account["4100"]["currency"],
            by_account["4100"]["functional_credit"]) == (
        Decimal("800.00"), "EUR", Decimal("868.00"))


def test_custom_rate(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR", "rate": "1.09"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Rate"] == "1 EUR = 1.09 USD (custom)"
    assert rows["Total"] == "800.00 EUR = 872.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["rate"] == "1.09"
    assert "800.00 EUR = 872.00 USD" in posted["text"]
    inv = _invoice(eng, posted["data"]["number"])
    assert format(inv["rate"], "f") == "1.09"
    assert inv["functional_total"] == Decimal("872.00")
    assert inv["functional_outstanding"] == Decimal("872.00")


def test_no_rate_refusal(books_no_rate, monkeypatch):
    eng, owner = books_no_rate
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, owner)
    assert (out["kind"], out["code"], out["text"], out["next_action"]) == (
        "refusal", "no_rate", "No rate for EUR on 5 Nov 2026.", "set_exchange_rate"), out


def test_home_invoice_with_rate_refused_and_without_unchanged(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "50.00"}],
        "currency": "USD", "rate": "2"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "same_currency_rate", "The invoice is in USD, so its rate is 1."), out
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "2", "rate": "50.00"}]}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert "Currency" not in rows and "Rate" not in rows
    assert rows["Item"] == "2 x Checkup @ 50.00 = 100.00"
    assert rows["Total"] == "100.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +100.00", "Sales +100.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": posted["data"]["number"], "total": "100.00"}
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["currency"] == "USD" and inv["rate"] is None
    assert inv["functional_total"] == Decimal("100.00")
    assert inv["functional_outstanding"] == Decimal("100.00")
    _, lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 2
    assert {(accounts[r["account_id"]][0], r["currency"]) for r in lines} == {
        ("1200", "USD"), ("4100", "USD")}
    spelled = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "50.00"}],
        "currency": "usd", "rate": "1.00"}, owner)
    assert spelled["kind"] == "card", spelled
    done = door.approve(eng, spelled["card_id"], spelled["digest"], owner)
    assert done["kind"] == "posted", done
    assert _invoice(eng, done["data"]["number"])["rate"] is None


def test_rounding_remainder_posts_to_6810(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "50.00"},
                  {"item": "Cleaning", "quantity": "1", "rate": "50.00"}],
        "currency": "EUR", "rate": "3.33333333"}, owner)
    assert card["kind"] == "card", card
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +100.00 EUR = 333.33 USD",
        "Sales +50.00 EUR = 166.67 USD",
        "Sales +50.00 EUR = 166.67 USD",
        "Realized Exchange Gain/Loss (6810) +0.01"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv = _invoice(eng, posted["data"]["number"])
    _, lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 4
    by_account: dict[str, list] = {}
    for r in lines:
        by_account.setdefault(accounts[r["account_id"]][0], []).append(r)
    assert (by_account["1200"][0]["debit"], by_account["1200"][0]["functional_debit"]) == (
        Decimal("100.00"), Decimal("333.33"))
    assert [(r["credit"], r["functional_credit"]) for r in by_account["4100"]] == [
        (Decimal("50.00"), Decimal("166.67")), (Decimal("50.00"), Decimal("166.67"))]
    assert (by_account["6810"][0]["debit"], by_account["6810"][0]["currency"]) == (
        Decimal("0.01"), "USD")


def test_draft_submit_keeps_stored_rate(books, monkeypatch):
    eng, owner = books
    _, draft = _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR", "submit": False}, monkeypatch=monkeypatch)
    number = draft["data"]["number"]
    assert "Saved draft invoice" in draft["text"]
    assert draft["data"] == {"number": number, "total": "800.00", "currency": "EUR", "rate": "1.085"}
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-10")
    card = door.act(eng, "set_exchange_rate",
                    {"currency": "EUR", "rate": "1.09", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    card = door.act(eng, "submit_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.085 USD (stored 5 Nov 2026)"
    assert rows["Total"] == "800.00 EUR = 868.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        f"Submitted invoice {number} for Berlin Dental: 800.00 EUR = 868.00 USD, due 05 Dec 2026.")
    inv = _invoice(eng, number)
    assert inv["status"] == "submitted"
    assert inv["functional_outstanding"] == Decimal("868.00")
    _, lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    by_account = {accounts[r["account_id"]][0]: r for r in lines}
    assert by_account["1200"]["functional_debit"] == Decimal("868.00")
    assert by_account["4100"]["functional_credit"] == Decimal("868.00")


def test_list_invoices_totals_per_currency(books, monkeypatch):
    eng, owner = books
    _, eur = _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, monkeypatch=monkeypatch)
    _, usd = _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "2", "rate": "50.00"}]}, monkeypatch=monkeypatch)
    assert eur["data"]["number"] != usd["data"]["number"]
    out = door.act(eng, "list_invoices", {}, owner)
    assert out["kind"] == "read", out
    eur_line = "Submitted invoices total 800.00 EUR, still to collect 800.00 EUR."
    usd_line = "Submitted invoices total 100.00 USD, still to collect 100.00 USD."
    assert eur_line in out["text"]
    assert usd_line in out["text"]
    assert out["text"].index(eur_line) < out["text"].index(usd_line)
    assert "900.00" not in out["text"]
    assert [(a["what"], a["value"], a["currency"]) for a in out["amounts"][:4]] == [
        ("total", "800.00", "EUR"), ("outstanding", "800.00", "EUR"),
        ("total", "100.00", "USD"), ("outstanding", "100.00", "USD")]
    assert eur["data"]["number"] in out["text"] and usd["data"]["number"] in out["text"]


def test_credit_note_refused_and_cancel_mirrors(books, monkeypatch):
    eng, owner = books
    _, eur = _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, monkeypatch=monkeypatch)
    number = eur["data"]["number"]
    out = door.act(eng, "create_credit_note", {"invoice": number, "everything": True}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_credit_unsupported",
        "A credit note on a foreign invoice is not in ERPClaw yet."), out
    inv = _invoice(eng, number)
    _, original, _ = _entries(eng, "sales_invoice", inv["id"])
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    card = door.act(eng, "cancel_invoice", {"invoice": number}, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    cancelled = _invoice(eng, number)
    assert cancelled["status"] == "cancelled"
    assert cancelled["outstanding"] == Decimal("0.00")
    assert cancelled["functional_outstanding"] == Decimal("0.00")
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        orig_posting = ledger.posting_for_voucher(ctx, "sales_invoice", inv["id"])
        rev_posting = conn.execute(select(m.posting).where(
            m.posting.c.reverses_posting_id == orig_posting["id"])).mappings().one()
        rev_lines = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == rev_posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
    assert len(rev_lines) == len(original) == 2
    for o, v in zip(sorted(original, key=lambda r: r["line_no"]),
                    sorted(rev_lines, key=lambda r: r["line_no"])):
        assert (v["account_id"], v["party_id"], v["currency"], v["rate"]) == (
            o["account_id"], o["party_id"], o["currency"], o["rate"])
        assert (v["debit"], v["credit"], v["functional_debit"], v["functional_credit"]) == (
            o["credit"], o["debit"], o["functional_credit"], o["functional_debit"])


def test_sales_metric_sums_functional(books, monkeypatch):
    eng, owner = books
    _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR"}, monkeypatch=monkeypatch)
    _create(eng, owner, {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "2", "rate": "50.00"}]}, monkeypatch=monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = door.act(eng, "get_metric", {"metric": "sales"}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["value"] == "968.00", out
    top = door.act(eng, "get_metric", {"metric": "top_customers"}, owner)
    assert top["kind"] == "read", top
    assert top["data"]["value"] == "968.00", top
    assert [(r["name"], r["value"]) for r in top["data"]["rows"]] == [(CUSTOMER, "968.00")]


def test_foreign_invoice_with_vat(books, monkeypatch):
    eng, owner = books
    card = door.act(eng, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "50.00", "taxes": ["VAT"]},
                  {"item": "Cleaning", "quantity": "1", "rate": "50.00", "taxes": ["VAT"]}],
        "currency": "EUR", "rate": "3.33333333"}, owner)
    assert card["kind"] == "card", card
    tax_rows = [row["value"] for row in card["rows"] if row["label"] == "Tax"]
    assert tax_rows == ["VAT on 100.00 EUR = 66.67 USD"], tax_rows
    assert _rows(card)["Total"] == "120.00 EUR = 400.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Accounts Receivable (Berlin Dental) +120.00 EUR = 400.00 USD",
        "Sales +50.00 EUR = 166.67 USD",
        "Sales +50.00 EUR = 166.67 USD",
        "VAT +20.00 EUR = 66.67 USD",
        "Realized Exchange Gain/Loss (6810) +0.01"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    inv = _invoice(eng, posted["data"]["number"])
    assert inv["total"] == Decimal("120.00")
    assert inv["functional_total"] == Decimal("400.00")
    _, lines, accounts = _entries(eng, "sales_invoice", inv["id"])
    assert len(lines) == 5
    by_account: dict[str, list] = {}
    for r in lines:
        by_account.setdefault(accounts[r["account_id"]][0], []).append(r)
    assert [(r["credit"], r["functional_credit"]) for r in by_account["4100"]] == [
        (Decimal("50.00"), Decimal("166.67")), (Decimal("50.00"), Decimal("166.67"))]
    vat = [r for rs in by_account.values() for r in rs
           if accounts[r["account_id"]][1].startswith("Tax payable") or
           "VAT" in accounts[r["account_id"]][1]]
    assert len(vat) == 1
    assert (vat[0]["credit"], vat[0]["functional_credit"]) == (Decimal("20.00"), Decimal("66.67"))
    assert (by_account["1200"][0]["debit"], by_account["1200"][0]["functional_debit"]) == (
        Decimal("120.00"), Decimal("400.00"))
    assert (by_account["6810"][0]["debit"], by_account["6810"][0]["currency"]) == (
        Decimal("0.01"), "USD")


def test_invoice_refusals(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "10.00"}],
        "currency": "XXX"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "unknown_currency", "ERPClaw knows no currency XXX."), out
    for bad in ("0", "1.000000001", "-1.5", "many"):
        out = door.act(eng, "create_invoice", {
            "customer": CUSTOMER,
            "items": [{"item": "Checkup", "quantity": "1", "rate": "10.00"}],
            "currency": "EUR", "rate": bad}, owner)
        assert (out["kind"], out["code"], out["text"]) == (
            "refusal", "bad_rate", "A rate is positive with at most 8 decimals."), (bad, out)
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1"}],
        "currency": "EUR"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "rate_missing", "Name the rate for Checkup in EUR."), out
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "order": "SO-2026-00001", "currency": "EUR"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "order_foreign", "An invoice for a sales order is in books currency."), out
    out = door.act(eng, "create_invoice", {
        "customer": CUSTOMER, "order": "SO-2026-00001", "rate": "1.085"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "order_foreign"), out
