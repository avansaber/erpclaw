"""A part of a bank line that a person named, and the rest of that line.

The engine pairs only whole equal amounts; a person names a part. On a draft
statement the part stays from card to card, and the line asks only for its
rest: the engine pairs the rest, a person can add the books line of the rest,
or name the whole line again, which takes the place of the part. A bank line
never carries pairs for more than its amount. Fresh made-up books, through the
door.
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
    """The person names the -40.00 books line as a part of the -60.00 fee; -20.00 of the fee stays open."""
    _setup(engine, owner)
    ref_40 = _ref(engine, "-40.00")
    card = door.act(engine, "reconcile_account", dict(RECONCILE, matches=[{"line_no": 1, "books_ref": ref_40}]),
                    owner)
    assert [row["value"] for row in _by_label(card, "Pair")] == [
        f"Line 1 -60.00 with SPAY-2026-00001 ({ref_40}), -40.00 of it"]
    assert [row["value"] for row in _by_label(card, "Open line")] == [
        "Line 1 -20.00: nothing in the books has this amount. Make the entry from this line"]
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-40.00")]
    assert [link["pair_kind"] for link in _links(engine)] == ["part"]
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


def test_a_named_part_stays_and_the_line_asks_for_its_rest(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    ref_60 = _ref(engine, "-60.00")
    card = door.act(engine, "reconcile_account", dict(RECONCILE), owner)
    assert card["kind"] == "card", card
    assert _by_label(card, "Pair") == []
    assert [row["value"] for row in _by_label(card, "Open line")] == [
        "Line 1 -20.00: nothing in the books has this amount. Make the entry from this line. "
        "If it is one part of a larger payment, pair it as a part"]
    assert [row["value"] for row in _by_label(card, "Difference")] == ["-20.00"]
    posted = _approve(engine, owner, card)
    assert posted["text"] == "1120 Savings ··4421 stays open: difference -20.00, 1 bank line without a pair"
    assert _line_links(engine) == [Decimal("-40.00")]
    assert _line(engine)["status"] == "unmatched"


def test_a_named_line_takes_the_place_of_the_part_it_had(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    ref_40, ref_60 = _ref(engine, "-40.00"), _ref(engine, "-60.00")
    card = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_60}]), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Pair")] == [f"Line 1 -60.00 with SPAY-2026-00002 ({ref_60})"]
    [listed] = [row["value"] for row in _by_label(card, "Not at the bank yet")]
    assert listed == "30 Jan SPAY-2026-00001 -40.00, 1 day"
    assert _by_label(card, "Open line") == []
    _approve(engine, owner, card)
    posting_id, line_no = _books_line(engine, "-60.00")
    assert [(x["posting_id"], x["books_line_no"], x["allocated_amount"], x["pair_kind"], x["clearance_date"])
            for x in _links(engine)] == [(posting_id, line_no, Decimal("-60.00"), "named", date(2026, 1, 31))]
    assert _line(engine)["status"] == "matched"
    assert _statement(engine)["status"] == "reconciled"
    assert ref_40 not in {f"{x['posting_id']}" for x in _links(engine)}


def test_a_named_pair_on_a_partly_paired_line_must_fit_the_rest(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "70.00", "2026-01-31")
    ref_40, ref_70 = _ref(engine, "-40.00"), _ref(engine, "-70.00")
    refused = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_40}, {"line_no": 1, "books_ref": ref_70},
                            {"line_no": 1, "books_ref": "999.9"}]), owner)
    assert (refused["kind"], refused.get("code")) == ("refusal", "match_unknown"), refused
    assert refused["field"] == "matches.2"
    assert refused["text"] == "Line 1 cannot be matched to books line 999.9."
    assert _line_links(engine) == [Decimal("-40.00")]
    assert _line(engine)["status"] == "unmatched"


def test_the_books_line_of_the_rest_closes_the_statement(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "20.00", "2026-01-31")
    ref_40, ref_20 = _ref(engine, "-40.00"), _ref(engine, "-20.00")
    card = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_40}, {"line_no": 1, "books_ref": ref_20}]), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Pair")] == [
        f"Line 1 -60.00 with SPAY-2026-00002 ({ref_20}), -20.00 of it"]
    assert _by_label(card, "Open line") == []
    _approve(engine, owner, card)
    assert _line_links(engine) == [Decimal("-40.00"), Decimal("-20.00")]
    assert {link["clearance_date"] for link in _links(engine)} == {date(2026, 1, 31)}
    assert _line(engine)["status"] == "matched"
    assert _statement(engine)["status"] == "reconciled"


def test_explain_difference_sees_the_rest_of_a_partly_paired_line(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "60.00", "2026-01-31")
    answered = door.act(engine, "explain_difference", {
        "account": "1120", "statement": "january.csv", "closing_balance": "4940.00"}, owner)
    assert answered["kind"] == "read", answered
    assert answered["data"]["unmatched"] == [{"line_no": 1, "statement": "january.csv", "date": "2026-01-31",
                                              "amount": "-20.00", "description": "Power bill"}]
    assert "Open line: Line 1 -20.00: nothing in the books has this amount. Make the entry from this line. " \
           "If it is one part of a larger payment, pair it as a part" in answered["text"]


def test_the_engine_pairs_the_rest_and_a_named_part_stays_one_link(fresh):
    engine, owner = fresh
    _partly_kept(engine, owner)
    _pay(engine, owner, "20.00", "2026-01-31")
    ref_40, ref_20 = _ref(engine, "-40.00"), _ref(engine, "-20.00")
    card = door.act(engine, "reconcile_account", dict(
        RECONCILE, matches=[{"line_no": 1, "books_ref": ref_40}]), owner)
    assert card["kind"] == "card", card
    assert [row["value"] for row in _by_label(card, "Pair")] == [
        f"Line 1 -60.00 with SPAY-2026-00002 ({ref_20}), -20.00 of it"]
    _approve(engine, owner, card)
    assert sorted((x["allocated_amount"], x["pair_kind"]) for x in _links(engine)) == [
        (Decimal("-40.00"), "part"), (Decimal("-20.00"), "equal")]
    assert _line(engine)["status"] == "matched"
    assert _statement(engine)["status"] == "reconciled"
