"""The invoice card lists the rate and warehouse it filled in, takes
no_tax, and refuses a foreign currency. Through door.act/door.approve on
made-up books carrying the test mark, mirroring the shared test seed."""
from __future__ import annotations

import pytest

from erpclaw_core import db, door, setup

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books


ITEMS = [("Circuit Board", "45.00"), ("Copper Wire", "28.00"), ("Motor Housing Unit", "120.00")]
OPENING = [("Circuit Board", "46", "30.00"), ("Copper Wire", "62", "18.00"),
           ("Motor Housing Unit", "15", "66.00")]
SEED_INVOICES = [
    # (day, customer, [(item, quantity, rate)])
    ("2026-11-01", "Hooli", [("Circuit Board", "1", "45.00")]),
    ("2026-11-03", "Wayne Enterprises", [("Circuit Board", "2", "45.00")]),
    ("2026-11-05", "Acme Corporation", [("Copper Wire", "2", "28.00")]),
    ("2026-11-10", "Wayne Enterprises", [("Motor Housing Unit", "2", "120.00")]),
    ("2026-11-11", "Hooli", [("Circuit Board", "3", "45.00")]),
    ("2026-11-12", "Pied Piper", [("Motor Housing Unit", "1", "120.00")]),
]


def _play(eng, owner, action, fields, day, monkeypatch):
    """One approved card on the given business day; the tests fail otherwise."""
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def base(monkeypatch):
    """Base-like books: Stark Manufacturing in USD, five customers, three FIFO
    stock items in Main Warehouse, six submitted 2026 invoices, so the next
    invoice is INV-2026-00007. Today is 2026-11-15."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": "Stark Manufacturing", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              "2025-01-01", monkeypatch)
        for name in ("Acme Corporation", "Hooli", "Initech", "Pied Piper", "Wayne Enterprises"):
            _play(eng, owner, "add_customer", {"name": name}, "2025-01-01", monkeypatch)
        for name, price in ITEMS:
            _play(eng, owner, "add_item",
                  {"name": name, "price": price, "unit": "each", "kind": "stock",
                   "valuation_method": "fifo"},
                  "2025-01-01", monkeypatch)
        _play(eng, owner, "record_opening_stock",
              {"lines": [{"item": item, "warehouse": "Main Warehouse", "quantity": qty, "rate": rate}
                         for item, qty, rate in OPENING]},
              "2025-01-01", monkeypatch)
        for i, (day, customer, lines) in enumerate(SEED_INVOICES, 1):
            posted = _play(eng, owner, "create_invoice",
                           {"customer": customer,
                            "items": [{"item": item, "quantity": qty, "rate": rate}
                                      for item, qty, rate in lines]},
                           day, monkeypatch)
            assert posted["data"]["number"] == f"INV-2026-{i:05d}", posted["data"]
        _play(eng, owner, "record_payment",
              {"customer": "Hooli", "amount": "45.00", "invoice": "INV-2026-00001"},
              "2026-11-02", monkeypatch)
        _play(eng, owner, "record_payment",
              {"customer": "Acme Corporation", "amount": "56.00", "invoice": "INV-2026-00003"},
              "2026-11-12", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
        assert door.books_marked(eng) is True
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _figures(card):
    out = {}
    for row in card["rows"]:
        out.setdefault(row["label"], []).extend(row["amounts"])
    return out


def _books(card):
    return [entry["amount"] for entry in card["books"]]


def _filled(card):
    return [(entry["field"], entry["value"]) for entry in card["filled_in"]]


def _tax(card):
    return next(row for row in card["rows"] if row["label"] == "Tax")


def _ledger_lines(posted):
    return [line for posting in posted["ledger"] for line in posting["lines"]]


def test_sent_rate_lists_only_the_warehouse(base):
    eng, owner = base
    before = snapshot(eng)
    card = door.act(eng, "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00"}]},
                    owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("items.0.warehouse", "Main Warehouse")]
    figures = _figures(card)
    assert figures["Item"] == ["28.00", "56.00"]
    assert figures["List price"] == ["28.00", "0.00"]
    assert figures["Cost"] == ["36.00"]
    assert figures["Total"] == ["56.00"]
    assert _books(card) == ["56.00", "56.00", "36.00", "36.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007", "total": "56.00"}
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)] == [
        ("1200", "debit", "56.00", "Acme Corporation"),
        ("4100", "credit", "56.00", None),
        ("5100", "debit", "36.00", None),
        ("1300", "credit", "36.00", None),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_unsent_rate_lists_rate_and_warehouse_without_list_price(base):
    eng, owner = base
    card = door.act(eng, "create_invoice",
                    {"customer": "Hooli",
                     "items": [{"item": "Circuit Board", "quantity": "5"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("items.0.rate", "45.00"), ("items.0.warehouse", "Main Warehouse")]
    figures = _figures(card)
    assert "List price" not in figures
    assert figures["Item"] == ["45.00", "225.00"]
    assert figures["Cost"] == ["150.00"]
    assert figures["Total"] == ["225.00"]
    assert _books(card) == ["225.00", "225.00", "150.00", "150.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007", "total": "225.00"}
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in _ledger_lines(posted)] == [
        ("1200", "debit", "225.00"),
        ("4100", "credit", "225.00"),
        ("5100", "debit", "150.00"),
        ("1300", "credit", "150.00"),
    ]


def test_two_unsent_lines_list_four_filled_in(base):
    eng, owner = base
    card = door.act(eng, "create_invoice",
                    {"customer": "Acme Corporation",
                     "items": [{"item": "Circuit Board", "quantity": "2"},
                               {"item": "Copper Wire", "quantity": "3"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("items.0.rate", "45.00"), ("items.0.warehouse", "Main Warehouse"),
                             ("items.1.rate", "28.00"), ("items.1.warehouse", "Main Warehouse")]
    figures = _figures(card)
    assert figures["Item"] == ["45.00", "90.00", "28.00", "84.00"]
    assert figures["Cost"] == ["60.00", "54.00"]
    assert figures["Total"] == ["174.00"]
    assert _books(card) == ["174.00", "174.00", "114.00", "114.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007", "total": "174.00"}
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in _ledger_lines(posted)] == [
        ("1200", "debit", "174.00"),
        ("4100", "credit", "174.00"),
        ("5100", "debit", "114.00"),
        ("1300", "credit", "114.00"),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_no_tax_on_a_service_item_ignores_tax_and_posts_two_lines(base, monkeypatch):
    eng, owner = base
    _play(eng, owner, "add_item", {"name": "iPhones", "price": "1000.00"}, "2026-11-15", monkeypatch)
    before = snapshot(eng)
    card = door.act(eng, "create_invoice",
                    {"customer": "Hooli",
                     "items": [{"item": "iPhones", "quantity": "10", "rate": "1000.00"}],
                     "no_tax": True},
                    owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    tax = _tax(card)
    assert tax["amounts"] == [] and "ignored" in tax["value"]
    figures = _figures(card)
    assert figures["Item"] == ["1000.00", "10000.00"]
    assert figures["Total"] == ["10000.00"]
    assert _books(card) == ["10000.00", "10000.00"]
    assert _filled(card) == []
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007", "total": "10000.00"}
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)] == [
        ("1200", "debit", "10000.00", "Hooli"),
        ("4100", "credit", "10000.00", None),
    ]


def test_no_tax_on_a_stock_item_keeps_the_figures(base):
    eng, owner = base
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00"}]}
    plain = door.act(eng, "create_invoice", dict(fields), owner)
    flagged = door.act(eng, "create_invoice", {**fields, "no_tax": True}, owner)
    assert plain["kind"] == flagged["kind"] == "card", (plain, flagged)
    assert _figures(flagged) == _figures(plain)
    assert _books(flagged) == _books(plain)
    assert _filled(flagged) == _filled(plain)
    assert "ignored" in _tax(flagged)["value"]
    assert "ignored" not in _tax(plain)["value"]
    assert _tax(flagged)["amounts"] == _tax(plain)["amounts"] == []


def test_unknown_item_with_no_tax_refuses_item_unknown(base):
    eng, owner = base
    before = snapshot(eng)
    refused = door.act(eng, "create_invoice",
                       {"customer": "Hooli",
                        "items": [{"item": "iPhones", "quantity": "10", "rate": "1000.00"}],
                        "no_tax": True},
                       owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "item_unknown"
    assert refused["next_action"] == "add_item"
    assert changes(before, snapshot(eng)) == {}


def test_foreign_currency_is_refused_and_books_currency_passes(base):
    eng, owner = base
    before = snapshot(eng)
    fields = {"customer": "Acme Corporation",
              "items": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00"}]}
    refused = door.act(eng, "create_invoice", {**fields, "currency": "EUR"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "no_rate"
    assert refused["next_action"] == "set_exchange_rate"
    assert refused["choices"] == []
    assert "EUR" in refused["text"]
    assert changes(before, snapshot(eng)) == {}
    lower = door.act(eng, "create_invoice", {**fields, "currency": "eur"}, owner)
    assert (lower["kind"], lower.get("code"), lower.get("next_action")) == (
        "refusal", "no_rate", "set_exchange_rate"), lower
    assert "EUR" in lower["text"]
    assert changes(before, snapshot(eng)) == {}
    for sent in ({"currency": "USD"}, {"currency": "usd"}, {}):
        card = door.act(eng, "create_invoice", {**fields, **sent}, owner)
        assert card["kind"] == "card", (sent, card)
        assert _filled(card) == [("items.0.warehouse", "Main Warehouse")]


def test_draft_without_warehouse_lists_no_warehouse(base):
    eng, owner = base
    card = door.act(eng, "create_invoice",
                    {"customer": "Acme Corporation", "submit": False,
                     "items": [{"item": "Copper Wire", "quantity": "2"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("items.0.rate", "28.00")]
    assert [row["label"] for row in card["rows"]].count("From") == 0


def test_service_without_rate_lists_rate_and_no_warehouse(base, monkeypatch):
    eng, owner = base
    _play(eng, owner, "add_item", {"name": "iPhones", "price": "1000.00"}, "2026-11-15", monkeypatch)
    card = door.act(eng, "create_invoice",
                    {"customer": "Hooli",
                     "items": [{"item": "iPhones", "quantity": "2"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("items.0.rate", "1000.00")]
    figures = _figures(card)
    assert "List price" not in figures
    assert "Cost" not in figures
    assert figures["Item"] == ["1000.00", "2000.00"]
    assert figures["Total"] == ["2000.00"]
    assert _books(card) == ["2000.00", "2000.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007", "total": "2000.00"}
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in _ledger_lines(posted)] == [
        ("1200", "debit", "2000.00"),
        ("4100", "credit", "2000.00"),
    ]
