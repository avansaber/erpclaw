"""The card of a bank statement through the tools: what is not at the bank yet, the pairs, the marks, old items.

Fresh made-up books, through the door. Money comes in and goes out of 1120 by transfers from and to 1110.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import reconcile
from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import new_id

HEAD = "date,amount,description,reference\n"


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-20")
    eng = empty_books()
    try:
        setup.create_company(eng, "Harbor Lamps")
        db.mark_demo(eng)
        owner = door.person(eng)
        _done(eng, owner, "add_cash_account", {})
        _done(eng, owner, "add_bank_account", {"name": "Harbor Checking"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _card(engine, owner, action, fields) -> dict:
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _approve(engine, owner, card) -> dict:
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _done(engine, owner, action, fields) -> dict:
    return _approve(engine, owner, _card(engine, owner, action, fields))


def _money(engine, owner, amount: str, day: str) -> None:
    """A transfer into the bank (above zero) or out of it."""
    source, destination = ("1110", "1120") if not amount.startswith("-") else ("1120", "1110")
    _done(engine, owner, "record_transfer", {"source": source, "destination": destination,
                                             "amount": amount.lstrip("-"), "date": day})


def _file(engine, owner, name: str, rows) -> None:
    content = HEAD + "".join(f"{d},{a},{text},{name}-{n}\n" for n, (d, a, text) in enumerate(rows, 1))
    _done(engine, owner, "import_statement", {"account": "1120", "file_name": name, "content": content})


def _reconcile(name: str, day: str, closing: str, **more) -> dict:
    return {"account": "1120", "statement": name, "statement_date": day, "closing_balance": closing, **more}


def _rows(card, label) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _status(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement.c.name, t.statement.c.status)).all())


def _books_start(engine, day: str) -> None:
    """The books start on this day, as the set-up of a company writes it."""
    with engine.begin() as conn:
        company = conn.execute(select(m.company.c.id)).scalar_one()
        conn.execute(m.audit_log.insert().values(
            id=new_id(), company_id=company, at=datetime(2024, 1, 1, tzinfo=timezone.utc), actor="test",
            action="set_up_company", detail=json.dumps({"books_start": day})))


def test_a_check_of_the_last_days_is_not_at_the_bank_yet_and_the_month_closes(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-10-05")
    _money(engine, owner, "-100.00", "2026-10-30")
    _file(engine, owner, "oct.csv", [("2026-10-05", "1000.00", "DEPOSIT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1000.00"))
    assert _rows(card, "Difference") == ["0.00"]
    [listed] = _rows(card, "Not at the bank yet")
    assert listed.startswith("30 Oct ") and listed.endswith(" -100.00, 1 day"), listed
    assert _rows(card, "Total of the list") == ["-100.00, 1 line"]
    posted = _approve(engine, owner, card)
    assert posted["text"].endswith(" closed to 31 Oct 2026. Not at the bank yet: 1 line, -100.00"), posted
    assert _status(engine) == {"oct.csv": "reconciled"}
    with engine.connect() as conn:
        [run] = conn.execute(select(t.run)).mappings().all()
    assert run["lines_to"] is not None and run["start_day"] is None


def test_a_fee_beside_a_far_larger_payment_is_not_named_with_its_amount(books):
    engine, owner = books
    _money(engine, owner, "2000.00", "2026-10-05")
    _money(engine, owner, "-1592.00", "2026-10-30")
    _file(engine, owner, "oct.csv", [("2026-10-05", "2000.00", "DEPOSIT"), ("2026-10-31", "-24.00", "FEE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1976.00"))
    assert _rows(card, "Open line") == [
        "Line 2 -24.00: nothing in the books has this amount. Make the entry from this line. "
        "If it is one part of a larger payment, pair it as a part"]
    assert "-1,592.00" not in " ".join(_rows(card, "Open line"))


def test_a_far_larger_payment_of_another_week_gives_only_the_plain_words(books):
    engine, owner = books
    _money(engine, owner, "2000.00", "2026-10-05")
    _money(engine, owner, "-1592.00", "2026-10-10")
    _file(engine, owner, "oct.csv", [("2026-10-05", "2000.00", "DEPOSIT"), ("2026-10-31", "-24.00", "FEE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1976.00"))
    assert _rows(card, "Open line") == [
        "Line 2 -24.00: nothing in the books has this amount. Make the entry from this line"]


def test_a_near_amount_is_still_named_as_a_part(books):
    engine, owner = books
    _money(engine, owner, "2000.00", "2026-10-05")
    _money(engine, owner, "-500.00", "2026-10-30")
    _file(engine, owner, "oct.csv", [("2026-10-05", "2000.00", "DEPOSIT"), ("2026-10-31", "-512.00", "PAYMENT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1488.00"))
    [row] = _rows(card, "Open line")
    assert row.startswith("Line 2 -512.00: the books have -500.00 (")
    assert row.endswith("). Pair it as a part, then book the rest of -12.00")


def _open_line(engine, owner, books_lines, amount: str) -> list[str]:
    """The Open line rows for one bank line of `amount` on 31 Oct, with books lines of (amount, day)."""
    _money(engine, owner, "2000.00", "2026-10-05")
    for a, day in books_lines:
        _money(engine, owner, a, day)
    _file(engine, owner, "oct.csv", [("2026-10-05", "2000.00", "DEPOSIT"), ("2026-10-31", amount, "PAYMENT")])
    closing = f"{Decimal('2000.00') + Decimal(amount):.2f}"
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", closing))
    return _rows(card, "Open line")


def test_four_near_amounts_give_the_three_nearest_first(books):
    engine, owner = books
    # the oldest line is the farthest in size, so an order by day would give another answer
    rows = _open_line(engine, owner, [("-103.00", "2026-10-28"), ("-101.00", "2026-10-29"),
                                      ("-100.00", "2026-10-30"), ("-99.00", "2026-10-31")], "-98.00")
    assert len(rows) == 3, rows
    assert [r.split("the books have ")[1].split(" (")[0] for r in rows] == ["-99.00", "-100.00", "-101.00"]
    assert "-103.00" not in " ".join(rows)


def test_a_difference_of_one_fifth_of_the_larger_amount_is_near_and_a_cent_more_is_not(books):
    engine, owner = books
    [row] = _open_line(engine, owner, [("-100.00", "2026-10-30")], "-125.00")
    assert row.startswith("Line 2 -125.00: the books have -100.00 (")
    assert row.endswith("). Pair it as a part, then book the rest of -25.00")


def test_one_cent_above_one_fifth_is_not_named(books):
    engine, owner = books
    [row] = _open_line(engine, owner, [("-100.00", "2026-10-30")], "-125.01")
    assert row == "Line 2 -125.01: nothing in the books has this amount. Make the entry from this line"


def test_a_near_books_line_that_is_larger_is_named_with_both_ways(books):
    engine, owner = books
    [row] = _open_line(engine, owner, [("-125.00", "2026-10-30")], "-100.00")
    assert row.startswith("Line 2 -100.00: the books have -125.00 (")
    assert row.endswith("). If this line is a part of it, pair it as a part; -25.00 of it stays on the list. "
                        "Else make the entry from this line")


def test_two_payments_of_one_day_each_pair_their_own_amount(books):
    engine, owner = books
    _money(engine, owner, "-30.00", "2026-10-28")
    _money(engine, owner, "-70.00", "2026-10-28")
    _file(engine, owner, "oct.csv", [("2026-10-29", "-70.00", "PAYMENT"), ("2026-10-29", "-30.00", "PAYMENT")])
    _approve(engine, owner, _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "-100.00")))
    with engine.connect() as conn:
        pairs = conn.execute(select(t.statement_line.c.amount, t.link.c.allocated_amount, t.link.c.pair_kind)
                             .join(t.link, t.link.c.statement_line_id == t.statement_line.c.id)
                             .order_by(t.statement_line.c.line_no)).all()
    assert [(a, b, k) for a, b, k in pairs] == [(Decimal("-70.00"), Decimal("-70.00"), "equal"),
                                               (Decimal("-30.00"), Decimal("-30.00"), "equal")]
    assert _status(engine) == {"oct.csv": "reconciled"}


def test_october_with_a_fee_closes_after_november(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-10-05")
    _money(engine, owner, "-100.00", "2026-10-30")
    _file(engine, owner, "oct.csv", [("2026-10-05", "1000.00", "DEPOSIT"), ("2026-10-31", "-15.00", "SERVICE FEE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "985.00"))
    [check] = [row["amounts"] for row in card["rows"] if row["label"] == "Open line"]
    assert _rows(card, "Open line") == [
        "Line 2 -15.00: nothing in the books has this amount. Make the entry from this line. "
        "If it is one part of a larger payment, pair it as a part"] and check == ["-15.00"]
    posted = _approve(engine, owner, card)
    assert posted["text"].endswith(" stays open: difference -15.00, 1 bank line without a pair"), posted
    _done(engine, owner, "post_line_entry", {"account": "1120", "statement": "oct.csv", "line_no": 2,
                                             "entry_kind": "expense", "to_account": "6300"})
    _file(engine, owner, "nov.csv", [("2026-11-04", "-100.00", "CHECK")])
    _done(engine, owner, "reconcile_account", _reconcile("nov.csv", "2026-11-30", "885.00"))
    assert _status(engine) == {"oct.csv": "draft", "nov.csv": "reconciled"}
    refused = door.act(engine, "remove_statement", {"account": "1120", "statement": "oct.csv"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_counted"), refused
    assert refused["text"] == ("Line 1 of oct.csv is counted by the closing of 2026-11-30, so oct.csv cannot be "
                               "removed. Open that closing again first.")
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "985.00"))
    assert _rows(card, "Difference") == ["0.00"] and _rows(card, "Open line") == []
    _approve(engine, owner, card)
    assert _status(engine) == {"oct.csv": "reconciled", "nov.csv": "reconciled"}


def test_a_locked_month_takes_a_closing(books):
    engine, owner = books
    _money(engine, owner, "500.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-06", "500.00", "DEPOSIT")])
    with engine.begin() as conn:
        conn.execute(m.fiscal_period.update().where(
            m.fiscal_period.c.start_date <= date(2026, 10, 31),
            m.fiscal_period.c.end_date >= date(2026, 10, 31)).values(
            status="locked"))
    _done(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "500.00"))
    assert _status(engine) == {"oct.csv": "reconciled"}


def test_explain_difference_gives_the_words_of_the_card(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-10-05")
    _money(engine, owner, "-100.00", "2026-10-30")
    _money(engine, owner, "-40.00", "2026-10-20")
    _file(engine, owner, "oct.csv", [("2026-10-05", "1000.00", "DEPOSIT"), ("2026-10-21", "-40.00", "CARD"),
                                     ("2026-10-31", "-12.00", "SERVICE FEE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "948.00"))
    answered = door.act(engine, "explain_difference", {"account": "1120", "statement": "oct.csv",
                                                       "closing_balance": "948.00"}, owner)
    assert answered["kind"] == "read", answered
    assert answered["data"]["statement_date"] == "2026-10-31"
    shown = [(row["label"], row["value"]) for row in card["rows"] if row["label"] != "Company"]
    assert [(row["label"], row["value"]) for row in answered["data"]["rows"]] == shown
    assert ("Difference", "-12.00") in shown and ("Total of the list", "-100.00, 1 line") in shown
    for label, value in shown:
        assert f"{label}: {value}" in answered["text"]


def test_a_line_from_before_the_first_day_of_the_books_counts_as_seen(books):
    engine, owner = books
    _books_start(engine, "2026-10-01")
    _money(engine, owner, "5000.00", "2026-10-01")
    _money(engine, owner, "200.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-09-01", "-4200.00", "RENT"), ("2026-10-01", "5000.00", "DEPOSIT"),
                                     ("2026-10-05", "200.00", "DEPOSIT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "5200.00"))
    assert _rows(card, "Before the books") == [
        "Line 1 of 1 Sep -4,200.00 is from before the first day of your books. It counts as seen"]
    assert _rows(card, "Open line") == [] and _rows(card, "Difference") == ["0.00"]
    _approve(engine, owner, card)
    assert _status(engine) == {"oct.csv": "reconciled"}


def test_a_line_that_came_twice_is_marked_and_the_mark_stays_after_the_closing(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-01-02")
    _money(engine, owner, "-30.00", "2026-01-05")
    _file(engine, owner, "jan.csv", [("2026-01-02", "1000.00", "DEPOSIT"), ("2026-01-05", "-30.00", "Coffee Shop"),
                                     ("2026-01-05", "-30.00", "COFFEE  SHOP")])
    card = _card(engine, owner, "reconcile_account", _reconcile("jan.csv", "2026-01-31", "970.00"))
    assert _rows(card, "May have come twice") == [
        "Line 2 -30.00 Coffee Shop and line 3 -30.00 COFFEE  SHOP of the same day. If one came twice, say "
        "'line 3 is the same as line 2'"]
    card = _card(engine, owner, "reconcile_account", _reconcile(
        "jan.csv", "2026-01-31", "970.00", same_lines=[{"line_no": 3, "same_as": 2}]))
    assert _rows(card, "Same as") == ["Line 3 is the same as line 2"]
    assert _rows(card, "Open line") == [] and _rows(card, "Difference") == ["0.00"]
    _approve(engine, owner, card)
    assert _status(engine) == {"jan.csv": "reconciled"}
    with engine.connect() as conn:
        lines = conn.execute(select(t.statement_line.c.id, t.statement_line.c.same_as_line_id)
                             .order_by(t.statement_line.c.line_no)).all()
    assert lines[2][1] == lines[1][0]
    _file(engine, owner, "feb.csv", [("2026-02-03", "-0.50", "FEE")])
    refused = door.act(engine, "reconcile_account", _reconcile(
        "feb.csv", "2026-02-28", "969.50", same_lines=[{"line_no": 3, "statement": "jan.csv"}]), owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "line_counted", "same_lines.0"), refused
    refused = door.act(engine, "remove_statement", {"account": "1120", "statement": "feb.csv"}, owner)
    assert refused["kind"] == "card", refused  # a draft that nothing stands on can still be removed


def test_an_old_item_is_from_before_the_first_day_of_the_books(books):
    engine, owner = books
    _books_start(engine, "2026-02-01")
    _money(engine, owner, "1000.00", "2026-02-01")
    # check 881 was written before the books start: the bank still holds its 400.00, the books do not
    _file(engine, owner, "feb.csv", [("2026-02-01", "1000.00", "DEPOSIT"), ("2026-02-02", "-400.00", "CHECK 881")])
    card = _card(engine, owner, "reconcile_account", _reconcile("feb.csv", "2026-02-28", "1000.00"))
    assert _rows(card, "Open line") == [
        "Line 2 -400.00: nothing in the books has this amount. Make the entry from this line"]
    refused = door.act(engine, "reconcile_account", _reconcile(
        "feb.csv", "2026-02-28", "1000.00",
        old_items=[{"date": "2026-02-20", "number": "881", "amount": "-400.00"}]), owner)
    assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "old_item_day", "old_items.0"), refused
    card = _card(engine, owner, "reconcile_account", _reconcile(
        "feb.csv", "2026-02-28", "1000.00",
        old_items=[{"date": "2026-01-30", "number": "881", "amount": "-400.00"}]))
    assert _rows(card, "Old item") == ["old.1: check 881 of 30 Jan -400.00"]
    assert _rows(card, "Pair")[-1] == "Line 2 -400.00 with old check 881 (old.1)"
    assert _rows(card, "Open line") == [] and _rows(card, "Difference") == ["0.00"]
    _approve(engine, owner, card)
    assert _status(engine) == {"feb.csv": "reconciled"}
    with engine.connect() as conn:
        [item] = conn.execute(select(t.old_item)).mappings().all()
        [link] = conn.execute(select(t.link).where(t.link.c.posting_id == item["id"])).mappings().all()
    assert (item["number"], item["amount"], link["books_line_no"], link["pair_kind"]) == (
        "881", Decimal("-400.00"), 0, "equal")


def test_a_file_stays_while_a_line_of_another_file_is_marked_as_the_same(books):
    engine, owner = books
    _money(engine, owner, "-30.00", "2026-01-05")
    _file(engine, owner, "a.csv", [("2026-01-05", "-30.00", "CARD")])
    _file(engine, owner, "b.csv", [("2026-01-05", "-30.00", "CARD")])
    card = _card(engine, owner, "reconcile_account", _reconcile(  # a closing balance typed wrong: no closing
        "b.csv", "2026-01-31", "-35.00", same_lines=[{"line_no": 1, "same_as": 1, "same_as_statement": "a.csv"}]))
    assert _rows(card, "Same as") == ["Line 1 is the same as line 1 of a.csv"]
    _approve(engine, owner, card)
    assert _status(engine) == {"a.csv": "draft", "b.csv": "draft"}
    refused = door.act(engine, "remove_statement", {"account": "1120", "statement": "a.csv"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_line_marked"), refused
    assert refused["text"] == ("Line 1 of b.csv is marked as the same as line 1 of a.csv, so a.csv cannot be "
                               "removed. Take that mark back first.")
    _done(engine, owner, "remove_statement", {"account": "1120", "statement": "b.csv"})
    assert _status(engine) == {"a.csv": "draft"}


def test_a_pair_far_apart_names_the_amount_before_the_text(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-09-01")
    _money(engine, owner, "-250.00", "2026-09-05")
    _file(engine, owner, "oct.csv", [("2026-09-01", "1000.00", "DEPOSIT"), ("2026-10-20", "-250.00", "PETROL STATION")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "750.00"))
    assert _rows(card, "Look at this pair") == [
        "Line 2 -250.00 PETROL STATION of 20 Oct with TR-2026-00002 (2.2), of 5 Sep, 45 days apart. If this is not "
        "the same money, make the entry for line 2"]


def test_a_pair_with_an_undone_line_and_a_pair_with_its_undo_are_named(books):
    engine, owner = books
    _money(engine, owner, "150.00", "2026-10-05")
    _done(engine, owner, "reverse_transfer", {"transfer": "TR-2026-00001", "date": "2026-10-06"})
    _file(engine, owner, "oct.csv", [("2026-10-05", "150.00", "DEPOSIT"), ("2026-10-06", "-150.00", "RETURN")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "0.00"))
    assert _rows(card, "Look at this pair") == [
        "Line 1 +150.00 DEPOSIT with TR-2026-00001 (1.1), which was undone on " + "6 Oct" + ". If this is not the "
        "same money, make the entry for line 1",
        "Line 2 -150.00 RETURN with the undo of TR-2026-00001 (2.1). If this is not the same money, make the entry "
        "for line 2"]
    assert _rows(card, "Pair") == ["Line 1 +150.00 with TR-2026-00001 (1.1)",
                                   "Line 2 -150.00 with Undo of TR-2026-00001 (2.1)"]


def test_an_open_line_names_a_group_and_a_books_line_that_another_line_holds(books):
    engine, owner = books
    _money(engine, owner, "-15.00", "2026-10-10")
    _money(engine, owner, "-100.00", "2026-10-14")
    _money(engine, owner, "-200.00", "2026-10-14")
    _file(engine, owner, "oct.csv", [("2026-10-10", "-15.00", "SERVICE FEE"), ("2026-10-15", "-300.00", "CHECKS"),
                                     ("2026-10-24", "-15.00", "CHECK 101")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "-330.00"))
    assert _rows(card, "Open line") == [
        "Line 2 -300.00: TR-2026-00002 and TR-2026-00003 add up to it. Pair them only if this is their money",
        "Line 3 -15.00 CHECK 101: the books have TR-2026-00001, but line 1 SERVICE FEE holds it. If line 3 is "
        "TR-2026-00001, make the entry for line 1 SERVICE FEE"]


def test_the_first_closing_names_its_start_day(books):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-09-20")
    _money(engine, owner, "200.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-05", "200.00", "DEPOSIT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1200.00"))
    assert _rows(card, "Difference") == ["0.00"]
    assert _rows(card, "Start day") == [
        "Books lines up to 4 Oct count as seen. The bank and the books agree on that day. If one of them was not at "
        "the bank then, name it"]


def test_the_gap_of_a_first_closing_and_of_a_later_month(books):
    engine, owner = books
    _books_start(engine, "2026-10-01")
    _money(engine, owner, "1000.00", "2026-10-02")
    _file(engine, owner, "oct.csv", [("2026-10-02", "1000.00", "DEPOSIT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1100.00"))
    assert _rows(card, "Gap") == ["100.00 is missing. Look for a check from before 1 Oct"]
    _done(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "1000.00"))
    _money(engine, owner, "50.00", "2026-11-03")
    _file(engine, owner, "nov.csv", [("2026-11-03", "50.00", "DEPOSIT")])
    card = _card(engine, owner, "reconcile_account", _reconcile("nov.csv", "2026-11-30", "1070.00"))
    assert _rows(card, "Gap") == [
        "A line is missing in the bank file, or the closing balance is not right. Import the file again"]


def test_an_undo_on_the_list_is_named_as_an_undo_and_can_be_set_against(books):
    engine, owner = books
    _money(engine, owner, "150.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-05", "150.00", "DEPOSIT")])
    _done(engine, owner, "reverse_transfer", {"transfer": "TR-2026-00001", "date": "2026-10-20"})
    _money(engine, owner, "150.00", "2026-10-25")
    card = _card(engine, owner, "reconcile_account", _reconcile(
        "oct.csv", "2026-10-31", "150.00", matches=[{"line_no": 1, "books_ref": "1.1"}]))
    assert _rows(card, "Not at the bank yet") == ["20 Oct Undo of TR-2026-00001 -150.00, 11 days",
                                                  "25 Oct TR-2026-00002 +150.00, 6 days"]
    assert _rows(card, "Set against each other") == [
        "Undo of TR-2026-00001 -150.00 and TR-2026-00002 +150.00 can be set against each other"]
    _approve(engine, owner, card)
    _file(engine, owner, "nov.csv", [("2026-11-03", "-20.00", "FEE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("nov.csv", "2026-11-30", "130.00"))
    assert _rows(card, "Undone, but paired") == [
        "TR-2026-00001 was undone, but line 1 of oct.csv DEPOSIT holds it. Book what line 1 of oct.csv was"]


def test_a_long_list_ends_with_the_count_and_the_total_and_a_full_card_keeps_its_open_lines(books, monkeypatch):
    engine, owner = books
    _money(engine, owner, "1000.00", "2026-10-01")
    rows = [("2026-10-01", "1000.00", "DEPOSIT")]
    for k in range(1, 26):  # each payment reaches the bank 10 days after its day: 25 pairs to look at
        day = date(2026, 10, 1) + timedelta(days=k)
        _money(engine, owner, f"-{k}.00", day.isoformat())
        rows.append(((day + timedelta(days=10)).isoformat(), f"-{k}.00", "PAYMENT"))
    rows.append(("2026-11-20", "-0.50", "FEE"))
    _file(engine, owner, "octnov.csv", rows)
    fields = _reconcile("octnov.csv", "2026-11-30", "674.50")
    card = _card(engine, owner, "reconcile_account", fields)
    looks = _rows(card, "Look at this pair")
    assert len(looks) == 21 and looks[-1] == "and 5 more, -115.00", looks
    assert _rows(card, "Open line") == ["Line 27 -0.50: nothing in the books has this amount. Make the entry from "
                                        "this line"]
    monkeypatch.setattr(reconcile, "CARD_ROWS", 12)
    card = _card(engine, owner, "reconcile_account", fields)
    labels = [row["label"] for row in card["rows"] if row["label"] != "Company"]
    assert labels[:8] == ["Statement", "Period", "Start", "Books total", "Statement total", "Closing", "Difference",
                          "Total of the list"]
    assert len(labels) == 13 and labels[-1] == "More", labels
    assert _rows(card, "Open line") == ["Line 27 -0.50: nothing in the books has this amount. Make the entry from "
                                        "this line"]


def test_two_open_lines_that_add_up_to_one_books_line_are_named_once_and_can_be_paired(books):
    engine, owner = books
    _money(engine, owner, "760.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-05", "300.00", "WIRE ONE"), ("2026-10-06", "460.00", "WIRE TWO")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "760.00"))
    assert _rows(card, "Open line") == [
        "Lines 1 and 2 add up to TR-2026-00001, 760.00. Pair both to it only if this is their money"]
    assert _rows(card, "Pair") == []
    told = door.act(engine, "explain_difference", {"account": "1120", "statement": "oct.csv",
                                                   "closing_balance": "760.00"}, owner)
    assert told["kind"] == "read", told
    assert "Lines 1 and 2 add up to TR-2026-00001, 760.00." in told["text"], told["text"]
    # The request that pairs both lines with the one books line exists, and it closes the statement.
    ref = told["data"]["not_at_the_bank_yet"][0]["ref"]
    paired = _card(engine, owner, "reconcile_account", _reconcile(
        "oct.csv", "2026-10-31", "760.00",
        matches=[{"line_no": 1, "books_ref": ref}, {"line_no": 2, "books_ref": ref}]))
    assert _rows(paired, "Open line") == []
    assert len(_rows(paired, "Pair")) == 2
    _approve(engine, owner, paired)
    assert _status(engine) == {"oct.csv": "reconciled"}


def test_an_open_line_the_first_line_does_not_name_still_has_its_own_row(books):
    engine, owner = books
    _money(engine, owner, "760.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-05", "300.00", "WIRE ONE")]
          + [("2026-10-06", "460.00", f"WIRE {n}") for n in ("TWO", "THREE", "FOUR", "FIVE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "760.00"))
    rows = _rows(card, "Open line")
    tail = " add up to TR-2026-00001, 760.00. Pair both to it only if this is their money"
    assert sorted(rows) == sorted(f"Lines 1 and {n}{tail}" for n in (2, 3, 4, 5)), rows


def test_the_second_line_of_a_pair_can_also_name_a_group(books):
    engine, owner = books
    _money(engine, owner, "760.00", "2026-10-05")
    _money(engine, owner, "180.00", "2026-10-06")
    _money(engine, owner, "300.00", "2026-10-07")
    _file(engine, owner, "oct.csv", [("2026-10-05", "280.00", "WIRE ONE"), ("2026-10-06", "480.00", "WIRE TWO")])
    fields = _reconcile("oct.csv", "2026-10-31", "1240.00")
    card = _card(engine, owner, "reconcile_account", fields)
    rows = _rows(card, "Open line")
    assert ("Lines 1 and 2 add up to TR-2026-00001, 760.00. Pair both to it only if this is their money") in rows, rows
    assert ("Line 2 +480.00: TR-2026-00002 and TR-2026-00003 add up to it. Pair them only if this is their money"
            ) in rows, rows
    told = door.act(engine, "explain_difference", {"account": "1120", "statement": "oct.csv",
                                                   "closing_balance": "1240.00"}, owner)
    assert told["kind"] == "read", told
    assert "Lines 1 and 2 add up to TR-2026-00001, 760.00." in told["text"], told["text"]


def test_two_open_lines_far_apart_or_of_other_sums_are_not_named(books):
    engine, owner = books
    _money(engine, owner, "760.00", "2026-10-05")
    _file(engine, owner, "oct.csv", [("2026-10-05", "300.00", "WIRE ONE"), ("2026-10-20", "460.00", "WIRE TWO"),
                                     ("2026-10-06", "450.00", "WIRE THREE")])
    card = _card(engine, owner, "reconcile_account", _reconcile("oct.csv", "2026-10-31", "760.00"))
    assert not any("add up to TR-2026-00001" in row for row in _rows(card, "Open line"))
