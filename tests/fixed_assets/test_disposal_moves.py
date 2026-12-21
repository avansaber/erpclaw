"""A line that a standing disposal counts is not moved, and a line already moved is not counted or cleared."""
from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from test_asset_register import CATEGORY, books, enable, journal, refusal, us_books
from test_disposal_holds import DAY, HELD, card, cost_journal, dispose, held, press, sell

MOVED = "moved_by_journal"
MOVE = "recategorize_transaction"


@pytest.fixture
def accounts(books, press):
    """A second income account and a second cost account to move lines to."""
    books.play("add_account", number="4240", name="Other sales", parent="4000")
    books.play("add_account", number="1440", name="Other equipment", parent="1000")
    return press


def balances(book, *numbers):
    """Debit minus credit of each account today, as exact decimal text."""
    with book.engine.connect() as conn:
        ctx = company_ctx(conn)
        ids = dict(conn.execute(select(m.account.c.number, m.account.c.id).where(
            m.account.c.number.in_(numbers))).all())
        return [format(ledger.balance(ctx, ids[n], ctx.today), ".2f") for n in numbers]


def move(book, voucher, line, account):
    return book.play(MOVE, voucher=voucher, line=line, account=account)["data"]["number"]


def two_credits(book):
    """A journal that banked two receipts, each on its own credit line of 4230."""
    return book.play("record_journal", lines=[{"account": "1100", "debit": "5000.00"},
                                              {"account": "4230", "credit": "3500.00"},
                                              {"account": "4230", "credit": "1500.00"}])["data"]["number"]


def test_a_counted_proceeds_line_is_not_moved_until_the_disposal_is_reversed(books, accounts):
    document = journal(books, "1100", "4230", "3500.00")
    sell(books, accounts, document, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]
    text = refusal(books, MOVE, HELD, voucher=document, line=2, account="4240")
    assert f"Line 2 of {document} is counted as the proceeds of the sale of asset {accounts}" in text, text
    assert f"Reverse the disposal of {accounts} first, then move the line." in text, text
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    move(books, document, 2, "4240")
    assert balances(books, "4230", "4240") == ["0.00", "-3500.00"]


def test_the_cost_line_of_a_disposed_asset_is_not_moved_until_the_disposal_is_reversed(books, accounts):
    before = balances(books, "1430", "1440")
    source, number = cost_journal(books)
    dispose(books, number)
    text = refusal(books, MOVE, HELD, voucher=source, line=1, account="1440")
    assert f"Line 1 of {source} is the cost of asset {number}" in text, text
    assert f"Reverse the disposal of {number} first, then move the line." in text, text
    assert balances(books, "1430", "1440") == before
    books.play("reverse_asset_disposal", asset=number, reversal_date=DAY)
    move(books, source, 1, "1440")
    assert balances(books, "1430", "1440") == ["3600.00", "1200.00"]


@pytest.mark.parametrize("kind", ["proceeds", "cost"])
def test_a_move_card_made_before_the_disposal_is_refused_after_it(books, accounts, kind):
    if kind == "proceeds":
        document = journal(books, "1100", "4230", "3500.00")
        waiting = card(books, MOVE, voucher=document, line=2, account="4240")
        sell(books, accounts, document, 2)
    else:
        document, number = cost_journal(books)
        waiting = card(books, MOVE, voucher=document, line=1, account="1440")
        dispose(books, number)
    before = balances(books, "1430", "1440", "4230", "4240")
    out = books.approve(waiting)
    assert out.get("code") == HELD and document in out["text"], out
    assert balances(books, "1430", "1440", "4230", "4240") == before


def test_the_lines_that_the_disposal_does_not_count_still_move(books, accounts):
    document = two_credits(books)
    sell(books, accounts, document, 2)
    move(books, document, 3, "4240")
    assert balances(books, "4230", "4240") == ["0.00", "-1500.00"]
    refusal(books, MOVE, HELD, voucher=document, line=2, account="4240")
    source, number = cost_journal(books)
    dispose(books, number)
    books.play("add_account", number="1190", name="Petty cash", parent="1000")
    move(books, source, 2, "1190")
    assert balances(books, "1190") == ["-1200.00"]


def test_the_service_answers_by_line(books, accounts):
    document = two_credits(books)
    sell(books, accounts, document, 2)
    with books.engine.connect() as conn:
        posting_id = conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_id == document)).scalar_one()
        service = REGISTRY.services["fixed_assets.disposals_of_posting"]

        def held(**line):
            found = service.fn(company_ctx(conn), service.input_model(posting_id=posting_id, **line))
            return {kind: found[kind] for kind in ("proceeds", "cost")}

        assert held() == {"proceeds": [accounts], "cost": []}
        assert held(line=2) == {"proceeds": [accounts], "cost": []}
        assert held(line=3) == {"proceeds": [], "cost": []}


def counting(document, line, asset):
    return dict(asset=asset, disposal_date=DAY, kind="sell", proceeds_document=document, proceeds_line=line)


def test_a_proceeds_line_already_moved_is_refused_and_the_move_line_counts_instead(books, accounts):
    document = journal(books, "1100", "4230", "3500.00")
    moved = move(books, document, 2, "4240")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert f"Line 2 of {document} was moved to 4240 Other sales by journal {moved}" in text, text
    assert f"Count line 2 of {moved} instead, or undo {moved} first." in text, text
    assert balances(books, "4230", "4240") == ["0.00", "-3500.00"]
    sell(books, accounts, moved, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]
    refusal(books, MOVE, HELD, voucher=moved, line=2, account="4230")
    refusal(books, "reverse_journal", HELD, journal=moved)


def test_undoing_the_move_lets_the_original_line_count(books, accounts):
    """Moved to an account that is not income, so only the undo works."""
    document = journal(books, "1100", "4230", "3500.00")
    moved = move(books, document, 2, "1440")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert "1440 Other equipment" in text and f"Undo {moved} first." in text, text
    assert "Count line" not in text, text
    refusal(books, "dispose_asset", "fa_proceeds_source", **counting(moved, 2, accounts))
    books.play("reverse_journal", journal=moved)
    sell(books, accounts, document, 2)
    assert balances(books, "4230", "1440") == ["0.00", "0.00"]


def test_a_line_moved_twice_names_both_journals_and_the_order_to_undo_them(books, accounts):
    document = journal(books, "1100", "4230", "3500.00")
    first = move(books, document, 2, "4240")
    second = move(books, first, 2, "4230")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert f"was moved to 4230 Asset sales by journals {first}, {second}" in text, text
    assert f"Count line 2 of {second} instead, or undo {second}, then {first} first." in text, text
    books.play("reverse_journal", journal=second)
    books.play("reverse_journal", journal=first)
    sell(books, accounts, document, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]


def test_a_move_line_counted_for_another_asset_is_not_offered(books, accounts):
    _, second = cost_journal(books)
    document = journal(books, "1100", "4230", "3500.00")
    moved = move(books, document, 2, "4240")
    sell(books, accounts, moved, 2)
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, second))
    assert f"Line 2 of {moved} is already counted for {accounts}." in text, text
    assert "Count line" not in text and "undo" not in text.lower(), text


def test_a_dispose_card_made_before_the_move_is_refused_after_it(books, accounts):
    document = journal(books, "1100", "4230", "3500.00")
    waiting = card(books, "dispose_asset", **counting(document, 2, accounts))
    move(books, document, 2, "4240")
    out = books.approve(waiting)
    assert out.get("code") == MOVED, out
    assert balances(books, "4230", "4240") == ["0.00", "-3500.00"]


def test_an_asset_whose_cost_line_was_moved_is_disposed_of_only_after_the_move_is_undone(books, accounts):
    source, number = cost_journal(books)
    waiting = card(books, "dispose_asset", asset=number, disposal_date=DAY, kind="scrap")
    moved = move(books, source, 1, "1440")
    out = books.approve(waiting)
    assert out.get("code") == MOVED, out
    text = refusal(books, "dispose_asset", MOVED, asset=number, disposal_date=DAY, kind="scrap")
    assert f"Line 1 of {source}, the cost of asset {number}, was moved to 1440 Other equipment" in text, text
    assert f"Undo {moved} first, then dispose of {number}." in text, text
    assert balances(books, "1430", "1440") == ["3600.00", "1200.00"]
    books.play("reverse_journal", journal=moved)
    dispose(books, number)
    assert balances(books, "1430", "1440") == ["3600.00", "0.00"]


@pytest.mark.parametrize("switched", ["never on", "switched off"])
def test_books_without_the_fixed_assets_app_move_as_before(books, switched):
    books.play("add_account", number="4240", name="Other sales", parent="4000")
    source = journal(books, "1430", "1100", "1200.00")
    if switched == "switched off":
        enable(books)
        books.play("add_asset_category", **CATEGORY)
        books.play("add_asset", category="Machinery", name="Lathe", source_document=source,
                   in_use_date="2026-01-01")
        books.play("switch_off_plugin", plugin="fixed_assets")
    books.play("add_account", number="1440", name="Other equipment", parent="1000")
    move(books, source, 1, "1440")
    assert balances(books, "1430", "1440") == ["0.00", "1200.00"]


def test_a_host_without_the_fixed_assets_app_moves_as_before(books, accounts, monkeypatch):
    document = journal(books, "1100", "4230", "3500.00")
    sell(books, accounts, document, 2)
    monkeypatch.delitem(REGISTRY.services, "fixed_assets.disposals_of_posting")
    move(books, document, 2, "4240")


@pytest.mark.parametrize("without", ["switched off", "not loaded"])
def test_books_without_the_transactions_app_dispose_as_before(books, accounts, without, monkeypatch):
    document = journal(books, "1100", "4230", "3500.00")
    source, number = cost_journal(books)
    if without == "switched off":
        books.play("switch_off_plugin", plugin="transactions")
    else:
        monkeypatch.delitem(REGISTRY.services, "transactions.line_moves", raising=False)
    sell(books, accounts, document, 2)
    dispose(books, number)
    assert balances(books, "4230", "1430") == ["0.00", "0.00"]


def balances_on(book, day, *numbers):
    """Debit minus credit of each account on a day, as exact decimal text."""
    with book.engine.connect() as conn:
        ctx = company_ctx(conn)
        ids = dict(conn.execute(select(m.account.c.number, m.account.c.id).where(
            m.account.c.number.in_(numbers))).all())
        return [format(ledger.balance(ctx, ids[n], date.fromisoformat(day)), ".2f") for n in numbers]


def today(book):
    with book.engine.connect() as conn:
        return company_ctx(conn).today.isoformat()


def posted_on(book, number):
    with book.engine.connect() as conn:
        return conn.execute(select(m.posting.c.posting_date).where(
            m.posting.c.voucher_type == "journal", m.posting.c.voucher_id == number)).scalar_one().isoformat()


def equipment(book, *numbers):
    """More accounts beside 1440, each able to hold a fixed asset's cost."""
    names = {"1440": "Other equipment", "1450": "Spare equipment", "1460": "Yard equipment"}
    for number in ("1440", *numbers):
        if number != "1440":
            book.play("add_account", number=number, name=names[number], parent="1000")
        book.play("change_account", account=number, role="fixed_asset")


def merge(book, source, target):
    book.play("merge_accounts", source=source, target=target)


def archive(book, account, archived=True):
    book.play("change_account", account=account, archived=archived)


def scrap(asset):
    return dict(asset=asset, disposal_date=DAY, kind="scrap")


def moved_cost(book):
    """An asset on a journal's cost line of 1200.00, moved from 1430 to 1440. 1430 also holds the press at 3600.00."""
    source, number = cost_journal(book)
    moved = move(book, source, 1, "1440")
    assert balances(book, "1430", "1440") == ["3600.00", "1200.00"]
    return source, number, moved


def assert_held(book, journal_number, *lines):
    """The named lines of a move journal do not move while the disposal stands."""
    for line, account in lines:
        refusal(book, MOVE, HELD, voucher=journal_number, line=line, account=account)


def test_a_cost_merged_back_into_its_account_is_disposed_of(books, accounts):
    equipment(books)
    _, number, moved = moved_cost(books)
    merge(books, "1440", "1430")
    books.play("dispose_asset", **scrap(number))
    # 1430 and the account merged into it hold the press alone
    assert balances(books, "1430", "1440") == ["2400.00", "1200.00"]
    refusal(books, "reverse_journal", HELD, journal=moved)


def test_a_cost_moved_away_and_back_is_disposed_of_and_every_move_line_is_held(books, accounts):
    equipment(books, "1450")
    source, number, first = moved_cost(books)
    second = move(books, first, 2, "1430")
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440") == ["3600.00", "0.00"]
    assert_held(books, second, (2, "1450"), (1, "1450"))
    assert_held(books, first, (1, "1450"))
    refusal(books, "reverse_journal", HELD, journal=second)
    assert second in refusal(books, "reverse_journal", MOVED, journal=first)
    assert first in refusal(books, MOVE, "already_recategorized", voucher=source, line=1, account="1450")
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "0.00"]
    books.play("reverse_asset_disposal", asset=number, reversal_date=DAY)
    move(books, second, 2, "1450")
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "1200.00"]


def test_a_cost_on_an_account_merged_elsewhere_is_taken_off_where_it_is_counted(books, accounts):
    equipment(books, "1450")
    _, number, moved = moved_cost(books)
    merge(books, "1440", "1450")
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "-1200.00"]
    refusal(books, "reverse_journal", HELD, journal=moved)
    report = books.read("get_report", report="asset_register", as_of=today(books))
    assert [(a["number"], a["cost"]) for a in report["accounts"] if a["number"] == "1430"] == [("1430", "3600.00")]
    books.play("reverse_asset_disposal", asset=number, reversal_date=DAY)
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "0.00"]


def test_the_line_where_the_cost_stands_is_held_when_its_old_account_is_merged_away(books, accounts):
    equipment(books, "1450")
    _, number, moved = moved_cost(books)
    merge(books, "1430", "1450")
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "0.00"]
    assert_held(books, moved, (2, "4240"))
    refusal(books, "reverse_journal", HELD, journal=moved)


def test_a_cost_on_an_archived_account_that_cannot_come_back_by_undo_asks_for_the_account(books, accounts):
    equipment(books, "1450")
    _, number, _ = moved_cost(books)
    merge(books, "1430", "1450")
    archive(books, "1440")
    text = refusal(books, "dispose_asset", MOVED, **scrap(number))
    assert "1440 Other equipment is archived. Bring it back first" in text, text
    assert "ndo " not in text, text
    archive(books, "1440", False)
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "0.00"]


def test_an_archived_target_is_brought_back_before_the_cost_move_is_undone(books, accounts):
    equipment(books)
    _, number, moved = moved_cost(books)
    archive(books, "1440")
    text = refusal(books, "dispose_asset", MOVED, **scrap(number))
    assert (f"Bring back 1440 Other equipment, which is archived, then undo {moved}, then dispose of "
            f"{number}.") in text, text
    archive(books, "1440", False)
    books.play("reverse_journal", journal=moved, date=posted_on(books, moved))
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440") == ["3600.00", "0.00"]


def test_a_move_of_the_move_journals_own_line_is_undone_first(books, accounts):
    equipment(books, "1450")
    _, number, moved = moved_cost(books)
    other = move(books, moved, 1, "1450")
    text = refusal(books, "dispose_asset", MOVED, **scrap(number))
    assert f"Undo {other}, then {moved} first, then dispose of {number}." in text, text
    books.play("reverse_journal", journal=other)
    books.play("reverse_journal", journal=moved)
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "0.00"]


def test_another_disposal_that_holds_the_move_journal_is_reversed_first(books, accounts):
    equipment(books)
    _, number, moved = moved_cost(books)
    books.play("add_asset_category", **dict(CATEGORY, name="Tools", cost_account="1440",
                                            gain_loss_account="4220"))
    second = books.play("add_asset", category="Tools", name="Drill", source_document=moved,
                        in_use_date="2026-01-01")["data"]["number"]
    dispose(books, second)
    text = refusal(books, "dispose_asset", MOVED, **scrap(number))
    assert f"Reverse the disposal of {second}, then undo {moved}, then dispose of {number}." in text, text
    assert f"Give the reversal of the disposal of {second} the date {DAY}, its own disposal date." in text, text
    books.play("reverse_asset_disposal", asset=second, reversal_date=DAY)
    books.play("reverse_journal", journal=moved, date=posted_on(books, moved))
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440") == ["3600.00", "0.00"]
    assert balances_on(books, "2026-04-30", "1430", "1440") == ["3600.00", "0.00"]


def moved_credit(book, account="4240"):
    document = journal(book, "1100", "4230", "3500.00")
    return document, move(book, document, 2, account)


@pytest.mark.parametrize("way", ["count", "undo"])
def test_an_archived_income_account_is_brought_back_for_either_way(books, accounts, way):
    document, moved = moved_credit(books)
    archive(books, "4240")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    back = "ring back 4240 Other sales, which is archived, then "
    assert f"B{back}count line 2 of {moved} instead, or b{back}undo {moved}." in text, text
    archive(books, "4240", False)
    if way == "count":
        sell(books, accounts, moved, 2)
    else:
        books.play("reverse_journal", journal=moved, date=posted_on(books, moved))
        sell(books, accounts, document, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]


@pytest.mark.parametrize("source,target,after", [
    ("4240", "4250", ["0.00", "-3500.00", "3500.00"]),
    ("4240", "4230", ["3500.00", "-3500.00", "0.00"]),
    ("4230", "4250", ["0.00", "0.00", "0.00"]),
])
def test_after_a_merge_the_move_line_counts_and_no_undo_is_offered(books, accounts, source, target, after):
    books.play("add_account", number="4250", name="Spare sales", parent="4000")
    document, moved = moved_credit(books)
    merge(books, source, target)
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert f"Count line 2 of {moved} instead." in text, text
    assert "ndo " not in text, text
    sell(books, accounts, moved, 2)
    # 4230 net of the account merged into it, or the merged pair, comes to nothing
    assert balances(books, "4230", "4240", "4250") == after


def test_when_neither_way_exists_a_new_journal_gives_the_credit_to_count(books, accounts):
    equipment(books, "1450")
    books.play("change_account", account="1440", role="bank")
    books.play("change_account", account="1450", role="bank")
    document, moved = moved_credit(books, "1440")
    merge(books, "1440", "1450")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert ("Record a journal that debits 1450 Spare equipment and credits an income account with 3,500.00, then "
            "count its credit line.") in text, text
    again = journal(books, "1450", "4240", "3500.00")
    sell(books, accounts, again, 2)
    assert balances(books, "4230", "4240", "1440", "1450") == ["0.00", "0.00", "-3500.00", "3500.00"]


def test_an_archived_account_that_is_not_income_is_brought_back_to_undo(books, accounts):
    document, moved = moved_credit(books, "1440")
    archive(books, "1440")
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, accounts))
    assert f"Bring back 1440 Other equipment, which is archived, then undo {moved}." in text, text
    archive(books, "1440", False)
    books.play("reverse_journal", journal=moved)
    sell(books, accounts, document, 2)
    assert balances(books, "4230", "1440") == ["0.00", "0.00"]


def test_a_move_line_counted_elsewhere_counts_after_that_disposal_is_reversed(books, accounts):
    _, second = cost_journal(books)
    document, moved = moved_credit(books)
    sell(books, accounts, moved, 2)
    text = refusal(books, "dispose_asset", MOVED, **counting(document, 2, second))
    assert f"Reverse the disposal of {accounts} first, or count another credit." in text, text
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    sell(books, second, moved, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]


def test_the_first_line_of_a_counted_move_journal_is_held(books, accounts):
    document, moved = moved_credit(books)
    sell(books, accounts, moved, 2)
    text = refusal(books, MOVE, HELD, voucher=moved, line=1, account="4240")
    assert f"Reverse the disposal of {accounts} first, then move the line." in text, text
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    move(books, moved, 1, "4240")


@pytest.mark.parametrize("locked", [False, True])
def test_the_refusal_names_the_date_of_the_undo_so_that_no_gap_stays(books, accounts, locked):
    document = books.play("record_journal", date="2026-01-15",
                          lines=[{"account": "1100", "debit": "3500.00"},
                                 {"account": "4230", "credit": "3500.00"}])["data"]["number"]
    moved = move(books, document, 2, "4240")
    fields = counting(document, 2, accounts)
    if locked:
        books.play("lock_periods", through="2026-01-31")
        day = today(books)
        fields["disposal_date"] = day
        text = refusal(books, "dispose_asset", MOVED, **fields)
        assert (f"The books are not open on 2026-01-15, so give the undo the date {day} and date the disposal on or "
                "after it.") in text, text
    else:
        day = "2026-01-15"
        text = refusal(books, "dispose_asset", MOVED, **fields)
        assert "Give the undo the date 2026-01-15, the day of the move, so that no gap stays." in text, text
    books.play("reverse_journal", journal=moved, date=day)
    books.play("dispose_asset", **fields)
    assert balances_on(books, fields["disposal_date"], "4230", "4240") == ["0.00", "0.00"]


def second_asset(book, moved):
    """An asset on the line a journal moved the first asset's cost to: two assets that stand for one cost."""
    book.play("add_asset_category", **dict(CATEGORY, name="Tools", cost_account="1440",
                                           gain_loss_account="4220"))
    return book.play("add_asset", category="Tools", name="Drill", source_document=moved,
                     in_use_date="2026-01-01")["data"]["number"]


def one_cost_two_assets(book):
    equipment(book, "1450")
    _, first, moved = moved_cost(book)
    return first, second_asset(book, moved), moved


@pytest.mark.parametrize("target,after", [("1450", ["3600.00", "0.00", "0.00"]),
                                          ("1430", ["3600.00", "0.00", "0.00"])])
def test_a_cost_taken_by_another_disposal_is_not_taken_again_after_a_merge(books, accounts, target, after):
    """The other disposal posted to the account before it was merged away, so only removing the asset works."""
    first, second, moved = one_cost_two_assets(books)
    dispose(books, second)
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "0.00"]
    merge(books, "1440", target)
    text = refusal(books, "dispose_asset", MOVED, **scrap(first))
    assert (f"The disposal of {second} already took that cost off, so {first} cannot take it off again. "
            f"Remove {first}.") in text, text
    assert "everse the disposal" not in text and "ndo " not in text, text
    assert balances(books, "1430", "1440", "1450") == after
    refusal(books, "reverse_asset_disposal", "frozen_account", asset=second, reversal_date=DAY)
    books.play("remove_asset", asset=first)
    assert books.read("get_asset", asset=first)["status"] == "removed"
    assert balances(books, "1430", "1440", "1450") == after


@pytest.mark.parametrize("way", ["remove", "reverse"])
@pytest.mark.parametrize("target,standing,taken", [
    ("1450", ["3600.00", "1200.00", "-1200.00"], ["3600.00", "1200.00", "-1200.00"]),
    ("1430", ["2400.00", "1200.00", "0.00"], ["2400.00", "1200.00", "0.00"]),
])
def test_after_a_merge_the_other_disposal_is_reversed_or_the_asset_removed(books, accounts, way, target, standing,
                                                                           taken):
    first, second, moved = one_cost_two_assets(books)
    merge(books, "1440", target)
    dispose(books, second)
    assert balances(books, "1430", "1440", "1450") == standing
    text = refusal(books, "dispose_asset", MOVED, **scrap(first))
    assert (f"Remove {first}. Or reverse the disposal of {second}, then dispose of {first}. Give the reversal of the "
            f"disposal of {second} the date {DAY}, its own disposal date. No gap stays then.") in text, text
    assert balances(books, "1430", "1440", "1450") == standing
    if way == "remove":
        books.play("remove_asset", asset=first)
    else:
        books.play("reverse_asset_disposal", asset=second, reversal_date=DAY)
        books.play("dispose_asset", **scrap(first))
        # now the first asset holds the cost, so the second one is refused in the same way
        again = refusal(books, "dispose_asset", MOVED, **scrap(second))
        assert f"The disposal of {first} already took that cost off" in again, again
    for day in (DAY, today(books)):
        assert balances_on(books, day, "1430", "1440", "1450") == taken


def test_a_cost_taken_through_the_first_line_is_not_taken_again_through_the_moved_line(books, accounts):
    """The other way round: the asset on the posted line is disposed of first."""
    first, second, moved = one_cost_two_assets(books)
    merge(books, "1440", "1450")
    books.play("dispose_asset", **scrap(first))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "-1200.00"]
    text = refusal(books, "dispose_asset", MOVED, **scrap(second))
    assert f"Line 2 of {moved}, the cost of asset {second}, holds an amount that a journal moved there." in text, text
    assert f"Remove {second}. Or reverse the disposal of {first}, then dispose of {second}." in text, text
    books.play("reverse_asset_disposal", asset=first, reversal_date=DAY)
    books.play("dispose_asset", **scrap(second))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "-1200.00"]


def test_a_late_reversal_of_the_other_disposal_holds_the_date_of_the_next(books, accounts):
    """The cost stands taken until the reversal date, so no disposal of the same cost is dated before it."""
    first, second, moved = one_cost_two_assets(books)
    dispose(books, second)
    books.play("reverse_asset_disposal", asset=second)
    books.play("reverse_journal", journal=moved, date=posted_on(books, moved))
    text = refusal(books, "dispose_asset", "asset_disposal_overlaps", **scrap(first))
    day = today(books)
    assert f"Give a disposal date on or after {day}." in text, text
    books.play("dispose_asset", **dict(scrap(first), disposal_date=day))
    assert balances(books, "1430", "1440") == ["3600.00", "0.00"]


def test_in_closed_books_the_reversal_of_the_other_disposal_is_dated_today(books, accounts):
    first, second, _ = one_cost_two_assets(books)
    merge(books, "1440", "1450")
    dispose(books, second)
    books.play("lock_periods", through=DAY)
    day = today(books)
    text = refusal(books, "dispose_asset", MOVED, **dict(scrap(first), disposal_date=day))
    assert (f"The books are not open on {DAY}, so give the reversal of the disposal of {second} the date {day} and "
            "date the new disposal on or after it.") in text, text
    assert "No gap" not in text, text
    books.play("remove_asset", asset=first)
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "-1200.00"]


@pytest.mark.parametrize("posted", [False, True])
def test_an_asset_with_posted_depreciation_is_removed_after_its_months_are_reversed(books, accounts, posted):
    first, second, _ = one_cost_two_assets(books)
    merge(books, "1440", "1450")
    dispose(books, second)
    books.play("make_depreciation_schedule", asset=first)
    if posted:
        books.play("post_depreciation", asset=first, through="2026-01-31")
    text = refusal(books, "dispose_asset", MOVED, **scrap(first))
    if posted:
        assert f"Reverse the posted depreciation of {first} (" in text and "), then remove it." in text, text
    else:
        assert f"Remove {first}." in text, text


def test_a_moved_line_whose_amount_a_disposal_counts_is_not_counted_again(books, accounts, monkeypatch):
    _, second = cost_journal(books)
    document = journal(books, "1100", "4230", "3500.00")
    sell(books, accounts, document, 2)
    with monkeypatch.context() as older:  # books that already hold the counted credit moved
        older.delitem(REGISTRY.services, "fixed_assets.disposals_of_posting")
        moved = move(books, document, 2, "4240")
    assert balances(books, "4230", "4240") == ["3500.00", "-3500.00"]
    text = refusal(books, "dispose_asset", "asset_line_taken", **counting(moved, 2, second))
    assert f"The amount of line 2 of {moved} is already counted for {accounts}." in text, text
    assert f"Reverse the disposal of {accounts} first, or count another credit." in text, text
    assert f"the date {DAY}, its own disposal date." in text, text
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    sell(books, second, moved, 2)
    assert balances(books, "4230", "4240") == ["0.00", "0.00"]


def test_a_cost_never_moved_on_a_merged_account_is_taken_off_the_account_it_was_merged_into(books, accounts):
    equipment(books, "1450")
    merge(books, "1430", "1450")
    archive(books, "1450")
    text = refusal(books, "dispose_asset", "frozen_account", **scrap(accounts))
    assert "was merged into 1450 Spare equipment, which is archived. Bring it back first" in text, text
    archive(books, "1450", False)
    books.play("dispose_asset", **scrap(accounts))
    assert balances(books, "1430", "1450") == ["3600.00", "-3600.00"]
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    assert balances(books, "1430", "1450") == ["3600.00", "0.00"]


def middle_asset(book, *targets):
    """A cost moved from 1430 to 1440, an asset registered on that move's own line, and further moves to the targets.
    The journal that first posted the cost, the asset and the numbers of all the move journals."""
    equipment(book, "1450", "1460")
    source = book.play("record_journal", date="2026-01-15", lines=[
        {"account": "1430", "debit": "1200.00"}, {"account": "1100", "credit": "1200.00"}])["data"]["number"]
    moves = [move(book, source, 1, "1440")]
    asset = second_asset(book, moves[0])
    for target in targets:
        moves.append(move(book, moves[-1], 2, target))
    return source, asset, moves


@pytest.mark.parametrize("targets,merged,standing,undone", [
    (("1450", "1440"), None, ["3600.00", "0.00", "0.00", "0.00"], ["3600.00", "0.00", "1200.00", "0.00"]),
    (("1450", "1460"), ("1440", "1460"), ["3600.00", "0.00", "0.00", "0.00"], ["3600.00", "0.00", "1200.00", "0.00"]),
    (("1450", "1460", "1440"), None, ["3600.00", "0.00", "0.00", "0.00"], ["3600.00", "0.00", "0.00", "1200.00"]),
])
def test_no_later_move_is_undone_under_the_disposal_of_an_asset_inside_the_chain(books, accounts, targets, merged,
                                                                                standing, undone):
    """The asset is on neither the first line nor the last one."""
    every = ("1430", "1440", "1450", "1460")
    _, asset, moves = middle_asset(books, *targets)
    if merged:
        merge(books, *merged)
    books.play("dispose_asset", **scrap(asset))
    assert balances(books, *every) == standing
    text = refusal(books, "reverse_journal", HELD, journal=moves[-1])
    assert f"Reverse the disposal of {asset} first, then undo the journal." in text, text
    assert_held(books, moves[-1], (2, "1430"), (1, "1430"))
    assert balances(books, *every) == standing
    books.play("reverse_asset_disposal", asset=asset, reversal_date=DAY)
    books.play("reverse_journal", journal=moves[-1])
    assert balances(books, *every) == undone


def test_the_service_answers_for_every_line_between_a_move_journal_and_the_first_line(books, accounts):
    source, middle, moves = middle_asset(books, "1450", "1440")
    assert held(books, "journal", moves[-1]) == {"proceeds": [], "cost": []}
    books.play("dispose_asset", **scrap(middle))
    for number in moves:
        assert held(books, "journal", number) == {"proceeds": [], "cost": [middle]}
    # the journal that first posted the cost holds no amount by a move
    assert held(books, "journal", source) == {"proceeds": [], "cost": []}


def test_a_move_of_the_other_side_of_a_move_journal_does_not_hold_the_cost(books, accounts):
    """Line 1 of a move journal takes the amount off the old account. A journal that moved that line holds nothing of
    the cost, so undoing it under the disposal leaves the cost where the disposal took it off."""
    equipment(books, "1450", "1460")
    _, number, moved = moved_cost(books)
    other = move(books, moved, 1, "1460")
    back = move(books, moved, 2, "1430")
    books.play("dispose_asset", **scrap(number))
    every = ("1430", "1440", "1450", "1460")
    assert balances(books, *every) == ["4800.00", "0.00", "0.00", "-1200.00"]
    assert held(books, "journal", other) == {"proceeds": [], "cost": []}
    assert held(books, "journal", back) == {"proceeds": [], "cost": [number]}
    refusal(books, "reverse_journal", HELD, journal=back)
    books.play("reverse_journal", journal=other)
    assert balances(books, *every) == ["3600.00", "0.00", "0.00", "0.00"]


def pair_of(book, day, number):
    """What the register shows for an account on a day: the cost of its assets and its ledger balance."""
    report = book.read("get_report", report="asset_register", as_of=day)
    return [(row["cost"], row["ledger_cost"]) for row in report["accounts"] if row["number"] == number]


def spare_asset(book, name, amount):
    """An asset of the category on 1450, from a new cost journal."""
    source = journal(book, "1450", "1100", amount)
    return book.play("add_asset", category="Spares", name=name, source_document=source,
                     in_use_date="2026-01-01")["data"]["number"]


def test_an_asset_is_registered_on_the_live_account_before_during_and_after_a_disposal_on_the_merged_one(books,
                                                                                                         accounts):
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    merge(books, "1430", "1450")
    day = today(books)
    assert pair_of(books, day, "1430") == [] and pair_of(books, day, "1450") == [("3600.00", "3600.00")]
    spare_asset(books, "Hoist", "100.00")
    assert pair_of(books, day, "1450") == [("3700.00", "3700.00")]
    books.play("dispose_asset", **scrap(accounts))
    assert balances(books, "1430", "1450") == ["3600.00", "-3500.00"]
    assert pair_of(books, day, "1450") == [("100.00", "100.00")]
    spare_asset(books, "Crane", "500.00")
    assert balances(books, "1430", "1450") == ["3600.00", "-3000.00"]
    assert pair_of(books, day, "1450") == [("600.00", "600.00")]
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    assert balances(books, "1430", "1450") == ["3600.00", "600.00"]
    assert pair_of(books, day, "1450") == [("4200.00", "4200.00")]
    spare_asset(books, "Winch", "50.00")
    assert pair_of(books, day, "1450") == [("4250.00", "4250.00")]
    assert pair_of(books, day, "1430") == []


def test_assets_on_merged_accounts_count_in_the_balance_check_of_the_live_account(books, accounts):
    """The press at 3,600.00 stands on 1430, whose balance is only 3,500.00 after a credit."""
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    journal(books, "1100", "1430", "100.00")
    merge(books, "1430", "1450")
    source = journal(books, "1450", "1100", "500.00")
    text = refusal(books, "add_asset", "fa_over_balance", category="Spares", name="Hoist", source_document=source,
                   in_use_date="2026-01-01")
    assert ("Assets on 1450 Spare equipment would total 4,100.00, more than its balance of 4,000.00.") in text, text
    journal(books, "1450", "1100", "100.00")
    books.play("add_asset", category="Spares", name="Hoist", source_document=source, in_use_date="2026-01-01")
    assert pair_of(books, today(books), "1450") == [("4100.00", "4100.00")]


def test_a_chain_of_merges_counts_as_one_account(books, accounts):
    equipment(books, "1450", "1460")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    merge(books, "1430", "1440")
    merge(books, "1440", "1450")
    books.play("dispose_asset", **scrap(accounts))
    spare_asset(books, "Hoist", "500.00")
    day = today(books)
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "-3100.00"]
    assert pair_of(books, day, "1450") == [("500.00", "500.00")]
    merge(books, "1450", "1460")
    assert pair_of(books, day, "1460") == [("500.00", "500.00")]
    assert pair_of(books, day, "1450") == []


def test_a_moved_cost_on_a_merged_account_leaves_room_for_a_new_asset(books, accounts):
    """The cost is taken off 1450 while its debit stays on 1440, which was merged into 1450."""
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    _, number, _ = moved_cost(books)
    merge(books, "1440", "1450")
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "1200.00", "-1200.00"]
    spare_asset(books, "Hoist", "500.00")
    day = today(books)
    assert pair_of(books, day, "1450") == [("500.00", "500.00")]
    assert pair_of(books, day, "1430") == [("3600.00", "3600.00")]


def test_an_asset_whose_cost_was_moved_off_a_merged_account_takes_no_room_there(books, accounts):
    """The asset is recorded on 1430, merged into 1450, and its cost stands on 1440."""
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    _, number, _ = moved_cost(books)
    merge(books, "1430", "1450")
    spare_asset(books, "Hoist", "500.00")
    books.play("dispose_asset", **scrap(number))
    assert balances(books, "1430", "1440", "1450") == ["3600.00", "0.00", "500.00"]
    assert pair_of(books, today(books), "1450") == [("4100.00", "4100.00")]


@pytest.mark.parametrize("taken", [None, "before the merge", "after the merge"])
def test_a_merge_does_not_count_one_cost_twice_against_a_new_asset(books, accounts, taken):
    """Two assets stand for one cost: the first is recorded on 1430, the second on 1440, where the cost is."""
    first, second, _ = one_cost_two_assets(books)
    if taken == "before the merge":
        dispose(books, second)
    merge(books, "1430", "1440")
    if taken == "after the merge":
        dispose(books, second)
    source = journal(books, "1440", "1100", "500.00")
    books.play("add_asset", category="Tools", name="Hoist", source_document=source, in_use_date="2026-01-01")
    assert balances(books, "1430", "1440") == ["3600.00", "500.00" if taken else "1700.00"]
    again = journal(books, "1440", "1100", "70.00")
    journal(books, "1100", "1440", "0.01")
    text = refusal(books, "add_asset", "fa_over_balance", category="Tools", name="Winch", source_document=again,
                   in_use_date="2026-01-01")
    total, balance = ("4,170.00", "4,169.99") if taken else ("5,370.00", "5,369.99")
    assert f"Assets on 1440 Other equipment would total {total}, more than its balance of {balance}." in text, text


def test_an_asset_with_a_reversed_cost_on_a_merged_account_takes_no_room_there(books, accounts):
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    source, _ = cost_journal(books)
    books.play("reverse_journal", journal=source)
    merge(books, "1430", "1450")
    spare_asset(books, "Hoist", "500.00")
    assert balances(books, "1430", "1450") == ["3600.00", "500.00"]
    assert pair_of(books, today(books), "1450") == [("4100.00", "4100.00")]


def test_books_with_no_merged_account_keep_every_figure(books, accounts):
    """Two accounts beside each other, none merged: each is counted alone before, during and after a disposal."""
    equipment(books, "1450")
    books.play("add_asset_category", **dict(CATEGORY, name="Spares", cost_account="1450", gain_loss_account="4220"))
    spare_asset(books, "Hoist", "500.00")
    day = today(books)

    def shown():
        return balances(books, "1430", "1450"), pair_of(books, day, "1430"), pair_of(books, day, "1450")

    before = (["3600.00", "500.00"], [("3600.00", "3600.00")], [("500.00", "500.00")])
    assert shown() == before
    books.play("dispose_asset", **scrap(accounts))
    assert shown() == (["0.00", "500.00"], [("0.00", "0.00")], [("500.00", "500.00")])
    source = journal(books, "1100", "1450", "50.00")
    more = journal(books, "1450", "1100", "40.00")
    text = refusal(books, "add_asset", "fa_over_balance", category="Spares", name="Crane", source_document=more,
                   in_use_date="2026-01-01")
    assert "Assets on 1450 Spare equipment would total 540.00, more than its balance of 490.00." in text, text
    books.play("reverse_journal", journal=source)
    books.play("reverse_journal", journal=more)
    books.play("reverse_asset_disposal", asset=accounts, reversal_date=DAY)
    assert shown() == before
