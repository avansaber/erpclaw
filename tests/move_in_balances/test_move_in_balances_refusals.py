"""Every refusal of the balances card, in check order, each storing nothing."""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core.common import Refusal
from tests.support.books import new_ledger_lines, picture

from balances_helpers import (approve, finish, hold, make_books, propose, stored_batches)

FULL_MAP = {"Account": "account", "Debit": "debit", "Credit": "credit"}
LOWER_MAP = {"account": "account", "debit": "debit", "credit": "credit"}


@pytest.fixture
def books():
    engine = make_books()
    try:
        yield engine
    finally:
        finish(engine)


def _args(name, mapping, **extra):
    return {"file": name, "source": "spreadsheet", "column_map": mapping, **extra}


def _refused(engine, args):
    with pytest.raises(Refusal) as caught:
        propose(engine, args)
    return caught.value


def test_unbalanced_file_names_both_totals(books):
    hold(books, "unbalanced-tb.csv", "Account,Debit,Credit\n1100,10000.00,\n1200,500.00,\n3900,,9000.00\n")
    before = picture(books)
    exc = _refused(books, _args("unbalanced-tb.csv", FULL_MAP))
    assert exc.code == "movein_out_of_balance"
    assert "10500.00" in str(exc) and "9000.00" in str(exc)
    assert stored_batches(books) == []
    assert new_ledger_lines(before, picture(books)) == []


def test_trading_rows_refuse_without_the_tick(books):
    hold(books, "income-tb.csv", "account,debit,credit\n1100,12000.00,\n4100,,3000.00\n"
                                 "6100,1000.00,\n3900,,10000.00\n")
    exc = _refused(books, _args("income-tb.csv", LOWER_MAP))
    assert exc.code == "movein_income_expense"
    assert "Row 3" in str(exc) and "4100 Sales" in str(exc)
    assert "first day of the year" in str(exc)
    assert stored_batches(books) == []


def test_unknown_account_names_both_ways_on(books):
    hold(books, "total.csv", "Account,Debit,Credit\n1100,100.00,\nTOTAL,,100.00\n")
    exc = _refused(books, _args("total.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == ("Row 3: TOTAL is not an account of these books. "
                        "If it is an account of yours, add it first. "
                        "If it is a total row, take it out of the file.")


def test_group_account_must_be_split(books):
    hold(books, "group.csv", "Account,Debit,Credit\n1000,100.00,\n3900,,100.00\n")
    exc = _refused(books, _args("group.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 2: 1000 Assets is a group; give the balances of its accounts."


def test_frozen_account_refuses(books):
    from sqlalchemy import update

    from erpclaw_core import models as m

    with books.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == "1100").values(frozen=True))
    hold(books, "frozen.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    exc = _refused(books, _args("frozen.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 2: 1100 Bank is frozen."


def test_clearing_account_stays_out_of_the_file(books):
    hold(books, "clearing.csv", "Account,Debit,Credit\n1100,100.00,\n1910,,100.00\n")
    exc = _refused(books, _args("clearing.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 3: 1910 Temporary Opening belongs to this move; leave it out of the file."


def test_one_account_twice_refuses(books):
    hold(books, "twice.csv", "Account,Debit,Credit\n1100,100.00,\nBank,,100.00\n")
    exc = _refused(books, _args("twice.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 3: 1100 Bank appears twice in this file."


def test_debit_and_credit_together_refuse(books):
    hold(books, "both.csv", "Account,Debit,Credit\n1100,100.00,50.00\n3900,,50.00\n")
    exc = _refused(books, _args("both.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 2: a row holds a debit or a credit, not both."


def test_empty_amounts_refuse(books):
    hold(books, "empty.csv", "Account,Debit,Credit\n1100,,\n3900,,100.00\n")
    exc = _refused(books, _args("empty.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 2: the row holds no amount."


def test_negative_cell_points_at_the_other_column(books):
    hold(books, "negative.csv", "Account,Debit,Credit\n1100,-50.00,\n3900,,100.00\n")
    exc = _refused(books, _args("negative.csv", FULL_MAP))
    assert exc.code == "import_row"
    assert str(exc) == "Row 2: -50.00 is negative; put it in the other column."


def test_hand_position_first_refuses_the_file(books):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    hand = approvals.propose(books, REGISTRY.contracts["record_opening_position"],
                             {"bank_lines": [{"amount": "4200.00"}]})
    assert approvals.approve(books, hand.approval_id, hand.digest).status == "committed"
    hold(books, "trial-balance.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    exc = _refused(books, _args("trial-balance.csv", FULL_MAP))
    assert exc.code == "open_items_by_opening"
    assert str(exc) == ("The opening position already holds bank balances; "
                        "import the rest by hand or wipe the books first.")


def test_second_balances_file_names_the_first(books):
    hold(books, "first.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    first = propose(books, _args("first.csv", FULL_MAP))
    assert first.status == "card"
    assert approve(books, first).status == "committed"
    hold(books, "second.csv", "Account,Debit,Credit\n1100,50.00,\n3900,,50.00\n")
    exc = _refused(books, _args("second.csv", FULL_MAP))
    assert exc.code == "balances_already_imported"
    assert str(exc) == ("Opening balances came from a file already (batch 1, first.csv); "
                        "correct a balance with a journal.")


def test_same_bytes_twice_refuse_as_imported(books):
    hold(books, "first.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    first = propose(books, _args("first.csv", FULL_MAP))
    assert approve(books, first).status == "committed"
    exc = _refused(books, _args("first.csv", FULL_MAP))
    assert exc.code == "file_already_imported"


def test_locked_start_refuses_the_books_start(books):
    from erpclaw_core import ledger
    from erpclaw_core.common import company_ctx

    with books.begin() as conn:
        ledger.lock_through(company_ctx(conn), date(2026, 1, 31))
    hold(books, "locked.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    before = picture(books)
    exc = _refused(books, _args("locked.csv", FULL_MAP))
    assert exc.code == "period_closed"
    assert stored_batches(books) == []
    assert new_ledger_lines(before, picture(books)) == []


def test_signed_off_move_refuses_the_file(books):
    from move_in_support import plant_signoff

    plant_signoff(books, signed_on=date(2026, 2, 15))
    hold(books, "late.csv", "Account,Debit,Credit\n1100,100.00,\n3900,,100.00\n")
    exc = _refused(books, _args("late.csv", FULL_MAP))
    assert exc.code == "movein_signed_off"
    assert str(exc) == "This move was signed off on 15 Feb 2026; enter a later open item by hand."
