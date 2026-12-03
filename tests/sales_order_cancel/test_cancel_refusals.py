"""The cancel refusals through the door, and again at the commit under the order's lock.

An unknown order, an already cancelled order, and an order with any delivery are refused in that order; the
delivery refusal names the order's first delivery.
"""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, new_id
from erpclaw_sales import order_cancel as oc

from cancel_books import CANCEL, books, ctx_of, play, refuse, take_order  # noqa: F401


def _commit(eng, company, number):
    with eng.begin() as conn:
        return oc.commit_cancel_order(ctx_of(conn, company), oc.CancelSalesOrder(order=number), new_id())


def test_unknown_order(books):
    eng, owner, company = books
    refused = refuse(eng, owner, CANCEL, {"order": "SO-2026-00009"})
    assert refused["code"] == "order_unknown"
    assert "SO-2026-00009" in refused["text"]
    with pytest.raises(Refusal) as caught:
        _commit(eng, company, "SO-2026-00009")
    assert caught.value.code == "order_unknown"


def test_second_cancel(books, monkeypatch):
    eng, owner, company = books
    number = take_order(eng, owner, monkeypatch, "Acme Corporation", "Copper Wire", "1", "2026-11-20")
    play(eng, owner, CANCEL, {"order": number}, monkeypatch)
    refused = refuse(eng, owner, CANCEL, {"order": number})
    assert refused["code"] == "already_cancelled"
    assert refused["text"] == "SO-2026-00001 is already cancelled."
    with pytest.raises(Refusal) as caught:
        _commit(eng, company, number)
    assert caught.value.code == "already_cancelled"


def test_order_with_a_delivery(books, monkeypatch):
    eng, owner, company = books
    number = take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "6", "2026-11-20")
    play(eng, owner, "deliver_order", {"order": number, "items": [{"item": "Copper Wire", "quantity": "2"}]},
         monkeypatch)
    refused = refuse(eng, owner, CANCEL, {"order": number})
    assert refused["code"] == "order_delivered"
    assert refused["text"] == "SO-2026-00001 has delivery DN-2026-00001, so it can't be cancelled."
    with pytest.raises(Refusal) as caught:
        _commit(eng, company, number)
    assert caught.value.code == "order_delivered"


def test_order_with_two_deliveries_names_the_first(books, monkeypatch):
    eng, owner, _company = books
    number = take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "6", "2026-11-20")
    for _ in range(2):
        play(eng, owner, "deliver_order", {"order": number, "items": [{"item": "Copper Wire", "quantity": "2"}]},
             monkeypatch)
    refused = refuse(eng, owner, CANCEL, {"order": number})
    assert refused["code"] == "order_delivered"
    assert "DN-2026-00001" in refused["text"]
    assert "DN-2026-00002" not in refused["text"]


def test_an_invoiced_order_is_refused_by_its_delivery(books, monkeypatch):
    eng, owner, _company = books
    number = take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "2", "2026-11-20")
    play(eng, owner, "deliver_order", {"order": number}, monkeypatch)
    play(eng, owner, "create_invoice", {"customer": "Hooli", "order": number}, monkeypatch)
    refused = refuse(eng, owner, CANCEL, {"order": number})
    assert refused["code"] == "order_delivered"
    assert "DN-2026-00001" in refused["text"]
