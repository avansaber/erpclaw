"""A sales card's line carries the lot, serial, expired-lot tick and reservation only when the line named them.

The card of a plain invoice line, as proposed and as the waiting list shows it again from the stored card, has
none of the four fields; a line with the tick has `use_expired_lot: true`. The delivery and credit-note lines
leave theirs out the same way.
"""
from __future__ import annotations

from datetime import date

import pytest

from erpclaw_core import approvals, db
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_stock import pass_through

from sales_books import Books
from conftest import file_books


LINE_FIELDS = ("lot", "serial", "use_expired_lot", "reservation")


@pytest.fixture
def stocked(engine):
    """Copper Wire kept in Main, ten on hand at 20.00."""
    from erpclaw_core import door  # inside the fixture, as in the card helper below

    engine = file_books(engine)
    b = Books(engine, "Named Fields Co")
    if not door.books_marked(engine):
        db.mark_demo(engine, db.EVAL_MARK)
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main", "10", "20.00", date(2026, 1, 1))
    return b


def _invoice_card(b: Books, line: dict) -> tuple[dict, dict]:
    """The proposed invoice card, and the same card as the waiting list shows it again from the stored card."""
    from erpclaw_core import door  # inside the test: the CLI tests fake the door module before its first import

    out = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"],
                            {"customer": "Acme Corporation", "items": [line]}, company_id=b.company)
    assert out.status == "card", out.text
    seen = [c for c in door.own_waiting(b.engine, door.person(b.engine)) if c["card_id"] == out.approval_id]
    assert len(seen) == 1
    return out.card, seen[0]


def test_a_plain_invoice_line_card_has_no_line_field(stocked):
    card, waiting = _invoice_card(stocked, {"item": "Copper Wire", "quantity": "3", "rate": "28.00"})
    assert card["title"] == "Create and submit a sales invoice"
    line = waiting["fields"]["items"][0]
    assert (line["item"], line["quantity"], line["rate"]) == ("Copper Wire", "3", "28.00")
    assert [name for name in LINE_FIELDS if name in line] == []


def test_a_line_sent_with_each_field_unset_has_no_line_field(stocked):
    _, waiting = _invoice_card(stocked, {"item": "Copper Wire", "quantity": "3", "lot": "", "serial": None,
                                         "use_expired_lot": False, "reservation": ""})
    line = waiting["fields"]["items"][0]
    assert [name for name in LINE_FIELDS if name in line] == []


def test_a_ticked_invoice_line_card_has_the_tick_true(stocked):
    # stock reads the tick, so the card is made
    assert "use_expired_lot" not in pass_through.FIELDS
    _, waiting = _invoice_card(stocked, {"item": "Copper Wire", "quantity": "3", "use_expired_lot": True})
    line = waiting["fields"]["items"][0]
    assert line["use_expired_lot"] is True
    assert [name for name in LINE_FIELDS if name in line] == ["use_expired_lot"]


def _dumped_lines(action: str, args: dict) -> list[dict]:
    load_plugins()
    return REGISTRY.contracts[action].input_model.model_validate(args).model_dump(mode="json")["items"]


def test_a_delivery_line_dump_keeps_only_the_named_fields():
    plain, ticked = _dumped_lines("deliver_order", {"order": "SO-2026-00001", "items": [
        {"item": "Copper Wire", "quantity": "1"},
        {"item": "Copper Wire", "quantity": "1", "use_expired_lot": True, "reservation": "R-7"}]})
    assert [name for name in LINE_FIELDS if name in plain] == []
    assert {name: ticked[name] for name in LINE_FIELDS if name in ticked} == {
        "use_expired_lot": True, "reservation": "R-7"}


def test_a_credit_note_line_dump_keeps_only_the_named_fields():
    plain, named = _dumped_lines("create_credit_note", {"invoice": "INV-2026-00001", "items": [
        {"item": "Copper Wire", "quantity": "1", "lot": ""},
        {"item": "Copper Wire", "quantity": "1", "serial": "S-1"}]})
    assert "lot" not in plain and "serial" not in plain
    assert ("lot" in named, named["serial"]) == (False, "S-1")
