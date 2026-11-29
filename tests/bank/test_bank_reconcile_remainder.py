"""A second reconcile run matches against what is left of a line.

On a still-draft statement a line can carry kept links from an earlier run that cover
only part of it. The matcher and the explicit-pair check must see that line at its
amount minus the links it already keeps, never at its full amount again; a line whose
kept links already cover it is matched; a statement line never carries links for more
than its amount. Fresh made-up books, through the door.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import new_id

CSV = "date,amount,description,reference\n2026-01-31,-60.00,Power bill,PWR-JAN\n"
RECONCILE = {"account": "1120", "statement": "january.csv",
             "statement_date": "2026-01-31", "closing_balance": "4940.00"}


@pytest.fixture
def fresh():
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


def _pay(engine, owner, amount: str, day: str) -> None:
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": amount, "date": day, "pay_from": "1120"}, owner))


def _setup(engine, owner) -> None:
    _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    _approve(engine, owner, door.act(
        engine, "add_bank_account",
        {"name": "Savings ··4421", "account_no": "··4421"}, owner))
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1120", "amount": "5000.00"}],
        "supplier_lines": [{"supplier": "City Power", "amount": "500.00"}]}, owner))
    _pay(engine, owner, "40.00", "2026-01-30")
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": CSV}, owner))


def _partly_kept(engine, owner) -> None:
    """Run 1 links the -40.00 books line to the -60.00 fee; -20.00 of the fee stays open."""
    _setup(engine, owner)
    card = door.act(engine, "reconcile_account", dict(RECONCILE), owner)
    matches = _by_label(card, "Match")
    assert [row["value"] for row in matches] == [
        f"Line 1 -60.00 with books line {_ref(engine, '-40.00')}, allocate -40.00"]
    assert len(_by_label(card, "Unmatched")) == 1
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-40.00")]
    assert _line(engine)["status"] == "unmatched"
    assert _statement(engine)["status"] == "draft"


def _by_label(card, label):
    return [row for row in card["rows"] if row["label"] == label]


def _ref(engine, signed: str) -> str:
    with engine.connect() as conn:
        rows = list(conn.execute(select(
            m.posting.c.seq, m.ledger_entry.c.line_no,
            m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "1120").order_by(m.posting.c.seq)).all())
    found = [f"{r.seq}.{r.line_no}" for r in rows
             if r.functional_debit - r.functional_credit == Decimal(signed)]
    assert len(found) == 1, (signed, found)
    return found[0]


def _books_line(engine, signed: str) -> tuple[str, int]:
    seq, line_no = _ref(engine, signed).split(".")
    with engine.connect() as conn:
        posting_id = conn.execute(select(m.posting.c.id).where(
            m.posting.c.seq == int(seq))).scalar_one()
    return posting_id, int(line_no)


def _statement(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement)).mappings().one())


def _line(engine) -> dict:
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement_line)).mappings().one())


def _links(engine) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link)).mappings()]


def _line_links(engine) -> list[Decimal]:
    return sorted(link["allocated_amount"] for link in _links(engine))


def test_second_run_allocates_only_the_rest_of_a_partly_kept_line(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    ref_60 = _ref(engine, "-60.00")
    card = door.act(engine, "reconcile_account", dict(RECONCILE), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Kept")] == [
        f"Line 1 -60.00 with books line {_ref(engine, '-40.00')}, allocate -40.00"]
    assert [row["value"] for row in _by_label(card, "Match")] == [
        f"Line 1 -60.00 with books line {ref_60}, allocate -20.00"]
    assert _by_label(card, "Unmatched") == []
    posted = _approve(engine, owner, card)
    assert posted["text"] == (
        "1120 Savings ··4421 reconciled to 2026-01-31. "
        "Closing 4940.00, difference 40.00.")
    assert _line_links(engine) == [Decimal("-40.00"), Decimal("-20.00")]
    assert sum(_line_links(engine)) == _line(engine)["amount"]
    posting_id, line_no = _books_line(engine, "-60.00")
    new = [link for link in _links(engine)
           if (link["posting_id"], link["books_line_no"]) == (posting_id, line_no)]
    assert len(new) == 1
    assert new[0]["allocated_amount"] == Decimal("-20.00")
    assert new[0]["clearance_date"] is None
    assert _line(engine)["status"] == "matched"
    assert _statement(engine)["status"] == "draft"


def test_explicit_pair_on_a_partly_kept_line_checks_the_rest(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    ref_60 = _ref(engine, "-60.00")
    refused = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_60}]), owner)
    assert (refused["kind"], refused.get("code")) == ("refusal", "match_unknown"), refused
    assert refused["field"] == "matches.0"
    assert refused["text"] == f"Line 1 cannot be matched to books line {ref_60}."
    assert _line_links(engine) == [Decimal("-40.00")]
    assert _line(engine)["status"] == "unmatched"


def test_explicit_pair_with_the_rest_of_a_partly_kept_line_matches(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "20.00", "2026-01-31")
    ref_20 = _ref(engine, "-20.00")
    card = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_20}]), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Match")] == [
        f"Line 1 -60.00 with books line {ref_20}, allocate -20.00"]
    assert _by_label(card, "Unmatched") == []
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-40.00"), Decimal("-20.00")]
    assert {link["clearance_date"] for link in _links(engine)} == {date(2026, 1, 31)}
    assert _line(engine)["status"] == "matched"
    assert _statement(engine)["status"] == "reconciled"


def test_explain_difference_sees_the_rest_of_a_partly_kept_line(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    answered = door.act(engine, "explain_difference", {
        "account": "1120", "statement": "january.csv", "closing_balance": "4940.00"}, owner)
    assert answered["kind"] == "read", answered
    assert answered["data"]["unmatched"] == []
    assert "Unmatched" not in answered["text"]


def test_line_its_links_already_cover_is_matched_and_gets_no_new_link(fresh):
    """Links left by the fault (-40.00 and -60.00 on a -60.00 line, line still unmatched)."""
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    posting_id, line_no = _books_line(engine, "-60.00")
    stmt_line = _line(engine)
    with engine.begin() as conn:
        conn.execute(t.link.insert().values(
            id=new_id(), company_id=stmt_line["company_id"],
            statement_line_id=stmt_line["id"], currency="USD", posting_id=posting_id,
            books_line_no=line_no, allocated_amount=Decimal("-60.00"),
            clearance_date=date(2026, 1, 31)))
    _pay(engine, owner, "60.00", "2026-02-01")
    card = door.act(engine, "reconcile_account", dict(RECONCILE), owner)
    assert card["kind"] == "card", card
    assert _by_label(card, "Match") == []
    assert len(_by_label(card, "Kept")) == 2
    assert _by_label(card, "Unmatched") == []
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-60.00"), Decimal("-40.00")]
    assert _line(engine)["status"] == "matched"


def test_pair_that_repeats_a_kept_link_is_ignored(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "20.00", "2026-01-31")
    ref_40 = _ref(engine, "-40.00")
    ref_20 = _ref(engine, "-20.00")
    card = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_40}]), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Kept")] == [
        f"Line 1 -60.00 with books line {ref_40}, allocate -40.00"]
    assert [row["value"] for row in _by_label(card, "Match")] == [
        f"Line 1 -60.00 with books line {ref_20}, allocate -20.00"]
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-40.00"), Decimal("-20.00")]
    assert _line(engine)["status"] == "matched"
