"""Receiving more than is still due refuses with the figures and next action."""
from __future__ import annotations

import pytest

from buying import SUPPLIER, WIRE, create_order, receive, setup_books

pytestmark = pytest.mark.usefixtures("every_feature")


@pytest.fixture
def books(monkeypatch):
    yield from setup_books(monkeypatch)


def test_over_receipt_names_still_due_and_asked(books):
    from erpclaw_core import door

    eng, owner = books
    number, _, _ = create_order(eng, owner, [
        {"item": WIRE, "quantity": "4", "rate": "18.00"}])
    receive(eng, owner, number, [{"item": WIRE, "received": "4"}])
    refused = door.act(eng, "receive_purchase_order", {
        "order": number, "lines": [{"item": WIRE, "received": "1"}]}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "over_receipt"
    assert "0" in refused["text"] and "1" in refused["text"]
    assert WIRE in refused["text"] and number in refused["text"]
    assert refused["next_action"] == "change_purchase_order"
