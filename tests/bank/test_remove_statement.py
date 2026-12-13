"""Removing a draft statement imported wrongly, so the same file can be imported again.

The removal deletes the statement's links, its lines and the statement, each
row kept in audit_log first; a posting a line was linked to stays as it was.
A reconciled statement, a statement holding a fed line, and a name that is no
draft statement of the account are refused; two drafts of one name ask which.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import approvals, db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY

from tests.bank_feeds_import import feeds_import_support as feed_helper


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Fresh Co")
        db.mark_demo(eng)
        yield eng, door.person(eng)
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _base(engine, owner):
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(engine, "add_bank_account",
                                     {"name": "Savings ··4421",
                                      "account_no": "··4421"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1120", "amount": "5000.00"}]}, owner))


def _import(engine, owner, name, content, **extra):
    return _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": name, "content": content, **extra}, owner))


def _statements(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement).order_by(t.statement.c.created_at)).mappings()]


def _lines(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).order_by(
            t.statement_line.c.line_no)).mappings()]


def _links(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link)).mappings()]


def _audits(engine, document_type):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "remove_statement",
            m.audit_log.c.document_type == document_type)).mappings()]


def _remove_card(engine, owner, **fields):
    return door.act(engine, "remove_statement", {"account": "1120", **fields}, owner)


DAY_FIRST = "date,amount,description\n03/04/2026,300.00,Client deposit\n05/04/2026,-80.00,Office rent\n"


def test_remove_then_import_again_with_the_right_dates(fresh):
    engine, owner = fresh
    _base(engine, owner)
    _import(engine, owner, "april.csv", DAY_FIRST, date_format="%m/%d/%Y")
    assert [(line["line_date"].isoformat(), f"{line['amount']:f}") for line in _lines(engine)] == [
        ("2026-03-04", "300.00"), ("2026-05-04", "-80.00")]
    again = door.act(engine, "import_statement", {
        "account": "1120", "file_name": "april.csv", "content": DAY_FIRST, "date_format": "%d/%m/%Y"}, owner)
    assert again["kind"] == "refusal" and again["code"] == "statement_already_imported", again
    assert again["choices"] == [] and again["next_action"] == "remove_statement"
    card = _remove_card(engine, owner, statement="april.csv")
    assert card["kind"] == "card", card
    assert "Nothing in the books changes." in json.dumps(card)
    posted = _approve(engine, owner, card)
    assert posted["data"] == {"name": "april.csv", "lines": 2, "total": "220.00", "unlinked": []}
    assert _statements(engine) == [] and _lines(engine) == []
    listed = door.act(engine, "list_statements", {"account": "1120"}, owner)
    assert listed["data"]["statements"] == []
    _import(engine, owner, "april.csv", DAY_FIRST, date_format="%d/%m/%Y")
    [statement] = _statements(engine)
    assert f"{statement['total_amount']:f}" == "220.00" and statement["line_count"] == 2
    assert [(line["line_date"].isoformat(), f"{line['amount']:f}") for line in _lines(engine)] == [
        ("2026-04-03", "300.00"), ("2026-04-05", "-80.00")]


def _books_ref(engine, number):
    """The books line of a payment on the bank account, as the reconcile card names it."""
    with engine.connect() as conn:
        account_id = conn.execute(select(m.account.c.id).where(m.account.c.number == "1120")).scalar_one()
        row = conn.execute(select(m.posting.c.seq, m.ledger_entry.c.line_no).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).where(
            m.ledger_entry.c.account_id == account_id,
            m.posting.c.voucher_type != "opening").order_by(m.posting.c.seq.desc())).first()
    return f"{row.seq}.{row.line_no}"


def _posting_rows(engine, posting_id):
    with engine.connect() as conn:
        posting = dict(conn.execute(select(m.posting).where(m.posting.c.id == posting_id)).mappings().one())
        entries = [dict(r) for r in conn.execute(select(m.ledger_entry).where(
            m.ledger_entry.c.posting_id == posting_id).order_by(m.ledger_entry.c.line_no)).mappings()]
    return posting, entries


def test_matched_line_unlinks_and_its_posting_stays(fresh):
    engine, owner = fresh
    _base(engine, owner)
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00", "date": "2026-01-05", "account": "1120"}, owner))
    _import(engine, owner, "january.csv",
            "date,amount,description,reference\n2026-01-05,270.00,Bright Dental payment,PAY-7\n"
            "2026-01-09,-15.00,Bank fee,FEE-1\n")
    ref = _books_ref(engine, "1120")
    # A closing balance that leaves a difference stores the hand match and no reconcile run.
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv", "statement_date": "2026-01-31",
        "closing_balance": "5000.00", "matches": [{"line_no": 1, "books_ref": ref}]}, owner))
    [link] = _links(engine)
    with engine.connect() as conn:
        assert conn.execute(select(t.run)).first() is None
    posting_before = _posting_rows(engine, link["posting_id"])
    card = _remove_card(engine, owner, statement="january.csv")
    assert card["kind"] == "card", card
    shown = json.dumps(card)
    assert f"books line {ref}" in shown and "Nothing in the books changes." in shown
    posted = _approve(engine, owner, card)
    assert posted["data"]["unlinked"] == [ref]
    assert _links(engine) == [] and _lines(engine) == [] and _statements(engine) == []
    assert _posting_rows(engine, link["posting_id"]) == posting_before
    [kept] = _audits(engine, "bank_line_link")
    assert kept["document_id"] == link["id"]
    detail = json.loads(kept["detail"])
    assert (detail["posting_id"], detail["statement_line_id"]) == (link["posting_id"], link["statement_line_id"])
    assert len(_audits(engine, "bank_statement_line")) == 2
    assert len(_audits(engine, "bank_statement")) == 1


def test_reconciled_statement_is_refused(fresh):
    engine, owner = fresh
    _base(engine, owner)
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00", "date": "2026-01-05", "account": "1120"}, owner))
    _import(engine, owner, "january.csv",
            "date,amount,description,reference\n2026-01-05,270.00,Bright Dental payment,PAY-7\n")
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv", "statement_date": "2026-01-31",
        "closing_balance": "5270.00"}, owner))
    before = (_statements(engine), _lines(engine), _links(engine))
    refused = _remove_card(engine, owner, statement="january.csv")
    assert refused["kind"] == "refusal" and refused["code"] == "statement_reconciled", refused
    assert refused["text"] == ("january.csv is reconciled (reconcile run dated 2026-01-31), "
                               "so it cannot be removed.")
    assert (_statements(engine), _lines(engine), _links(engine)) == before


@pytest.fixture
def feed_books(monkeypatch, tmp_path):
    yield from feed_helper.open_books(monkeypatch, tmp_path)


def test_statement_with_fed_lines_is_refused(feed_books):
    """The refusal says what is true (the feed keeps its lines as imported, so they would not come
    back) and names a way that works: the statement reconciles as it is."""
    books = feed_books
    owner = door.person(books)
    feed_helper.approve(books, feed_helper.propose(books, "import_statement", {
        "account": "1100", "file_name": "november.csv",
        "content": "date,amount,description,reference\n2026-11-05,270.00,Bright Dental payment,PAY-7\n"}))
    feed_helper.fetch(books, [feed_helper.account("sf1", "Checking", [
        feed_helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee")])], n=1)
    feed_helper.bind(books, "Checking")
    feed_helper.approve(books, feed_helper.propose(books, "import_feed_lines", {"bank_account": "1100"}))
    refused = door.act(books, "remove_statement", {"account": "1100", "statement": "november.csv"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "statement_has_fed_lines", refused
    assert refused["text"] == (
        "november.csv holds 1 line from your bank feed, so it cannot be removed: the feed keeps that "
        "line as imported and would not bring it back. Reconcile november.csv as it is instead.")
    assert set(feed_helper.statements(books)) == {"november.csv"}
    staged = feed_helper.staged_rows(books)
    assert (staged[("sf1", "TXN-2")]["state"], staged[("sf1", "TXN-2")]["statement_name"]) == (
        "imported", "november.csv")
    feed_helper.fetch(books, [feed_helper.account("sf1", "Checking", [
        feed_helper.line("TXN-2", "2026-11-06", "-12.00", "Monthly fee"),
        feed_helper.line("TXN-3", "2026-11-07", "-4.00", "Card fee")])], n=2)
    feed_helper.approve(books, feed_helper.propose(books, "import_feed_lines", {"bank_account": "1100"}))
    refused = door.act(books, "remove_statement", {"account": "1100", "statement": "november.csv"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "statement_has_fed_lines", refused
    assert refused["text"] == (
        "november.csv holds 2 lines from your bank feed, so it cannot be removed: the feed keeps those "
        "lines as imported and would not bring them back. Reconcile november.csv as it is instead.")
    card = door.act(books, "reconcile_account", {
        "account": "1100", "statement": "november.csv", "statement_date": "2026-11-15",
        "closing_balance": "5000.00"}, owner)
    assert card["kind"] == "card", card
    assert set(feed_helper.statements(books)) == {"november.csv"}


@pytest.fixture
def rt(engine, runtime_login):
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def test_runtime_role_may_delete_statement_rows(rt):
    def approve(contract, **args):
        card = approvals.propose(rt, REGISTRY.contracts[contract], args)
        assert card.status == "card", (card.status, card.text)
        out = approvals.approve(rt, card.approval_id, card.digest)
        assert out.status == "committed", out.text
        return out

    approve("import_statement", account="1100", file_name="runtime.csv",
            content="date,amount,description\n2026-01-05,10.00,Deposit\n")
    approve("remove_statement", account="1100", statement="runtime.csv")
    with rt.connect() as conn:
        assert conn.execute(select(t.statement).where(t.statement.c.name == "runtime.csv")).first() is None
    approve("import_statement", account="1100", file_name="runtime.csv",
            content="date,amount,description\n2026-01-05,10.00,Deposit\n")


def test_an_unknown_statement_name_is_refused_with_the_drafts_as_choices(fresh):
    engine, owner = fresh
    _base(engine, owner)
    _import(engine, owner, "january.csv", "date,amount,description\n2026-01-05,10.00,Deposit\n")
    _import(engine, owner, "february.csv", "date,amount,description\n2026-02-05,20.00,Deposit\n")
    refused = _remove_card(engine, owner, statement="march.csv")
    assert refused["kind"] == "refusal" and refused["code"] == "statement_unknown", refused
    assert refused["text"] == "I can't find a draft statement named march.csv for 1120 Savings ··4421."
    assert sorted(c["label"] for c in refused["choices"]) == ["february.csv", "january.csv"]
    assert {c["label"]: c["fields"] for c in refused["choices"]}["january.csv"] == {"statement": "january.csv"}
    assert len(_statements(engine)) == 2


def _repeat_rows(card):
    assert card["kind"] == "card", card
    return [row["value"] for row in card["rows"] if row["label"] == "Possible repeat"]


def test_two_statements_with_one_name_are_refused_with_a_choice_each(fresh):
    """Also: the same-bank-line rule reads stored lines only, so a removed line flags nothing."""
    engine, owner = fresh
    _base(engine, owner)
    _import(engine, owner, "bank.csv", "date,amount,description,reference\n2026-01-05,10.00,Deposit,A-1\n")
    _import(engine, owner, "bank.csv",
            "date,amount,description,reference\n2026-02-07,20.00,Deposit,B-1\n2026-02-08,5.00,Deposit,B-2\n")
    fixed = {"account": "1120", "file_name": "fixed.csv",
             "content": "date,amount,description,reference\n2026-02-07,20.00,Deposit,C-1\n"}
    [flagged] = _repeat_rows(door.act(engine, "import_statement", fixed, owner))
    assert "may repeat bank.csv line 1" in flagged
    refused = _remove_card(engine, owner, statement="bank.csv")
    assert refused["kind"] == "refusal" and refused["code"] == "statement_ambiguous", refused
    assert len(refused["choices"]) == 2
    imported = _statements(engine)[0]["created_at"].date().isoformat()
    by_date = {c["fields"]["first_line_date"]: c for c in refused["choices"]}
    assert set(by_date) == {"2026-01-05", "2026-02-07"}
    for first, lines in (("2026-01-05", "1 line"), ("2026-02-07", "2 lines")):
        label = by_date[first]["label"]
        assert "bank.csv" in label and imported in label and lines in label
        assert by_date[first]["fields"]["statement"] == "bank.csv"
    card = _remove_card(engine, owner, **by_date["2026-02-07"]["fields"])
    _approve(engine, owner, card)
    [left] = _statements(engine)
    assert left["line_count"] == 1
    assert [line["reference"] for line in _lines(engine)] == ["A-1"]
    card = door.act(engine, "import_statement", fixed, owner)
    assert _repeat_rows(card) == [] and card["warnings"] == []
    _approve(engine, owner, card)
    assert sorted(line["reference"] for line in _lines(engine)) == ["A-1", "C-1"]
