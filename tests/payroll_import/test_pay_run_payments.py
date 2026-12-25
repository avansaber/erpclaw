"""A bank payment is linked to the pay run it pays.

The run of these books owes 3911.37 on 2120, 1121.13 on 2130 and 350.01 on 2140 (5382.51 in all). A link names a
posted entry, one of those accounts and an amount; nothing posts.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, inspect, select, text

from conftest import IS_SQLITE_RUN
from erpclaw_core import administration as admin
from erpclaw_core import approvals, books_update, principals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, new_id, now
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_payroll_import import tables as pt

from test_pay_runs import ADDS, TYPED, Books, _books, _map  # noqa: E402

RUN = "PR-2026-00001"


def _propose(b: Books, action: str, fields: dict, principal=None):
    extra = {} if principal is None else {"principal": principal}
    return approvals.propose(b.engine, REGISTRY.contracts[action], fields, company_id=b.company, **extra)


def _do(b: Books, action: str, **fields):
    card = _propose(b, action, fields)
    assert card.status == "card", card.text
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _refused(b: Books, action: str, **fields) -> tuple[str, str]:
    with pytest.raises(Refusal) as caught:
        card = _propose(b, action, fields)
        assert card.status != "card", card.card
        raise Refusal(card.text, card.status)
    return caught.value.code, caught.value.args[0]


def _import(b: Books, run_id="R-0101", pay_date="2026-10-15", lines=TYPED):
    return _do(b, "import_pay_run", provider="Acme Payroll", run_id=run_id, pay_date=pay_date,
               period_start="2026-10-01", period_end="2026-10-15", lines=lines).data["number"]


def _paid_books(engine) -> Books:
    b = _books(engine)
    _map(b, adds=ADDS)
    assert _import(b) == RUN
    return b


def _entry(b: Books, day="2026-10-16", debits=(("2120", "3911.37"),), credit="1100") -> str:
    lines = [{"account": account, "debit": amount, "credit": None} for account, amount in debits]
    total = sum(__import__("decimal").Decimal(amount) for _, amount in debits)
    lines.append({"account": credit, "debit": None, "credit": str(total)})
    return _do(b, "record_journal", date=day, lines=lines).data["number"]


def _link(b: Books, entry: str, account="2120", amount="3911.37", run=RUN):
    return _do(b, "link_pay_run_payment", run=run, entry=entry, account=account, amount=amount)


def _card_text(card) -> str:
    return "\n".join(f"{label}: {value}" for label, value in card.card["lines"])


def _read(b: Books, action: str, **fields):
    contract = REGISTRY.contracts[action]
    with b.engine.connect() as conn:
        return contract.run(b.ctx(conn), contract.input_model(**fields))


def _states(b: Books, run=RUN) -> dict:
    data = _read(b, "get_pay_run", run=run).data
    return {row["account"]: (row["paid"], row["open"], row["state"]) for row in data["accounts"]}


def _ledger_count(b: Books) -> int:
    with b.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.ledger_entry).where(
            m.ledger_entry.c.company_id == b.company)).scalar_one()


def test_a_link_shows_its_card_and_posts_nothing(engine):
    b = _paid_books(engine)
    assert _states(b) == {"2120": ("0.00", "3911.37", "open"), "2130": ("0.00", "1121.13", "open"),
                          "2140": ("0.00", "350.01", "open")}
    entry = _entry(b, debits=(("2120", "3911.37"), ("2130", "1121.13")))
    before = _ledger_count(b)
    card = _propose(b, "link_pay_run_payment",
                    {"run": RUN, "entry": entry, "account": "2120", "amount": "3000"})
    assert card.status == "card", card.text
    shown = _card_text(card)
    for words in (f"Pay run: {RUN} (Acme Payroll run R-0101)", f"Entry: {entry}", "Date: 2026-10-16",
                  "Account: 2120 Accrued Payroll", "Amount: 3,000.00", "Open after: 911.37",
                  "Nothing is posted and no money moves."):
        assert words in shown, shown
    assert card.card["needs"]["amount"] == "3000.00"
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    assert _ledger_count(b) == before
    assert _states(b)["2120"] == ("3000.00", "911.37", "part paid")
    _link(b, entry, "2130", "1121.13")
    assert _states(b)["2130"] == ("1121.13", "0.00", "paid")
    got = _read(b, "get_pay_run", run=RUN)
    assert got.data["paid"] == "part paid"
    assert [(r["entry"], r["date"], r["account"], r["amount"]) for r in got.data["links"]] == [
        (entry, "2026-10-16", "2120", "3000.00"), (entry, "2026-10-16", "2130", "1121.13")]
    assert "2120 Accrued Payroll: part paid, paid 3000.00, open 911.37" in got.text
    listed = _read(b, "list_pay_runs")
    assert listed.data["runs"][0]["paid"] == "part paid"
    assert "2120 part paid, 2130 paid, 2140 open" in listed.text


def test_a_run_paid_in_full_says_paid(engine):
    b = _paid_books(engine)
    assert _read(b, "list_pay_runs").data["runs"][0]["paid"] == "open"
    entry = _entry(b, debits=(("2120", "3911.37"), ("2130", "1121.13"), ("2140", "350.01")))
    for account, amount in (("2120", "3911.37"), ("2130", "1121.13"), ("2140", "350.01")):
        _link(b, entry, account, amount)
    assert _read(b, "get_pay_run", run=RUN).data["paid"] == "paid"


def test_the_import_card_says_the_link_is_open_and_links_nothing(engine):
    b = _books(engine)
    _map(b, adds=ADDS)
    _entry(b, day="2026-10-14")
    card = _propose(b, "import_pay_run", {
        "provider": "Acme Payroll", "run_id": "R-0101", "pay_date": "2026-10-15", "period_start": "2026-10-01",
        "period_end": "2026-10-15", "lines": TYPED})
    assert "link that entry to this pay run" in _card_text(card)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"
    assert _states(b)["2120"] == ("0.00", "3911.37", "open")


def test_a_link_the_books_cannot_hold_is_refused(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("2120", "5000.00"),))
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2130", amount="1.00")
    assert (code, words) == ("pay_not_debited", f"{entry} does not debit 2130 Federal Withholding Payable, so it "
                             "does not pay it. Name an entry that does, or record one first.")
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="1100", amount="1.00")
    assert (code, words) == ("pay_run_account", f"{RUN} owes nothing on 1100 Bank. Name one of its accounts: "
                             "2120, 2130, 2140.")
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2120", amount="3911.38")
    assert (code, words) == ("pay_over_open", f"{RUN} has 3911.37 open on 2120 Accrued Payroll, and 3911.38 is "
                             "more. Link 3911.37 or less.")
    short = _entry(b, debits=(("2120", "100.00"),))
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=short, account="2120", amount="100.01")
    assert (code, words) == ("pay_over_entry", f"{short} has 100.00 left on 2120 Accrued Payroll, and 100.01 is "
                             "more. Link 100.00 or less.")
    _link(b, short, amount="60.00")
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=short, account="2120", amount="10.00")
    assert (code, words) == ("pay_link_exists", f"{short} is already linked to {RUN} on 2120 Accrued Payroll. "
                             "Take that link back first, then link the new amount.")
    for bad in ("0", "-1.00", "1.001", "ten"):
        assert _refused(b, "link_pay_run_payment", run=RUN, entry=short, account="2130", amount=bad)[0] \
            == "pay_bad_amount"
    assert _refused(b, "link_pay_run_payment", run=RUN, entry="JE-2026-09999", account="2120",
                    amount="1.00")[0] == "pay_unknown_entry"
    assert _refused(b, "unlink_pay_run_payment", run=RUN, entry=entry)[0] == "pay_no_link"


def test_two_runs_share_one_entry_and_each_holds_only_what_is_left(engine):
    b = _paid_books(engine)
    second = _import(b, run_id="R-0102", pay_date="2026-10-18")
    entry = _entry(b, day="2026-10-20", debits=(("2120", "5000.00"),))
    _link(b, entry)
    code, words = _refused(b, "link_pay_run_payment", run=second, entry=entry, account="2120", amount="1088.64")
    assert code == "pay_over_entry" and "has 1088.63 left" in words, words
    _link(b, entry, amount="1088.63", run=second)
    assert _states(b, second)["2120"] == ("1088.63", "2822.74", "part paid")


def test_an_entry_dated_before_the_pay_date_is_linked_and_said(engine):
    b = _paid_books(engine)
    entry = _entry(b, day="2026-10-13")
    card = _propose(b, "link_pay_run_payment",
                    {"run": RUN, "entry": entry, "account": "2120", "amount": "3911.37"})
    assert "before the pay date 2026-10-15" in _card_text(card), _card_text(card)
    assert approvals.approve(b.engine, card.approval_id, card.digest).status == "committed"


def test_an_entry_moved_off_the_wage_account_is_not_linked(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    moved = _do(b, "recategorize_transaction", voucher=entry, line=1, account="6110").data["number"]
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2120", amount="1.00")
    assert (code, words) == ("pay_entry_moved", f"{entry} no longer pays 2120 Accrued Payroll: {moved} moved that "
                             f"line to another account. Link an entry that debits it, or reverse {moved} first.")
    _do(b, "reverse_journal", journal=moved)
    _link(b, entry)


def test_a_move_of_the_other_line_and_the_move_journal_are_not_linked(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    moved = _do(b, "recategorize_transaction", voucher=entry, line=2, account="2130").data["number"]
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2120", amount="1.00")
    assert (code, words) == ("pay_entry_moved", f"{moved} moved a line of {entry} to another account, so the books "
                             f"no longer show what {entry} paid. Reverse {moved} first, then link {entry}.")
    owed = _entry(b, debits=(("6110", "10.00"),), credit="2120")
    taken_off = _do(b, "recategorize_transaction", voucher=owed, line=2, account="2130").data["number"]
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=taken_off, account="2120", amount="1.00")
    assert (code, words) == ("pay_entry_moved", f"{taken_off} moved a line of another entry to another account, so "
                             "no money paid it. Name the entry that paid from the bank.")


def test_an_entry_corrected_onto_the_wage_account_is_recorded_again(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("6110", "3911.37"),))
    moved = _do(b, "recategorize_transaction", voucher=entry, line=1, account="2120").data["number"]
    way = (f"Undo {moved}, then undo {entry}, and record it again against 2120 Accrued Payroll. Then link the new "
           "entry.")
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2120", amount="3911.37")
    assert (code, words) == ("pay_entry_moved", f"{moved} moved a line of {entry} to 2120 Accrued Payroll, so the "
                             f"books do not show {entry} as a payment of it. {way}")
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=moved, account="2120", amount="3911.37")
    assert (code, words) == ("pay_entry_moved", f"{moved} moved a line of {entry} to 2120 Accrued Payroll, so no "
                             f"money paid {moved}. {way}")
    _do(b, "reverse_journal", journal=moved)
    _do(b, "reverse_journal", journal=entry)
    _link(b, _entry(b))
    assert _states(b)["2120"] == ("3911.37", "0.00", "paid")


def test_an_entry_moved_twice_is_undone_from_the_last_move(engine):
    b = _paid_books(engine)
    entry = _entry(b, debits=(("6110", "3911.37"),))
    first = _do(b, "recategorize_transaction", voucher=entry, line=1, account="6120").data["number"]
    second = _do(b, "recategorize_transaction", voucher=first, line=2, account="2120").data["number"]
    way = (f"Undo {second}, then undo {first}, then undo {entry}, and record it again against 2120 Accrued Payroll. "
           "Then link the new entry.")
    for named in (entry, second):
        code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=named, account="2120", amount="1.00")
        assert code == "pay_entry_moved" and words.endswith(way), words
    for journal in (second, first, entry):
        _do(b, "reverse_journal", journal=journal)


def test_a_run_that_owes_on_no_liability_account_says_so(engine):
    b = _books(engine)
    _, out = b.run("set_payroll_map", provider="Acme Payroll",
                   rows=[{"code": "GROSS", "account": "6110"}, {"code": "NET", "account": "6120"}],
                   add_accounts=ADDS)
    assert out.status == "committed", out.text
    assert _import(b, lines=[{"code": "GROSS", "debit": "100.00"}, {"code": "NET", "credit": "100.00"}]) == RUN
    entry = _entry(b, debits=(("2120", "100.00"),))
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=entry, account="2120", amount="100.00")
    assert (code, words) == ("pay_run_account", f"{RUN} owes nothing on 2120 Accrued Payroll. It owes nothing on a "
                             "liability account.")
    got = _read(b, "get_pay_run", run=RUN)
    assert (got.data["paid"], got.data["accounts"], got.data["links"]) == ("nothing owed", [], [])
    assert _read(b, "list_pay_runs").data["runs"][0]["paid"] == "nothing owed"


def test_an_entry_made_from_a_bank_line_is_linked(engine):
    b = _paid_books(engine)
    _do(b, "import_statement", account="1100", file_name="bank.csv",
        content="date,amount,description,reference\n2026-10-16,-3911.37,Acme Payroll,R-0101\n")
    number = _do(b, "post_line_entry", account="1100", statement="bank.csv", line_no=1,
                 entry_kind="expense", to_account="2120").data["number"]
    _link(b, number)
    assert _states(b)["2120"] == ("3911.37", "0.00", "paid")


def test_a_link_holds_the_run_and_the_entry_until_it_is_taken_back(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    _link(b, entry)
    code, words = _refused(b, "reverse_pay_run", run=RUN)
    assert (code, words) == ("held_by_payment", f"{RUN} is paid by {entry}, so it cannot be reversed. Take back "
                             f"the link of {entry} first, then reverse the pay run.")
    undo = _propose(b, "reverse_journal", {"journal": entry})  # the answer ends with the undo: the card says so
    assert undo.status == "card", undo.text
    assert (f"Wages: {entry} paid {RUN}. From 26 Oct 2026 this pay run owes 3,911.37 again."
            in _card_text(undo)), _card_text(undo)
    for line in (1, 2):
        code, words = _refused(b, "recategorize_transaction", voucher=entry, line=line, account="2130")
        assert (code, words) == ("held_by_pay_run", f"Line {line} of {entry} belongs to a payment linked to pay "
                                 f"run {RUN}, so it cannot be moved. Take back the link to {RUN} first, then "
                                 "move the line.")
    taken = _propose(b, "unlink_pay_run_payment", {"run": RUN, "entry": entry})
    assert taken.status == "card", taken.text
    assert "Open after: 3,911.37" in _card_text(taken), _card_text(taken)
    assert approvals.approve(b.engine, taken.approval_id, taken.digest).status == "committed"
    assert _states(b)["2120"] == ("0.00", "3911.37", "open")
    same_day = _entry(b, day="2026-10-26")
    _do(b, "reverse_journal", journal=same_day)
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=same_day, account="2120", amount="1.00")
    assert (code, words) == ("pay_entry_reversed", f"{same_day} is reversed, so it pays nothing. Link the entry "
                             "that replaced it.")
    other = _entry(b)
    _do(b, "reverse_pay_run", run=RUN)
    code, words = _refused(b, "link_pay_run_payment", run=RUN, entry=other, account="2120", amount="1.00")
    assert (code, words) == ("pay_run_reversed", f"{RUN} is reversed, so nothing is linked to it. Link the "
                             "payment to the run that replaced it.")
    assert "accounts" not in _read(b, "get_pay_run", run=RUN).data


def test_a_link_taken_back_can_be_made_again(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    _link(b, entry, amount="100.00")
    _do(b, "unlink_pay_run_payment", run=RUN, entry=entry, account="2120")
    _link(b, entry)
    assert _states(b)["2120"] == ("3911.37", "0.00", "paid")


def test_a_second_link_made_in_between_is_seen_by_the_older_card(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    other = _entry(b)
    card = _propose(b, "link_pay_run_payment",
                    {"run": RUN, "entry": entry, "account": "2120", "amount": "3911.37"})
    _link(b, other, amount="1.00")
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status != "committed", out.text
    assert _states(b)["2120"] == ("1.00", "3910.37", "part paid")


def test_each_company_links_only_its_own_runs_and_entries(engine):
    if IS_SQLITE_RUN:
        pytest.skip("a second company; SQLite books hold one")
    first = _paid_books(engine)
    second = Books(first.engine, "Harbor Co")
    _map(second, adds=ADDS)
    run = _import(second)
    entry = _entry(second)
    mine = _entry(first)
    assert _refused(first, "link_pay_run_payment", run=RUN, entry="JE-2026-00009", account="2120",
                    amount="1.00")[0] == "pay_unknown_entry"
    _link(second, entry, run=run)
    assert _states(first)["2120"] == ("0.00", "3911.37", "open")
    _link(first, mine)
    assert _states(second, run)["2120"] == ("3911.37", "0.00", "paid")


def _person(b: Books, name: str, rights):
    if IS_SQLITE_RUN:
        pytest.skip("a second person; SQLite books are single-person")
    with b.engine.begin() as conn:
        token = admin.add_principal(conn, name, list(rights), [b.company])
        return principals.authenticate(conn, token)


def test_a_second_person_approves_and_taking_back_needs_the_reverse_right(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    clerk = _person(b, "Clerk", ["view", "draft", "approve", "post"])
    lead = _person(b, "Lead", ["view", "draft", "approve", "post", "reverse"])
    card = _propose(b, "link_pay_run_payment",
                    {"run": RUN, "entry": entry, "account": "2120", "amount": "3911.37"})
    out = approvals.approve(b.engine, card.approval_id, card.digest, principal=clerk)
    assert out.status == "committed", out.text
    back = _propose(b, "unlink_pay_run_payment", {"run": RUN, "entry": entry})
    with pytest.raises(Refusal) as caught:
        approvals.approve(b.engine, back.approval_id, back.digest, principal=clerk)
    assert caught.value.code == "forbidden"
    assert approvals.approve(b.engine, back.approval_id, back.digest, principal=lead).status == "committed"


def test_books_with_the_app_off_still_undo_an_entry(engine):
    b = _paid_books(engine)
    entry = _entry(b)
    with b.engine.begin() as conn:
        disable_plugin(conn, "payroll_import")
    _do(b, "reverse_journal", journal=entry)


def _older_books(b: Books) -> None:
    """The books as the first payroll migration left them: no link table, the branch at its first revision."""
    with b.engine.begin() as conn:
        conn.execute(text("DROP TABLE wage_payment"))
        conn.execute(text("DROP TABLE pay_run_payment"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'pay_0001_runs' "
                          "WHERE version_num = 'pay_0003_wage_answers'"))


def test_update_of_older_books_adds_the_links_and_keeps_the_runs(request, engine):
    b = _paid_books(engine)
    entry = _entry(b)
    _older_books(b)
    role = None
    if not IS_SQLITE_RUN:
        from sqlalchemy.engine import make_url

        role = make_url(request.getfixturevalue("runtime_login")).username
    result = books_update.update(b.engine, role)
    assert result["updated"] is True, result
    assert "pay_run_payment" in inspect(b.engine).get_table_names()
    _link(b, entry)
    assert _states(b)["2120"] == ("3911.37", "0.00", "paid")


@pytest.mark.postgres_only("migration history")
def test_the_link_migration_will_not_drop_a_link(engine):
    from alembic import command

    from erpclaw_core import migrate

    b = _paid_books(engine)
    _link(b, _entry(b))
    with b.engine.begin() as conn, pytest.raises(RuntimeError, match="linked"):
        command.downgrade(migrate.config(conn), "pay_0001_runs")
    with b.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(pt.pay_run_payment)).scalar_one() == 1


@pytest.mark.postgres_only("restore into a new server database")
def test_restore_keeps_the_links_and_upgrades_an_older_backup(engine, tmp_path):
    from backup.backup_support import drop_made, new_target, open_target
    from erpclaw_core import backup as bk
    from erpclaw_core import backup_reflect, restore_upgrade

    b = _paid_books(engine)
    _link(b, _entry(b))
    try:
        for name, older in (("linked", False), ("older", True)):
            if older:
                _older_books(b)
            (backup_reflect.backup if older else bk.backup)(b.engine, tmp_path / name)
            target = new_target()
            (restore_upgrade.restore if older else bk.restore)(tmp_path / name, target)
            restored = open_target(target)
            try:
                with restored.connect() as conn:
                    kept = conn.execute(select(func.count()).select_from(pt.pay_run_payment)).scalar_one()
                    assert kept == (0 if older else 1)
            finally:
                restored.dispose()
    finally:
        drop_made()
