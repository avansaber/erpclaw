"""recategorize_transaction on a foreign line mirrors its money.

Review example: books USD, sales line 800.00 EUR at 1.085 (functional 868.00
USD) moved from 4100 to 4200. The mirror must carry the line's currency, rate
and functional amounts, as core ledger _reversal_of does: 4100 keeps no stray
68.00 USD and 4200 gains the full 868.00 USD sale.

The line comes from a direct foreign posting (a number-like voucher id, as
the direct test postings): a real foreign invoice keeps its lines now
(document_has_undo).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger, setup
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

TODAY = "2026-11-15"
CUSTOMER = "Berlin Dental"
INVOICE_DAY = "2026-11-05"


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
            "name": "Foreign Recat Co", "currency": "USD",
            "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        for action, fields in (("add_customer", {"name": CUSTOMER}),
                               ("add_item", {"name": "Checkup", "price": "50.00"})):
            card = door.act(eng, action, fields, owner)
            assert card["kind"] == "card", card
            assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            accounts.create_account(company_ctx(conn), number="4200", name="Consulting",
                                    root="income", parent="4000", account_type=None)
        monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
        card = door.act(eng, "set_exchange_rate",
                        {"currency": "EUR", "rate": "1.085", "date": INVOICE_DAY}, owner)
        assert card["kind"] == "card", card
        assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            recv = ledger.account_by_number(ctx, "1200")["id"]
            sales = ledger.account_by_number(ctx, "4100")["id"]
            party_id = conn.execute(select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id, m.party.c.kind == "customer",
                m.party.c.name == CUSTOMER)).scalar_one()
            posted_seq = ledger.post(
                ctx, date.fromisoformat(INVOICE_DAY), "sales_invoice", "INV-2026-00001",
                [ledger.Line(recv, debit=Decimal("800.00"), party_id=party_id,
                             currency="EUR", rate=Decimal("1.085")),
                 ledger.Line(sales, credit=Decimal("800.00"),
                             currency="EUR", rate=Decimal("1.085"))]).seq
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner, "INV-2026-00001", str(posted_seq)
    finally:
        drop_everything(eng)
        eng.dispose()


def _adjustment_lines(eng, number):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, "journal", number)
        rows = conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings().all()
        numbers = {r["id"]: r["number"] for r in conn.execute(select(m.account)).mappings()}
        return posting, [dict(r) for r in rows], numbers


def test_foreign_line_mirrors_currency_rate_and_functionals(books):
    eng, owner, number, seq = books
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = ledger.posting_for_voucher(ctx, "sales_invoice", number)
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).mappings()]
    assert len(entries) == 2
    assert (entries[1]["currency"], entries[1]["rate"], entries[1]["functional_credit"]) == (
        "EUR", Decimal("1.085"), Decimal("868.00"))
    card = door.act(eng, "recategorize_transaction",
                    {"voucher": seq, "line": 2, "account": "4200"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Line"] == "800.00 EUR = 868.00 USD credit on 4100 Sales"
    assert [b["text"] for b in card["books"]] == [
        "4100 Sales debit 800.00 EUR = 868.00 USD",
        "4200 Consulting credit 800.00 EUR = 868.00 USD"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        f"Moved 800.00 EUR = 868.00 USD from 4100 Sales to 4200 Consulting "
        f"({posted['data']['number']}, dated 05 Nov 2026).")
    assert posted["data"] == {"number": posted["data"]["number"], "amount": "800.00",
                              "currency": "EUR", "rate": "1.085"}
    _, lines, numbers = _adjustment_lines(eng, posted["data"]["number"])
    assert len(lines) == 2
    by_account = {numbers[r["account_id"]]: r for r in lines}
    assert (by_account["4100"]["debit"], by_account["4100"]["currency"],
            by_account["4100"]["rate"], by_account["4100"]["functional_debit"]) == (
        Decimal("800.00"), "EUR", Decimal("1.085"), Decimal("868.00"))
    assert (by_account["4200"]["credit"], by_account["4200"]["currency"],
            by_account["4200"]["rate"], by_account["4200"]["functional_credit"]) == (
        Decimal("800.00"), "EUR", Decimal("1.085"), Decimal("868.00"))
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        src = ledger.account_by_number(ctx, "4100")["id"]
        dst = ledger.account_by_number(ctx, "4200")["id"]
        assert ledger.balance(ctx, src, date(2026, 11, 30)) == Decimal("0")
        assert ledger.balance(ctx, dst, date(2026, 11, 30)) == Decimal("-868.00")
