"""Take a line off the list of a bank statement, and open a closed statement again, through the tools.

Fresh made-up books. Money comes in and goes out of 1120 by transfers from and to 1110; an old check is a check from
before the first day of the books.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import new_id

HEAD = "date,amount,description,reference\n"
OLD_CHECK = {"date": "2025-12-28", "number": "881", "amount": "-400.00"}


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
        with eng.begin() as conn:  # the books start on 1 Jan 2026, as the set-up of a company writes it
            company = conn.execute(select(m.company.c.id)).scalar_one()
            conn.execute(m.audit_log.insert().values(
                id=new_id(), company_id=company, at=datetime(2024, 1, 1, tzinfo=timezone.utc), actor="test",
                action="set_up_company", detail=json.dumps({"books_start": "2026-01-01"})))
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


def _links(engine) -> int:
    with engine.connect() as conn:
        return len(conn.execute(select(t.set_against)).all())


def _listed(engine, owner, day: str) -> list[str]:
    """The documents that are not at the bank yet on a day, as `explain_difference` gives them."""
    answer = door.act(engine, "explain_difference", {
        "account": "1120", "statement": "jan.csv", "closing_balance": "1400.00", "statement_date": day}, owner)
    assert answer["kind"] == "read", answer
    return [row["document"] for row in answer["data"]["not_at_the_bank_yet"]]


def _refs(engine) -> list[str]:
    """The ref of each books line of the bank account, as the card names it, in the order of entry."""
    with engine.connect() as conn:
        rows = conn.execute(select(m.posting.c.seq, m.ledger_entry.c.line_no).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "1120").order_by(m.posting.c.seq, m.ledger_entry.c.line_no)).all()
    return [f"{seq}.{no}" for seq, no in rows]


def _january_with_an_old_check(engine, owner) -> None:
    """January is closed. Check 881, written in December, is not at the bank yet: it is on the list."""
    _money(engine, owner, "1000.00", "2026-01-05")
    _file(engine, owner, "jan.csv", [("2026-01-05", "1000.00", "DEPOSIT")])
    _done(engine, owner, "reconcile_account", _reconcile("jan.csv", "2026-01-31", "1400.00", old_items=[OLD_CHECK]))
    assert _status(engine) == {"jan.csv": "reconciled"}
    assert _listed(engine, owner, "2026-01-31") == ["old check 881"]


def _take_off(engine, owner, day: str, account: str) -> str:
    card = _card(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "to_account": account,
                                                    "date": day})
    return _approve(engine, owner, card)["data"]["number"]


def _debt_account(engine, owner) -> str:
    _done(engine, owner, "add_account", {"name": "Unclaimed Checks", "parent": "2000"})
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(m.account.c.name == "Unclaimed Checks")).scalar_one()


def test_an_old_check_is_taken_off_undone_taken_off_again_and_the_bank_pays_it(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    asked = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1"}, owner)
    assert (asked["kind"], asked["code"], asked["field"]) == ("refusal", "account_needed", "to_account"), asked
    assert asked["text"].startswith("The usual account is a debt account for unclaimed checks"), asked
    debt = _debt_account(engine, owner)
    asked = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1"}, owner)
    assert f"{debt} Unclaimed Checks" in asked["text"], asked

    card = _card(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "to_account": debt,
                                                    "date": "2026-02-10"})
    assert _rows(card, "Item") == ["old check 881 (old.1) -400.00 of 28 Dec"]
    assert _rows(card, "Entry") == ["+400.00 on 1120 Harbor Checking on 10 Feb 2026"]
    assert _rows(card, "Leave the list") == [
        "The item and this entry leave the list from 10 Feb 2026. Together they come to nothing, so no closing "
        "changes"]
    first = _approve(engine, owner, card)["data"]["number"]
    assert _links(engine) == 1
    assert _listed(engine, owner, "2026-02-28") == []
    assert _status(engine) == {"jan.csv": "reconciled"}          # the closing of January never changed

    _done(engine, owner, "reverse_journal", {"journal": first, "date": "2026-02-11"})
    assert _links(engine) == 0                                    # the undo takes the link back
    assert _listed(engine, owner, "2026-02-28") == ["old check 881"]

    second = _take_off(engine, owner, "2026-02-12", debt)
    assert _links(engine) == 1 and second != first
    assert _listed(engine, owner, "2026-02-28") == []

    _file(engine, owner, "feb.csv", [("2026-02-20", "-400.00", "CHECK 881")])
    card = _card(engine, owner, "reconcile_account", _reconcile("feb.csv", "2026-02-28", "1000.00"))
    assert _rows(card, "Open line") == ["old check 881 was taken off the list on 12 Feb. Undo that entry, then pair"]
    assert _rows(card, "Difference") == ["-400.00"]
    _done(engine, owner, "reverse_journal", {"journal": second, "date": "2026-02-21"})
    assert _links(engine) == 0
    card = _card(engine, owner, "reconcile_account", _reconcile(
        "feb.csv", "2026-02-28", "1000.00", matches=[{"line_no": 1, "books_ref": "old.1"}]))
    assert _rows(card, "Difference") == ["0.00"] and _rows(card, "Open line") == []
    _approve(engine, owner, card)
    assert _status(engine) == {"jan.csv": "reconciled", "feb.csv": "reconciled"}


def test_january_opens_again_with_february_and_both_close_again(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    _money(engine, owner, "200.00", "2026-02-03")
    _file(engine, owner, "feb.csv", [("2026-02-03", "200.00", "DEPOSIT"), ("2026-02-20", "-400.00", "CHECK 881")])
    _done(engine, owner, "reconcile_account", _reconcile(
        "feb.csv", "2026-02-28", "1200.00", matches=[{"line_no": 2, "books_ref": "old.1"}]))
    assert _status(engine) == {"jan.csv": "reconciled", "feb.csv": "reconciled"}
    with engine.connect() as conn:
        pairs = len(conn.execute(select(t.link)).all())
        postings = len(conn.execute(select(m.posting.c.id)).all())

    card = _card(engine, owner, "reopen_statement", {"account": "1120", "statement": "jan.csv"})
    assert _rows(card, "Opens") == ["jan.csv, closed to 31 Jan 2026, closing balance 1,400.00",
                                    "feb.csv, closed to 28 Feb 2026, closing balance 1,200.00"]
    assert _rows(card, "The pairs")[0].startswith("The pairs stay.")
    posted = _approve(engine, owner, card)
    assert posted["data"]["opened"] == ["jan.csv", "feb.csv"], posted
    assert _status(engine) == {"jan.csv": "draft", "feb.csv": "draft"}
    with engine.connect() as conn:
        assert conn.execute(select(t.run)).all() == []
        assert len(conn.execute(select(t.link)).all()) == pairs   # nothing was posted and no pair changed
        assert len(conn.execute(select(m.posting.c.id)).all()) == postings

    _done(engine, owner, "reconcile_account", _reconcile("jan.csv", "2026-01-31", "1400.00"))
    _done(engine, owner, "reconcile_account", _reconcile("feb.csv", "2026-02-28", "1200.00"))
    assert _status(engine) == {"jan.csv": "reconciled", "feb.csv": "reconciled"}
    refused = door.act(engine, "reopen_statement", {"account": "1120", "statement": "mar.csv"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unknown"), refused


def test_two_opposite_lines_are_set_against_each_other_and_the_link_is_taken_back(books):
    engine, owner = books
    _money(engine, owner, "200.00", "2026-01-05")
    _money(engine, owner, "-200.00", "2026-01-20")
    deposit, payment = _refs(engine)
    card = _card(engine, owner, "clear_bank_item", {"account": "1120", "item": deposit, "against": payment})
    assert _rows(card, "Item") == [f"TR-2026-00001 ({deposit}) +200.00 of 5 Jan"]
    assert _rows(card, "Against") == [f"TR-2026-00002 ({payment}) -200.00 of 20 Jan"]
    assert _rows(card, "Leave the list") == [
        "Both leave the list from 20 Jan 2026. Together they come to nothing, so no closing changes"]
    _approve(engine, owner, card)
    assert _links(engine) == 1
    again = door.act(engine, "clear_bank_item", {"account": "1120", "item": deposit, "against": payment}, owner)
    assert (again["kind"], again["code"]) == ("refusal", "already_set"), again
    _done(engine, owner, "clear_bank_item", {"account": "1120", "item": payment, "take_back": True})
    assert _links(engine) == 0
    nothing = door.act(engine, "clear_bank_item", {"account": "1120", "item": payment, "take_back": True}, owner)
    assert (nothing["kind"], nothing["code"]) == ("refusal", "not_set_against"), nothing
    same = door.act(engine, "clear_bank_item", {"account": "1120", "item": deposit, "against": deposit}, owner)
    assert same["kind"] == "refusal", same


def test_the_account_of_suppliers_is_refused_for_the_entry_of_an_old_check(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    refused = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1", "to_account": "2100",
                                                    "date": "2026-02-10"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "payable_needs_party"), refused
    assert _links(engine) == 0


def test_the_first_answer_names_the_debt_accounts_and_always_offers_to_add_one(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    asked = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1"}, owner)
    assert asked["code"] == "account_needed", asked
    assert "2310 Asset Received Not Billed" in asked["text"], asked      # a first chart holds this one account
    assert "add one with add_account" in asked["text"].replace("Or add one", "add one"), asked
    debt = _debt_account(engine, owner)
    asked = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1"}, owner)
    assert f"{debt} Unclaimed Checks" in asked["text"] and "add_account" in asked["text"], asked


def _income_leaf(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.number).where(
            m.account.c.root_type == "income", m.account.c.is_group.is_(False)).order_by(
            m.account.c.number).limit(1)).scalar_one()


def test_an_income_account_is_not_offered_and_a_named_one_gets_a_warning(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    income = _income_leaf(engine)
    asked = door.act(engine, "clear_bank_item", {"account": "1120", "item": "old.1"}, owner)
    assert not any(c["label"].startswith(income) for c in asked["choices"]), asked
    card = _card(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "to_account": income,
                                                    "date": "2026-02-10"})
    assert any("is income" in w and "debt account for unclaimed checks" in w for w in
               [w if isinstance(w, str) else json.dumps(w) for w in card.get("warnings", [])]), card


def test_the_take_off_follows_the_posting_limit_of_a_journal_entry(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    debt = _debt_account(engine, owner)
    fields = {"account": "1120", "item": "old.1", "to_account": debt, "date": "2026-02-10"}
    card = _card(engine, owner, "set_policy_limit", {"amount": "300.00"})
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert door.act(engine, "clear_bank_item", fields, owner)["kind"] == "card"   # 400.00 is above 300.00
    assert _links(engine) == 0
    card = _card(engine, owner, "set_policy_limit", {"amount": "500.00"})
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    posted = door.act(engine, "clear_bank_item", fields, owner)                   # 400.00 is within 500.00
    assert posted["kind"] == "posted", posted
    assert _links(engine) == 1


def test_the_link_of_an_old_check_is_taken_back_and_the_check_is_taken_off_again(books):
    engine, owner = books
    _january_with_an_old_check(engine, owner)
    debt = _debt_account(engine, owner)
    _take_off(engine, owner, "2026-02-10", debt)
    assert _links(engine) == 1
    _done(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "take_back": True})
    assert _links(engine) == 0
    assert _listed(engine, owner, "2026-02-28") != []                            # the check is on the list again
    entry = _refs(engine)[-1]
    _done(engine, owner, "clear_bank_item", {"account": "1120", "item": "old.1", "against": entry})
    assert _links(engine) == 1


def test_the_refusals_name_the_closing_of_the_file_that_counts_the_line(books):
    engine, owner = books
    _money(engine, owner, "100.00", "2026-11-01")
    _money(engine, owner, "-5.00", "2026-11-10")
    _money(engine, owner, "-3.00", "2026-12-05")
    _file(engine, owner, "nov.csv", [("2026-11-01", "100.00", "DEPOSIT"), ("2026-11-10", "-5.00", "FEE")])
    _file(engine, owner, "dec.csv", [("2026-12-05", "-3.00", "FEE")])
    _done(engine, owner, "reconcile_account", _reconcile("dec.csv", "2026-12-15", "92.00"))
    assert _status(engine) == {"nov.csv": "draft", "dec.csv": "reconciled"}
    refused = door.act(engine, "post_line_entry", {"account": "1120", "statement": "nov.csv", "line_no": 2,
                                                   "entry_kind": "expense", "to_account": "6300"}, owner)
    assert refused["code"] == "line_counted", refused
    assert refused["text"] == ("The closing of dec.csv on 15 Dec 2026 counts line 2 of nov.csv. Open dec.csv "
                               "again first with reopen_statement, then make the entry."), refused
    asked = door.act(engine, "reopen_statement", {"account": "1120", "statement": "nov.csv"}, owner)
    assert asked["code"] == "not_closed" and "open dec.csv again" in asked["text"], asked
