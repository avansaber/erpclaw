"""Stock guards: a receipt that is no longer latest, and a line that names a bin.

The warehouse has no bins, so stock refuses the bin as unknown before
anything is written."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from buying import BOARD, create_order, receive, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_cancel_after_a_later_receipt_is_not_latest(books):
    from erpclaw_core import door

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    _, first = receive(eng, owner, number, [{"item": BOARD, "received": "6"}])
    receive(eng, owner, number, [{"item": BOARD, "received": "4"}])
    refused = door.act(eng, "cancel_purchase_receipt",
                       {"receipt": first["data"]["number"]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "not_latest"


def test_bin_line_is_refused_with_nothing_written(books):
    from erpclaw_core import door
    from erpclaw_core import models as m

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": BOARD, "quantity": "10", "rate": "30.00"}])
    with eng.connect() as conn:
        entries_before = conn.execute(select(func.count()).select_from(m.ledger_entry)).scalar()
    refused = door.act(eng, "receive_purchase_order", {
        "order": number,
        "lines": [{"item": BOARD, "received": "2", "bin": "A-1"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "invalid_field" and refused["field"] == "lines.0.bin"
    with eng.connect() as conn:
        entries_after = conn.execute(select(func.count()).select_from(m.ledger_entry)).scalar()
    assert entries_after == entries_before
