"""The revaluation's undo words: the run reverses itself on the first day of the next period; no action is needed.

The books of revaluation_books.py: Rhein Motoren GmbH owes 400.00 EUR (432.00 in the books) and Berlin Parts is
owed 800.00 EUR (864.00). The run as of 30 Nov 2026 at 1.09 posts 4.00 (436.00 - 432.00) and 8.00
(872.00 - 864.00) against 6820 Unrealized Exchange Gain/Loss, a net debit of 8.00 - 4.00 = 4.00 on 6820, and
its mirror on 1 Dec. Asked to move a 6820 line of either posting, the books say no action is needed. The reads
after it show why: 6820 is back to 0.00 on 1 Dec and the receivable to 432.00 with no action, and the journal
the old words asked for, dated 30 Nov, is refused because the run locked the books through that day.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx

from revaluation_books import CUSTOMER, account_balance, approve, build, close

WORDS = ("to fix it, no action is needed: the run reverses itself on the first day of the next period, "
         "so there is no need to move it back and record it again.")


@pytest.fixture
def books(monkeypatch, tmp_path):
    eng, owner, _, _ = build(monkeypatch, tmp_path)
    try:
        yield eng, owner
    finally:
        close(eng)


def _first_line_on(eng, voucher_type: str, number: str) -> tuple[str, int]:
    """The posting's number as text and the number of its first line on 6820."""
    le, p, a = m.ledger_entry, m.posting, m.account
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        row = conn.execute(select(p.c.seq, le.c.line_no).join(p, p.c.id == le.c.posting_id).join(
            a, a.c.id == le.c.account_id).where(
            le.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type, a.c.number == number).order_by(
            le.c.line_no).limit(1)).one()
    return str(row.seq), row.line_no


@pytest.mark.parametrize("voucher_type, label", [
    ("currency_revaluation", "an exchange revaluation"),
    ("currency_revaluation_undo", "an exchange revaluation reversal"),
])
def test_moving_a_revaluation_line_says_no_action_is_needed(books, voucher_type, label):
    eng, owner = books
    _, posted = approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
    assert posted["data"]["reversal_date"] == "2026-12-01", posted

    seq, line = _first_line_on(eng, voucher_type, "6820")
    refused = door.act(eng, "recategorize_transaction", {"voucher": seq, "line": line, "account": "6100"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "document_has_undo", refused
    assert refused["text"] == f"{seq} is {label}; {WORDS}", refused["text"]

    assert account_balance(eng, "6820", "2026-11-30") == Decimal("4.00")
    assert account_balance(eng, "6820", "2026-12-01") == Decimal("0.00")
    assert account_balance(eng, "1200", "2026-11-30", CUSTOMER) == Decimal("436.00")
    assert account_balance(eng, "1200", "2026-12-01", CUSTOMER) == Decimal("432.00")
    journal = door.act(eng, "record_journal", {"date": "2026-11-30", "lines": [
        {"account": "6100", "debit": "4.00"}, {"account": "6820", "credit": "4.00"}]}, owner)
    assert journal["kind"] == "refusal", journal
    assert journal["code"] == "period_closed", journal
