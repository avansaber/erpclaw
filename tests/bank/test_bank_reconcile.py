"""Reconcile an account for a month, on fresh made-up books through the door."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books

from erpclaw_bank import tables as t
from erpclaw_core import db, door
from erpclaw_core import models as m
from erpclaw_core import setup

FIXTURES = Path(__file__).parent / "fixtures"
CSV = (FIXTURES / "sample.csv").read_text()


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


def _setup(engine, owner):
    posted = _approve(engine, owner, door.act(engine, "add_cash_account", {}, owner))
    assert posted["text"] == "Added 1110 Cash on Hand."
    posted = _approve(engine, owner, door.act(
        engine, "add_bank_account",
        {"name": "Savings \u00b7\u00b74421", "account_no": "\u00b7\u00b74421"}, owner))
    assert posted["text"] == "Added 1120 Savings \u00b7\u00b74421."
    _approve(engine, owner, door.act(engine, "add_supplier", {"name": "City Power"}, owner))
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Bright Dental"}, owner))
    _approve(engine, owner, door.act(engine, "record_opening_position", {
        "bank_lines": [{"account": "1120", "amount": "5000.00"}],
        "supplier_lines": [{"supplier": "City Power", "amount": "262.00"}]}, owner))
    _approve(engine, owner, door.act(engine, "record_payment", {
        "customer": "Bright Dental", "amount": "270.00",
        "date": "2026-01-05", "account": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "250.00",
        "date": "2026-01-12", "pay_from": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "import_statement", {
        "account": "1120", "file_name": "january.csv", "content": CSV}, owner))


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _by_label(card, label):
    return [row for row in card["rows"] if row["label"] == label]


def _statement(engine):
    with engine.connect() as conn:
        return dict(conn.execute(select(t.statement)).mappings().one())


def _lines(engine, statement_id):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.statement_line).where(
            t.statement_line.c.statement_id == statement_id).order_by(
            t.statement_line.c.line_no)).mappings()]


def _links(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.link)).mappings()]


def _runs(engine):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(t.run)).mappings()]


def _posting_count(engine):
    with engine.connect() as conn:
        return len(conn.execute(select(m.posting.c.id)).all())


def test_first_run_card_approve_links_and_no_posting(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    before = _posting_count(engine)
    assert before == 3
    card = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Reconcile 1120 Savings \u00b7\u00b74421"
    rows = _rows(card)
    assert rows["Statement"]["value"] == "january.csv"
    assert rows["Period"]["value"] == "Jan 2026"
    assert rows["Start"]["value"] == "5,000.00"
    assert rows["Start"]["amounts"] == ["5000.00"]
    assert rows["Books total"]["value"] == "+20.00, 2 lines"
    assert rows["Books total"]["amounts"] == ["20.00"]
    assert rows["Statement total"]["value"] == "+8.00, 3 lines"
    assert rows["Statement total"]["amounts"] == ["8.00"]
    assert rows["Closing"]["value"] == "5,008.00"
    assert rows["Closing"]["amounts"] == ["5008.00"]
    assert rows["Difference"]["value"] == "-12.00"
    assert rows["Difference"]["amounts"] == ["-12.00"]
    matches = _by_label(card, "Match")
    assert len(matches) == 2
    assert "Line 1 +270.00" in matches[0]["value"]
    assert "allocate 270.00" in matches[0]["value"]
    assert matches[0]["amounts"] == ["270.00", "270.00"]
    assert "Line 2 -250.00" in matches[1]["value"]
    assert "allocate -250.00" in matches[1]["value"]
    assert matches[1]["amounts"] == ["-250.00", "-250.00"]
    assert _by_label(card, "Kept") == []
    unmatched = _by_label(card, "Unmatched")
    assert len(unmatched) == 1
    assert unmatched[0]["value"] == (
        "Line 3 -12.00 Monthly fee: no match \u2014 categorise under transactions")
    assert unmatched[0]["amounts"] == ["-12.00"]
    assert card["books"] == [{
        "text": "No ledger lines post; matching only links lines and stores the checkpoint.",
        "amount": None}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        "1120 Savings \u00b7\u00b74421 reconciled to 2026-01-31. "
        "Closing 5008.00, difference -12.00. 1 line still unmatched.")
    assert posted["text"].endswith("difference -12.00. 1 line still unmatched.")
    assert posted["ledger"] == []
    assert _posting_count(engine) == before
    links = _links(engine)
    assert len(links) == 2
    assert {link["clearance_date"] for link in links} == {date(2026, 1, 31)}
    assert sorted(format(link["allocated_amount"], "f") for link in links) == [
        "-250.00", "270.00"]
    lines = _lines(engine, _statement(engine)["id"])
    assert [line["status"] for line in lines] == ["matched", "matched", "unmatched"]
    assert _statement(engine)["status"] == "draft"
    assert _runs(engine) == []
    with engine.connect() as conn:
        audits = list(conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "reconcile_account")).mappings())
        assert len(audits) == 1


def test_second_run_keeps_and_checkpoints_at_zero(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    first = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    _approve(engine, owner, first)
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "12.00",
        "date": "2026-01-31", "pay_from": "1120"}, owner))
    card = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Difference"]["value"] == "0.00"
    assert rows["Difference"]["amounts"] == ["0.00"]
    kept = _by_label(card, "Kept")
    assert len(kept) == 2
    matches = _by_label(card, "Match")
    assert len(matches) == 1
    assert "Line 3 -12.00" in matches[0]["value"]
    assert "allocate -12.00" in matches[0]["value"]
    assert _by_label(card, "Unmatched") == []
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == (
        "1120 Savings \u00b7\u00b74421 reconciled to 2026-01-31. "
        "Closing 5008.00, difference 0.00.")
    assert len(_links(engine)) == 3
    runs = _runs(engine)
    assert len(runs) == 1
    run = runs[0]
    with engine.connect() as conn:
        acc = dict(conn.execute(select(m.account).where(
            m.account.c.id == run["account_id"])).mappings().one())
    assert acc["number"] == "1120"
    assert run["statement_date"] == date(2026, 1, 31)
    assert run["closing_balance"] == Decimal("5008.00")
    assert run["difference"] == Decimal("0.00")
    assert run["statement_id"] == _statement(engine)["id"]
    assert _statement(engine)["status"] == "reconciled"
    lines = _lines(engine, _statement(engine)["id"])
    assert [line["status"] for line in lines] == ["matched", "matched", "matched"]


def _reconciled(engine, owner):
    _setup(engine, owner)
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner))
    _approve(engine, owner, door.act(engine, "pay_supplier", {
        "supplier": "City Power", "amount": "12.00",
        "date": "2026-01-31", "pay_from": "1120"}, owner))
    _approve(engine, owner, door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner))
    assert _statement(engine)["status"] == "reconciled"


def test_third_run_refuses_already_reconciled(fresh):
    engine, owner = fresh
    _reconciled(engine, owner)
    refused = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_already_reconciled"), refused
    assert refused["text"] == "january.csv is already reconciled."


def test_unknown_statement_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    refused = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "missing.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unknown"), refused
    assert refused["text"] == (
        "I can't find statement missing.csv for 1120 Savings \u00b7\u00b74421. Import it first?")


def test_no_period_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    refused = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2020-01-31", "closing_balance": "5008.00"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_period"), refused


def test_bad_closing_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    refused = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "not an amount"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "bad_amount"), refused
    assert refused["text"] == "The closing balance is not a plain amount in USD."


def test_match_unknown_refuses(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    with engine.connect() as conn:
        rows = list(conn.execute(select(
            m.posting.c.seq, m.ledger_entry.c.line_no,
            m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit,
            m.account.c.number).join(
            m.ledger_entry, m.ledger_entry.c.posting_id == m.posting.c.id).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "1120").order_by(m.posting.c.seq)).all())
    ref_270 = next(f"{r.seq}.{r.line_no}" for r in rows
                   if r.functional_debit - r.functional_credit == Decimal("270.00"))
    refused = door.act(engine, "reconcile_account", {
        "account": "1120", "statement": "january.csv",
        "statement_date": "2026-01-31", "closing_balance": "5008.00",
        "matches": [{"line_no": 3, "books_ref": ref_270}]}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "match_unknown"), refused
    assert refused["field"] == "matches.0"
    assert refused["text"] == f"Line 3 cannot be matched to books line {ref_270}."


def test_explain_difference_names_figures_and_candidates(fresh):
    engine, owner = fresh
    _setup(engine, owner)
    answered = door.act(engine, "explain_difference", {
        "account": "1120", "statement": "january.csv",
        "closing_balance": "5008.00"}, owner)
    assert answered["kind"] == "read", answered
    assert [a["of"] for a in answered["amounts"]] == [
        "start", "books_total", "statement_total", "closing", "difference"]
    assert [a["what"] for a in answered["amounts"]] == ["value"] * 5
    assert [a["value"] for a in answered["amounts"]] == [
        "5000.00", "20.00", "8.00", "5008.00", "-12.00"]
    text = answered["text"]
    order = ["5,000.00", "20.00", "8.00", "5,008.00", "-12.00"]
    at = 0
    for figure in order:
        found = text.find(figure, at)
        assert found >= 0, (figure, text)
        at = found + len(figure)
    assert "line 3 -12.00 Monthly fee" in text
    data = answered["data"]
    assert (data["start"], data["books_total"], data["statement_total"],
            data["closing"], data["difference"]) == (
        "5000.00", "20.00", "8.00", "5008.00", "-12.00")
    assert data["unmatched"] == [{"line_no": 3, "date": "2026-01-31",
                                  "amount": "-12.00", "description": "Monthly fee"}]
    assert len(data["candidates"]) == 2
    for cand in data["candidates"]:
        assert "." in cand["ref"]
        seq, line_no = cand["ref"].split(".")
        assert seq.isdigit() and line_no.isdigit()
        assert cand["voucher"] in ("sales_payment", "supplier_payment")
    by_ref = {cand["ref"]: cand for cand in data["candidates"]}
    assert sorted(by_ref) == sorted(by_ref, key=lambda ref: (
        by_ref[ref]["date"], ref))
