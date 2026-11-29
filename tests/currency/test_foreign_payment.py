"""Take payment for a foreign invoice, with gain or loss, through the door on made-up books."""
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
PAY_DAY = "2026-11-10"


def _setup(monkeypatch, eng, name="Foreign Payment Co"):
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
        for rate, day in (("1.085", INVOICE_DAY), ("1.09", PAY_DAY)):
            card = door.act(eng, "set_exchange_rate",
                            {"currency": "EUR", "rate": rate, "date": day}, owner)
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
        owner = _setup(monkeypatch, eng, "No Rate Pay Co")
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


def _payment(eng, number):
    with eng.connect() as conn:
        return dict(conn.execute(select(t.payment).where(
            t.payment.c.number == number)).mappings().one())


def _entries(eng, voucher_type, voucher_id):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        accounts = {r["id"]: (r["number"], r["name"]) for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], accounts


def _make_invoice(eng, owner, monkeypatch, total="800.00", rate=None, day=INVOICE_DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    fields = {"customer": CUSTOMER,
              "items": [{"item": "Checkup", "quantity": "1", "rate": total}],
              "currency": "EUR"}
    if rate is not None:
        fields["rate"] = rate
    card = door.act(eng, "create_invoice", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted["data"]["number"]


def test_full_payment_gain_posts_four_lines(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {
        "invoice": number, "amount": "800.00", "currency": "EUR"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.09 USD (stored 10 Nov 2026)"
    assert rows["Amount received"] == "800.00 EUR = 872.00 USD"
    assert rows["Exchange gain"] == "4.00 USD"
    assert [b["text"] for b in card["books"]] == [
        "Bank (1100 Bank) +872.00",
        "Accounts Receivable (Berlin Dental) -800.00 EUR = 872.00 USD",
        "Accounts Receivable (Berlin Dental) +4.00",
        "Realized Exchange Gain/Loss (6810) -4.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "800.00 EUR = 872.00 USD" in posted["text"]
    assert "with an exchange gain of 4.00 USD" in posted["text"]
    assert posted["data"] == {"number": posted["data"]["number"], "amount": "800.00",
                              "currency": "EUR", "rate": "1.09", "exchange_gain": "4.00"}
    assert posted["amounts"][0] == {"what": "amount", "of": posted["data"]["number"],
                                    "value": "872.00", "currency": "USD"}
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")
    assert inv["status"] == "paid"
    pay = _payment(eng, posted["data"]["number"])
    assert pay["currency"] == "EUR"
    assert format(pay["rate"], "f") == "1.09"
    _, lines, accounts = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 4
    by_no = [(accounts[r["account_id"]][0], r["debit"], r["credit"],
              r["currency"], r["functional_debit"], r["functional_credit"]) for r in lines]
    assert by_no[0] == ("1100", Decimal("872.00"), Decimal("0.00"), "USD",
                        Decimal("872.00"), Decimal("0.00"))
    assert by_no[1][0] == "1200" and by_no[1][3] == "EUR"
    assert (lines[1]["credit"], lines[1]["functional_credit"], lines[1]["rate"]) == (
        Decimal("800.00"), Decimal("872.00"), Decimal("1.09"))
    assert lines[1]["party_id"] is not None
    assert by_no[2] == ("1200", Decimal("4.00"), Decimal("0.00"), "USD",
                        Decimal("4.00"), Decimal("0.00"))
    assert by_no[3] == ("6810", Decimal("0.00"), Decimal("4.00"), "USD",
                        Decimal("0.00"), Decimal("4.00"))


def test_full_payment_loss_posts_mirror_gain(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {
        "invoice": number, "amount": "800.00", "rate": "1.08"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.08 USD (custom)"
    assert rows["Amount received"] == "800.00 EUR = 864.00 USD"
    assert rows["Exchange loss"] == "4.00 USD"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert "with an exchange loss of 4.00 USD" in posted["text"]
    assert posted["data"]["exchange_loss"] == "4.00"
    assert posted["data"]["rate"] == "1.08"
    pay = _payment(eng, posted["data"]["number"])
    _, lines, accounts = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 4
    by_no = [(accounts[r["account_id"]][0], r["debit"], r["credit"]) for r in lines]
    assert by_no[0] == ("1100", Decimal("864.00"), Decimal("0.00"))
    assert by_no[1] == ("1200", Decimal("0.00"), Decimal("800.00"))
    assert (lines[1]["functional_credit"], lines[1]["rate"]) == (Decimal("864.00"), Decimal("1.08"))
    assert by_no[2] == ("1200", Decimal("0.00"), Decimal("4.00"))
    assert by_no[3] == ("6810", Decimal("4.00"), Decimal("0.00"))
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")


def test_part_payments_split_gain(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {
        "invoice": number, "amount": "320.00"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Exchange gain"] == "1.60 USD"
    first = door.approve(eng, card["card_id"], card["digest"], owner)
    assert first["kind"] == "posted", first
    assert first["data"]["exchange_gain"] == "1.60"
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("480.00")
    assert inv["functional_outstanding"] == Decimal("520.80")
    assert inv["status"] == "partly_paid"
    pay = _payment(eng, first["data"]["number"])
    _, lines, _ = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 4
    assert (lines[0]["debit"], lines[1]["functional_credit"]) == (Decimal("348.80"), Decimal("348.80"))
    card2 = door.act(eng, "record_payment", {
        "invoice": number, "amount": "480.00"}, owner)
    assert card2["kind"] == "card", card2
    assert _rows(card2)["Exchange gain"] == "2.40 USD"
    second = door.approve(eng, card2["card_id"], card2["digest"], owner)
    assert second["kind"] == "posted", second
    assert second["data"]["exchange_gain"] == "2.40"
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")
    assert inv["status"] == "paid"


def test_rounding_dust_absorbed_in_closing_gain(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch, total="100.00", rate="3.33333333")
    inv = _invoice(eng, number)
    assert inv["functional_total"] == Decimal("333.33")
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {
        "invoice": number, "amount": "50.00", "rate": "3.33333333"}, owner)
    assert card["kind"] == "card", card
    assert "Exchange gain" not in _rows(card) and "Exchange loss" not in _rows(card)
    first = door.approve(eng, card["card_id"], card["digest"], owner)
    assert first["kind"] == "posted", first
    assert "exchange_gain" not in first["data"] and "exchange_loss" not in first["data"]
    pay = _payment(eng, first["data"]["number"])
    _, lines, _ = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 2
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("50.00")
    assert inv["functional_outstanding"] == Decimal("166.66")
    card2 = door.act(eng, "record_payment", {
        "invoice": number, "amount": "50.00", "rate": "3.33333333"}, owner)
    assert card2["kind"] == "card", card2
    assert _rows(card2)["Exchange gain"] == "0.01 USD"
    second = door.approve(eng, card2["card_id"], card2["digest"], owner)
    assert second["kind"] == "posted", second
    assert second["data"]["exchange_gain"] == "0.01"
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")
    pay2 = _payment(eng, second["data"]["number"])
    _, lines2, accounts = _entries(eng, "sales_payment", pay2["id"])
    assert len(lines2) == 4
    assert [(accounts[r["account_id"]][0], r["debit"], r["credit"]) for r in lines2] == [
        ("1100", Decimal("166.67"), Decimal("0.00")),
        ("1200", Decimal("0.00"), Decimal("50.00")),
        ("1200", Decimal("0.01"), Decimal("0.00")),
        ("6810", Decimal("0.00"), Decimal("0.01"))]


def test_payment_refusals(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    out = door.act(eng, "record_payment", {
        "invoice": number, "amount": "10.00", "currency": "USD"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "currency_mismatch",
        f"Invoice {number} is in EUR; this payment is in USD."), out
    out = door.act(eng, "record_payment", {
        "customer": CUSTOMER, "amount": "10.00", "currency": "EUR"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "foreign_needs_invoice",
        "Name the invoice to pay it in another currency."), out
    out = door.act(eng, "record_payment", {
        "customer": CUSTOMER, "amount": "10.00", "rate": "1.09"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "foreign_needs_invoice"), out
    out = door.act(eng, "record_payment", {
        "invoice": number, "amount": "10.00", "currency": "XXX"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "unknown_currency", "ERPClaw knows no currency XXX."), out
    for bad in ("0", "1.000000001", "-1.5", "many"):
        out = door.act(eng, "record_payment", {
            "invoice": number, "amount": "10.00", "rate": bad}, owner)
        assert (out["kind"], out["code"], out["text"]) == (
            "refusal", "bad_rate", "A rate is positive with at most 8 decimals."), (bad, out)


def test_payment_missing_rate(books_no_rate, monkeypatch):
    eng, owner = books_no_rate
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "1", "rate": "800.00"}],
        "currency": "EUR", "rate": "1.085"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    out = door.act(eng, "record_payment", {"invoice": number, "amount": "10.00"}, owner)
    assert (out["kind"], out["code"], out["text"], out["next_action"]) == (
        "refusal", "no_rate", "No rate for EUR on 10 Nov 2026.", "set_exchange_rate"), out


def test_home_payment_unchanged(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    card = door.act(eng, "create_invoice", {
        "customer": CUSTOMER,
        "items": [{"item": "Checkup", "quantity": "2", "rate": "50.00"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    number = posted["data"]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {"invoice": number, "amount": "100.00"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert "Currency" not in rows and "Rate" not in rows
    assert "Exchange gain" not in rows and "Exchange loss" not in rows
    assert rows["Amount received"] == "100.00 USD"
    assert rows["Applied to"] == f"{number} (100.00 of 100.00 outstanding), now paid"
    assert [b["text"] for b in card["books"]] == ["Bank (1100 Bank) +100.00",
                                                 "Accounts Receivable (Berlin Dental) -100.00"]
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"] == {"number": done["data"]["number"], "amount": "100.00"}
    assert "EUR" not in done["text"] and "exchange" not in done["text"].lower()
    pay = _payment(eng, done["data"]["number"])
    assert pay["currency"] == "USD" and pay["rate"] is None
    _, lines, accounts = _entries(eng, "sales_payment", pay["id"])
    assert len(lines) == 2
    assert {(accounts[r["account_id"]][0], r["currency"]) for r in lines} == {
        ("1100", "USD"), ("1200", "USD")}
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("0.00")
    assert inv["functional_outstanding"] == Decimal("0.00")


def test_reverse_restores_both_figures_and_mirrors_gain(books, monkeypatch):
    eng, owner = books
    number = _make_invoice(eng, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", PAY_DAY)
    card = door.act(eng, "record_payment", {"invoice": number, "amount": "800.00"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    pay = _payment(eng, posted["data"]["number"])
    _, original, _ = _entries(eng, "sales_payment", pay["id"])
    assert len(original) == 4
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    card = door.act(eng, "reverse_payment", {"payment": pay["number"]}, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    inv = _invoice(eng, number)
    assert inv["outstanding"] == Decimal("800.00")
    assert inv["functional_outstanding"] == Decimal("868.00")
    assert inv["status"] == "submitted"
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        orig_posting = ledger.posting_for_voucher(ctx, "sales_payment", pay["id"])
        rev_posting = conn.execute(select(m.posting).where(
            m.posting.c.reverses_posting_id == orig_posting["id"])).mappings().one()
        rev_lines = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == rev_posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
    assert len(rev_lines) == 4
    for o, v in zip(sorted(original, key=lambda r: r["line_no"]),
                    sorted(rev_lines, key=lambda r: r["line_no"])):
        assert (v["account_id"], v["party_id"], v["currency"], v["rate"]) == (
            o["account_id"], o["party_id"], o["currency"], o["rate"])
        assert (v["debit"], v["credit"], v["functional_debit"], v["functional_credit"]) == (
            o["credit"], o["debit"], o["functional_credit"], o["functional_debit"])
