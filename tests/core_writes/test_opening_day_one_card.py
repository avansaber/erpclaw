"""The day-one opening card fills in the bank, adds a new customer and posts on books start.

Fresh made-up books with the test mark, set up through the door with
``set_up_company`` (name, USD) so ``books_start`` is the test date, then driven
through the door (``door.act``, ``door.approve``).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, "tests")

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup


def _new_books():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {"name": "Loomline Tees", "currency": "USD"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return eng, owner


def _today() -> str:
    return os.environ["ERPCLAW_TODAY"]


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


def _ledger_lines(posted):
    return [line for posting in posted["ledger"] for line in posting["lines"]]


def _act_opening(eng, owner, fields):
    card = door.act(eng, "record_opening_position", dict(fields), owner)
    assert card["kind"] == "card", card
    return card


def test_day_one_card_fills_bank_adds_customer_and_posts_on_books_start():
    eng, owner = _new_books()
    try:
        card = _act_opening(eng, owner, {
            "bank_lines": [{"amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
        rows = _rows(card)
        assert rows["Bank"]["amounts"] == ["4200.00"]
        assert rows["Total starting value"]["amounts"] == ["4800.00"]
        assert rows["Opening balance (owner's equity)"]["amounts"] == ["4800.00"]
        assert sorted(e["amount"] for e in card["books"]) == ["4200.00", "4800.00", "600.00"]
        assert [(e["field"], e["value"]) for e in card["filled_in"]] == [
            ("bank_lines.0.account", "1100 Bank")]
        assert any("Acme Corporation" in w for w in card["warnings"]), card["warnings"]
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["data"]["number"] == "OP-2026-00001"
        assert posted["data"]["posting_date"] == _today()
        assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
            {"account": "1100", "name": "Bank", "side": "debit",
             "amount": "4200.00", "party": None},
            {"account": "1200", "name": "Accounts Receivable", "side": "debit",
             "amount": "600.00", "party": "Acme Corporation"},
            {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
             "amount": "4800.00", "party": None}]
        read = door.act(eng, "get_metric", {"metric": "receivables"}, owner)
        assert read["kind"] == "read", read
        assert read["data"]["value"] == "600.00"
        assert {"what": "row", "of": "Acme Corporation", "value": "600.00"} in [
            {k: a[k] for k in ("what", "of", "value")} for a in read["amounts"]]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_sent_account_lists_no_filled_in_and_posts_the_same():
    eng, owner = _new_books()
    try:
        card = _act_opening(eng, owner, {
            "bank_lines": [{"account": "1100 Bank", "amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
        assert card["filled_in"] == []
        assert any("Acme Corporation" in w for w in card["warnings"]), card["warnings"]
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["data"]["number"] == "OP-2026-00001"
        assert posted["data"]["posting_date"] == _today()
        assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
            {"account": "1100", "name": "Bank", "side": "debit",
             "amount": "4200.00", "party": None},
            {"account": "1200", "name": "Accounts Receivable", "side": "debit",
             "amount": "600.00", "party": "Acme Corporation"},
            {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
             "amount": "4800.00", "party": None}]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_two_bank_accounts_refuse_ambiguous_with_both_labels():
    eng, owner = _new_books()
    try:
        cash = door.act(eng, "add_cash_account", {}, owner)
        assert cash["kind"] == "card", cash
        assert door.approve(eng, cash["card_id"], cash["digest"], owner)["kind"] == "posted"
        before = snapshot(eng)
        refused = door.act(eng, "record_opening_position", {
            "bank_lines": [{"amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]}, owner)
        assert refused["kind"] == "refusal", refused
        assert refused["code"] == "account_ambiguous", refused
        assert [c["label"] for c in refused["choices"]] == ["1100 Bank", "1110 Cash on Hand"]
        assert changes(before, snapshot(eng)) == {}
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_known_customer_has_no_warning_and_same_posting_shape():
    eng, owner = _new_books()
    try:
        added = door.act(eng, "add_customer", {"name": "Acme Corporation"}, owner)
        assert added["kind"] == "card", added
        assert door.approve(eng, added["card_id"], added["digest"], owner)["kind"] == "posted"
        card = _act_opening(eng, owner, {
            "bank_lines": [{"amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
        assert [(e["field"], e["value"]) for e in card["filled_in"]] == [
            ("bank_lines.0.account", "1100 Bank")]
        assert not any("Acme Corporation" in w for w in card["warnings"]), card["warnings"]
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
            {"account": "1100", "name": "Bank", "side": "debit",
             "amount": "4200.00", "party": None},
            {"account": "1200", "name": "Accounts Receivable", "side": "debit",
             "amount": "600.00", "party": "Acme Corporation"},
            {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
             "amount": "4800.00", "party": None}]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_ambiguous_customer_still_refuses():
    eng, owner = _new_books()
    try:
        for name in ("Acme Corp", "Acme Labs"):
            added = door.act(eng, "add_customer", {"name": name}, owner)
            assert added["kind"] == "card", added
            assert door.approve(eng, added["card_id"], added["digest"], owner)["kind"] == "posted"
        before = snapshot(eng)
        refused = door.act(eng, "record_opening_position", {
            "bank_lines": [{"amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme", "amount": "600.00"}]}, owner)
        assert refused["kind"] == "refusal", refused
        assert refused["code"] == "customer_ambiguous", refused
        assert changes(before, snapshot(eng)) == {}
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_customer_added_before_approval_brings_a_fresh_card():
    eng, owner = _new_books()
    try:
        card = _act_opening(eng, owner, {
            "bank_lines": [{"amount": "4200.00"}],
            "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]})
        assert any("Acme Corporation" in w for w in card["warnings"]), card["warnings"]
        added = door.act(eng, "add_customer", {"name": "Acme Corporation"}, owner)
        assert added["kind"] == "card", added
        assert door.approve(eng, added["card_id"], added["digest"], owner)["kind"] == "posted"
        fresh = door.approve(eng, card["card_id"], card["digest"], owner)
        assert fresh["kind"] == "card", fresh
        assert fresh["replaces"] is True
        assert not any("Acme Corporation" in w for w in fresh["warnings"]), fresh["warnings"]
        posted = door.approve(eng, fresh["card_id"], fresh["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert sorted(_ledger_lines(posted), key=lambda ln: (ln["account"], ln["side"])) == [
            {"account": "1100", "name": "Bank", "side": "debit",
             "amount": "4200.00", "party": None},
            {"account": "1200", "name": "Accounts Receivable", "side": "debit",
             "amount": "600.00", "party": "Acme Corporation"},
            {"account": "3900", "name": "Opening Balance Equity", "side": "credit",
             "amount": "4800.00", "party": None}]
    finally:
        drop_everything(eng)
        eng.dispose()


def test_day_one_writes_nothing_before_approval_and_posts_the_card():
    eng, owner = _new_books()
    try:
        fields = {"bank_lines": [{"amount": "4200.00"}],
                  "customer_lines": [{"customer": "Acme Corporation", "amount": "600.00"}]}
        before = snapshot(eng)
        card = _act_opening(eng, owner, fields)
        diff = changes(before, snapshot(eng))
        assert set(diff) == {"approval"}, diff
        assert len(diff["approval"]["added"]) == 1
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(
            e["amount"] for e in card["books"])
    finally:
        drop_everything(eng)
        eng.dispose()
