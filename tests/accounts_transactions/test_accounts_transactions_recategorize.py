"""recategorize_transaction through door.act/door.approve, on fresh made-up
books with the test mark. Fixtures post journals directly through ledger.post.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import accounts, db, door, ledger
from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_transactions.recategorize import CONTRACT, RecategorizeTransaction


@pytest.fixture
def books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Acme Test Co")
        db.mark_demo(eng, db.EVAL_MARK)
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            accounts.create_account(ctx, number="6020", name="Travel", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="6030", name="Office Supplies", root="expense",
                                    parent="6000", account_type=None)
            accounts.create_account(ctx, number="1500", name="Equipment", root="asset",
                                    parent="1000", account_type=None)
            masters.create_party(ctx, "customer", "Hooli")
            masters.create_party(ctx, "supplier", "Copperline Metals")
        assert door.books_marked(eng) is True
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, day, voucher_type, voucher_id, spec, memo=None):
    """Post directly: spec is [(number, debit, credit, party name or None)]. Returns the seq."""
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        lines = []
        for number, debit, credit, who in spec:
            acc = ledger.account_by_number(ctx, number)
            party_id = None
            if who is not None:
                kind = "customer" if acc["account_type"] == "receivable" else "supplier"
                party_id = ctx.conn.execute(select(m.party.c.id).where(
                    m.party.c.company_id == ctx.company_id, m.party.c.kind == kind,
                    m.party.c.name == who)).scalar_one()
            lines.append(ledger.Line(acc["id"], debit=Decimal(debit), credit=Decimal(credit),
                                     party_id=party_id))
        return ledger.post(ctx, date.fromisoformat(day), voucher_type, voucher_id,
                           lines, memo=memo).seq


def posting_snapshot(eng, seq):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        posting = dict(ctx.conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.seq == seq)).mappings().one())
        entries = [dict(r) for r in ctx.conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting["id"])
            .order_by(m.ledger_entry.c.line_no)).mappings()]
    return posting, entries


def last_seq(eng):
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(select(m.posting_chain_head.c.last_seq).where(
            m.posting_chain_head.c.company_id == ctx.company_id)).scalar_one()


def travel_posting(eng):
    return post(eng, "2026-01-09", "journal", "JE-2026-00004",
                [("6020", "45.00", "0.00", None), ("1100", "0.00", "45.00", None)])


def test_recategorize_posts_adjustment_and_leaves_original_byte_identical(books):
    seq = travel_posting(books)
    before = posting_snapshot(books, seq)
    owner = door.person(books)
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Recategorize a transaction"
    assert [(r["label"], r["value"]) for r in card["rows"]] == [
        ("Company", "Acme Test Co"),
        ("Voucher", "JE-2026-00004"),
        ("Date", "09 Jan 2026"),
        ("Line", "45.00 debit on 6020 Travel"),
        ("New account", "6030 Office Supplies"),
    ]
    assert [r["amounts"] for r in card["rows"]] == [[], [], [], ["45.00"], []]
    assert card["books"] == [
        {"text": "6020 Travel credit 45.00", "amount": "45.00"},
        {"text": "6030 Office Supplies debit 45.00", "amount": "45.00"},
    ]
    assert card["warnings"] == []
    assert "business_date" not in card
    with books.connect() as conn:  # preview mints no number
        assert conn.execute(select(m.number_series)).all() == []
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == ("Moved 45.00 USD from 6020 Travel to 6030 Office Supplies "
                              "(JE-2026-00001, dated 09 Jan 2026).")
    assert posted["data"] == {"number": "JE-2026-00001", "amount": "45.00"}
    assert posted["amounts"] == [
        {"what": "amount", "of": "JE-2026-00001", "value": "45.00", "currency": "USD"}]
    assert len(posted["ledger"]) == 1
    adj = posted["ledger"][0]
    assert adj["date"] == "2026-01-09" and adj["voucher_type"] == "journal"
    assert [(ln["account"], ln["name"], ln["side"], ln["amount"], ln["party"])
            for ln in adj["lines"]] == [
        ("6020", "Travel", "credit", "45.00", None),
        ("6030", "Office Supplies", "debit", "45.00", None)]
    assert posting_snapshot(books, seq) == before
    with books.connect() as conn:
        ctx = company_ctx(conn)
        travel = ledger.account_by_number(ctx, "6020")["id"]
        supplies = ledger.account_by_number(ctx, "6030")["id"]
        assert ledger.balance(ctx, travel, date(2026, 1, 31)) == Decimal("0")
        assert ledger.balance(ctx, supplies, date(2026, 1, 31)) == Decimal("45.00")


def test_voucher_digits_look_up_the_posting_number(books):
    seq = travel_posting(books)
    card = door.act(books, "recategorize_transaction",
                    {"voucher": str(seq), "line": 1, "account": "6030"}, door.person(books))
    assert card["kind"] == "card", card
    assert card["rows"][1] == {"label": "Voucher", "value": "JE-2026-00004", "amounts": []}


def test_missing_line_with_two_movable_lines_refuses_and_never_guesses(books):
    seq = travel_posting(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": str(seq), "account": "6030"}, door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "line_unknown"


def test_missing_line_with_one_movable_line_picks_line_1(books):
    post(books, "2026-01-09", "sales_payment", "PAY-2026-00003",
         [("1100", "45.00", "0.00", None), ("1200", "0.00", "45.00", "Hooli")])
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "PAY-2026-00003", "account": "6030"}, door.person(books))
    assert card["kind"] == "card", card
    assert card["rows"][3] == {"label": "Line", "value": "45.00 debit on 1100 Bank",
                               "amounts": ["45.00"]}


def test_unknown_line_refuses(books):
    travel_posting(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 3, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert (out["code"], out["text"]) == ("line_unknown", "JE-2026-00004 has no line 3.")


def test_receivable_source_refuses_control_account(books):
    owner = door.person(books)
    with books.begin() as conn:
        masters.create_item(company_ctx(conn), "Service", Decimal("100.00"))
    card = door.act(books, "create_invoice",
                    {"customer": "Hooli", "items": [{"item": "Service", "quantity": "1"}]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["number"] == "INV-2026-00001"
    before = last_seq(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "INV-2026-00001", "line": 1, "account": "6030"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "control_account"
    assert out["text"] == "What Hooli owes changes only through that invoice; ask to fix that document."
    assert last_seq(books) == before


def test_payable_source_refuses_control_account(books):
    post(books, "2026-01-10", "supplier_payment", "SPAY-2026-00001",
         [("2100", "100.00", "0.00", "Copperline Metals"), ("1100", "0.00", "100.00", None)])
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "SPAY-2026-00001", "line": 1, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "control_account"
    assert out["text"] == ("What is owed to Copperline Metals changes only through that payment; "
                           "ask to fix that document.")


def test_control_target_refuses(books):
    travel_posting(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "1200"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "control_account"


def test_same_account_refuses(books):
    travel_posting(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6020"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert (out["code"], out["text"]) == (
        "same_account", "JE-2026-00004 line 1 is already on 6020 Travel.")


def test_unknown_voucher_refuses(books):
    travel_posting(books)
    owner = door.person(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-09999", "line": 1, "account": "6030"}, owner)
    assert out["kind"] == "refusal", out
    assert (out["code"], out["text"]) == (
        "voucher_unknown", "I can't find JE-2026-09999 in these books.")
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "999", "line": 1, "account": "6030"}, owner)
    assert (out["kind"], out.get("code")) == ("refusal", "voucher_unknown"), out
    assert out["text"] == "I can't find 999 in these books."


def test_year_end_close_refuses_close_not_reclassified(books):
    post(books, "2025-12-15", "journal", "JE-2025-00001",
         [("6100", "100.00", "0.00", None), ("1100", "0.00", "100.00", None)])
    with books.begin() as conn:
        ctx = company_ctx(conn)
        ledger.lock_through(ctx, date(2025, 12, 31))
        fy = ctx.conn.execute(select(m.fiscal_year.c.id).where(
            m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == 2025)).scalar_one()
        closing = ledger.close_year(ctx, fy)
    assert closing is not None
    out = door.act(books, "recategorize_transaction",
                   {"voucher": str(closing.seq), "line": 1, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert (out["code"], out["text"]) == (
        "close_not_reclassified", "A year-end closing entry is not reclassified.")


def test_reversal_refuses_close_not_reclassified(books):
    seq = travel_posting(books)
    with books.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.seq == seq)).scalar_one()
        rev = ledger.reverse(ctx, pid, date(2026, 1, 9))
    out = door.act(books, "recategorize_transaction",
                   {"voucher": str(rev.seq), "line": 1, "account": "6030"}, door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "close_not_reclassified"


def test_locked_period_refuses_in_one_sentence_and_posts_nothing(books):
    travel_posting(books)
    before = last_seq(books)
    with books.begin() as conn:
        ctx = company_ctx(conn)
        period = ledger.find_period(ctx, date(2026, 1, 9))
        ledger.set_period_status(ctx, period["id"], "locked")
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6030"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "period_closed"
    assert out["text"] == "The period containing 2026-01-09 is locked."
    assert last_seq(books) == before


def test_cross_type_move_posts_with_warning(books):
    travel_posting(books)
    owner = door.person(books)
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 1, "account": "1500"}, owner)
    assert card["kind"] == "card", card
    assert card["rows"][-1] == {"label": "Warning",
                                "value": "This moves 45.00 from an expense to an asset.",
                                "amounts": ["45.00"]}
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in posted["ledger"][0]["lines"]] == [
        ("6020", "credit", "45.00"), ("1500", "debit", "45.00")]


def test_group_target_refuses_through_the_engine_posting_checks(books):
    travel_posting(books)
    out = door.act(books, "recategorize_transaction",
                   {"voucher": "JE-2026-00004", "line": 1, "account": "6000"},
                   door.person(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "group_account"


def test_read_set_names_company_posting_line_accounts_and_period(books):
    seq = travel_posting(books)
    inp = RecategorizeTransaction(voucher="JE-2026-00004", line=1, account="6030")
    with books.connect() as conn:
        ctx = company_ctx(conn)
        got = set(CONTRACT.read_set(ctx, inp))
        posting = ctx.conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.seq == seq)).mappings().one()
        entry = ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.posting_id == posting["id"], m.ledger_entry.c.line_no == 1)).scalar_one()
        src = ledger.account_by_number(ctx, "6020")["id"]
        dst = ledger.account_by_number(ctx, "6030")["id"]
        period = ledger.find_period(ctx, date(2026, 1, 9))["id"]
    assert got == {("company", ctx.company_id), ("posting", posting["id"]), ("ledger_entry", entry),
                   ("account", src), ("account", dst), ("fiscal_period", period)}


def test_find_by_operation_key_reads_back_the_committed_result(books):
    travel_posting(books)
    owner = door.person(books)
    card = door.act(books, "recategorize_transaction",
                    {"voucher": "JE-2026-00004", "line": 1, "account": "6030"}, owner)
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with books.connect() as conn:
        ctx = company_ctx(conn)
        key = ctx.conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        found = CONTRACT.find_by_operation_key(ctx, key)
        assert found is not None
        assert found.text == posted["text"]
        assert found.data == posted["data"]
        assert CONTRACT.find_by_operation_key(ctx, "00000000-0000-0000-0000-000000000000") is None
