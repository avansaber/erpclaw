"""The stock service's card rows on the sales cards.

With the stock output carrying card rows, the invoice, submit, delivery,
estimate-conversion and credit-note cards show each row after the line it
belongs to, with its figures recorded on that line; with none, each card
is as before.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import stock_sales as ss

from sales_books import Books
from conftest import file_books


D = Decimal

ROWS = [
    {"label": "Lot B-12", "value": "100 units",
     "figures": [{"text": "100", "kind": "quantity"}]},
    {"label": "Serial S-9", "value": "1 unit at 20.00",
     "figures": [{"text": "1", "kind": "quantity"}, {"text": "20.00", "kind": "amount"}]},
    {"label": "Lot rate", "value": "20.00 each",
     "figures": [{"text": "20.00", "kind": "unit_price"}]},
]


@pytest.fixture
def stocked(engine):
    """Copper Wire kept in Main, ten on hand at 20.00."""
    engine = file_books(engine)
    b = Books(engine, "Card Rows Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main", "10", "20.00", date(2026, 1, 1))
    return b


@pytest.fixture
def plant_rows(monkeypatch):
    """Carry the rows on every previewed issue and return, as the stock service will."""
    real = ss.stock

    def fake(ctx, service, **inp):
        out = real(ctx, service, **inp)
        if service == "preview_issue":
            for line in out["lines"]:
                line["card_rows"] = [dict(row) for row in ROWS]
        elif service == "preview_return":
            out["card_rows"] = [dict(row) for row in ROWS]
        return out

    monkeypatch.setattr(ss, "stock", fake)


def _propose(b: Books, contract: str, args: dict) -> dict:
    out = approvals.propose(b.engine, REGISTRY.contracts[contract], args, company_id=b.company)
    assert out.status == "card", out.text
    return out.card


def _amounts(card: dict) -> dict:
    """Each card line's label with the values of its recorded figures."""
    found = {}
    for i, (label, _value) in enumerate(card["lines"]):
        found[label] = [a["value"] for a in card["amounts"] if a["where"] == "lines" and a["index"] == i]
    return found


def _labels(card: dict) -> list:
    return [label for label, _value in card["lines"]]


def _runs(b: Books) -> tuple:
    """A draft and an order number, an invoice number, and an estimate number on these books."""
    _, draft = b.run("create_invoice", customer="Acme Corporation", submit=False,
                     items=[{"item": "Copper Wire", "quantity": 2}])
    _, ordered = b.run("create_sales_order", customer="Acme Corporation",
                       items=[{"item": "Copper Wire", "quantity": 2}], delivery_date="2026-11-30")
    _, sold = b.run("create_invoice", customer="Acme Corporation", items=[{"item": "Copper Wire", "quantity": 2}])
    _, quoted = b.run("create_estimate", customer="Acme Corporation",
                      items=[{"item": "Copper Wire", "quantity": 2}])
    return draft.data["number"], ordered.data["number"], sold.data["number"], quoted.data["number"]


def test_the_invoice_card_shows_each_row_after_the_cost(stocked, plant_rows):
    card = _propose(stocked, "create_invoice",
                    {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": 2}]})
    labels = _labels(card)
    at = labels.index("Cost")
    assert labels[at + 1:at + 4] == ["Lot B-12", "Serial S-9", "Lot rate"]
    assert [(label, value) for label, value in card["lines"] if label in
            ("Lot B-12", "Serial S-9", "Lot rate")] == [
        ("Lot B-12", "100 units"), ("Serial S-9", "1 unit at 20.00"), ("Lot rate", "20.00 each")]
    assert _amounts(card)["Lot B-12"] == ["100"]
    assert _amounts(card)["Serial S-9"] == ["1", "20.00"]
    assert _amounts(card)["Lot rate"] == ["20.00"]


def test_a_planted_quantity_figure_is_recorded_with_its_kind(stocked, plant_rows):
    card = _propose(stocked, "create_invoice",
                    {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": 2}]})
    hit = [a for a in card["amounts"] if a["label"] == "Lot B-12"]
    assert [(a["kind"], a["value"]) for a in hit] == [("quantity", "100")]


def test_the_submit_card_shows_each_row_after_the_cost(stocked, plant_rows):
    draft, _order, _sold, _quoted = _runs(stocked)
    card = _propose(stocked, "submit_invoice", {"invoice": draft})
    labels = _labels(card)
    at = labels.index("Cost")
    assert labels[at + 1:at + 4] == ["Lot B-12", "Serial S-9", "Lot rate"]
    assert _amounts(card)["Lot B-12"] == ["100"]


def test_the_delivery_card_shows_each_row_after_the_cost(stocked, plant_rows):
    _draft, order, _sold, _quoted = _runs(stocked)
    card = _propose(stocked, "deliver_order",
                    {"order": order, "items": [{"item": "Copper Wire", "quantity": 2}]})
    labels = _labels(card)
    at = labels.index("Cost")
    assert labels[at + 1:at + 4] == ["Lot B-12", "Serial S-9", "Lot rate"]
    assert _amounts(card)["Serial S-9"] == ["1", "20.00"]


def test_the_estimate_conversion_card_shows_each_row_after_the_cost(stocked, plant_rows):
    _draft, _order, _sold, quoted = _runs(stocked)
    card = _propose(stocked, "convert_estimate", {"estimate": quoted})
    labels = _labels(card)
    at = labels.index("Cost")
    assert labels[at + 1:at + 4] == ["Lot B-12", "Serial S-9", "Lot rate"]
    assert _amounts(card)["Lot rate"] == ["20.00"]


def test_the_credit_note_card_shows_each_row_after_the_return_line(stocked, plant_rows):
    _draft, _order, sold, _quoted = _runs(stocked)
    card = _propose(stocked, "create_credit_note",
                    {"invoice": sold, "items": [{"item": "Copper Wire", "quantity": 1}]})
    labels = _labels(card)
    at = labels.index("Back into stock")
    assert labels[at + 1:at + 4] == ["Lot B-12", "Serial S-9", "Lot rate"]
    assert _amounts(card)["Lot B-12"] == ["100"]
    assert _amounts(card)["Serial S-9"] == ["1", "20.00"]


def test_cards_with_no_rows_are_as_before(stocked, monkeypatch):
    """No rows, no new line: each card reads exactly as with the stock service as it is."""
    draft, order, sold, quoted = _runs(stocked)
    cases = [("create_invoice", {"customer": "Acme Corporation", "items": [{"item": "Copper Wire", "quantity": 2}]}),
             ("submit_invoice", {"invoice": draft}),
             ("deliver_order", {"order": order, "items": [{"item": "Copper Wire", "quantity": 2}]}),
             ("convert_estimate", {"estimate": quoted}),
             ("create_credit_note", {"invoice": sold, "items": [{"item": "Copper Wire", "quantity": 1}]})]
    real = ss.stock

    def fake(ctx, service, **inp):
        out = real(ctx, service, **inp)
        if service == "preview_issue":
            for line in out["lines"]:
                line["card_rows"] = []
        elif service == "preview_return":
            out["card_rows"] = []
        return out

    for contract, args in cases:
        monkeypatch.setattr(ss, "stock", fake)
        planted = _propose(stocked, contract, args)
        monkeypatch.setattr(ss, "stock", real)
        plain = _propose(stocked, contract, args)
        assert planted == plain
        assert "Lot B-12" not in _labels(plain)


def test_a_line_with_no_field_posts_as_before(stocked):
    _, out = stocked.run("create_invoice", customer="Acme Corporation",
                         items=[{"item": "Copper Wire", "quantity": 2}])
    assert out.status == "committed", out.text
    assert stocked.head("Copper Wire", "Main") == (D("8"), D("160.00"))
    stocked.verify()
