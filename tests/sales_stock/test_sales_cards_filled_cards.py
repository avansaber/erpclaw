"""The payment, reversal, cancellation, delivery and credit-note cards
list what they filled in; reverse_payment takes latest; get_metric serves
open_invoice_count. Through door.act/door.approve on made-up books carrying
the test mark, mirroring the shared test seed."""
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
    stock items in Main Warehouse, six submitted 2026 invoices, two payments
    (PAY-2026-00001 Hooli, PAY-2026-00002 Acme). Today is 2026-11-15."""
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
    return [entry["amount"] for entry in card["books"] if entry["amount"] is not None]


def _filled(card):
    return [(entry["field"], entry["value"]) for entry in card["filled_in"]]


def _ledger_lines(posted):
    return [line for posting in posted["ledger"] for line in posting["lines"]]


def test_payment_oldest_first_lists_four_filled_in(base):
    eng, owner = base
    before = snapshot(eng)
    card = door.act(eng, "record_payment",
                    {"customer": "Wayne Enterprises", "amount": "25.00", "oldest_first": True},
                    owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("invoice", "INV-2026-00002"), ("account", "1100 Bank"),
                             ("date", "2026-11-15"), ("method", "not recorded")]
    figures = _figures(card)
    assert figures["Amount received"] == ["25.00"]
    assert figures["Applied to"] == ["25.00", "90.00"]
    assert _books(card) == ["25.00", "25.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "PAY-2026-00003", "amount": "25.00"}
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)] == [
        ("1100", "debit", "25.00", None),
        ("1200", "credit", "25.00", "Wayne Enterprises"),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_payment_with_everything_sent_lists_nothing(base):
    eng, owner = base
    card = door.act(eng, "record_payment",
                    {"customer": "Hooli", "amount": "10.00", "invoice": "INV-2026-00005",
                     "account": "1100 Bank", "date": "2026-11-15", "method": "bank transfer"},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == []


def test_reverse_latest_lists_payment_and_date(base):
    eng, owner = base
    before = snapshot(eng)
    card = door.act(eng, "reverse_payment",
                    {"customer": "Acme Corporation", "latest": True}, owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("payment", "PAY-2026-00002"), ("date", "2026-11-15")]
    figures = _figures(card)
    assert figures["Amount received"] == ["56.00"]
    assert figures["Owes again"] == ["56.00", "56.00"]
    assert _books(card) == ["56.00", "56.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "PAY-2026-00002"}
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)] == [
        ("1100", "credit", "56.00", None),
        ("1200", "debit", "56.00", "Acme Corporation"),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_reverse_customer_alone_takes_the_only_payment_and_the_card_names_it(base):
    eng, owner = base
    card = door.act(eng, "reverse_payment", {"customer": "Acme Corporation"}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("payment", "PAY-2026-00002"), ("date", "2026-11-15")]
    why = {row["field"]: row for row in card["filled_in"]}["payment"]
    assert why["why"] == "only_one" and "the only payment of Acme Corporation that stands" in why["text"]


def test_reverse_customer_alone_asks_when_two_payments_stand(base):
    eng, owner = base
    before = door.act(eng, "reverse_payment", {"customer": "Acme Corporation"}, owner)
    assert before["kind"] == "card", before
    invoice = door.act(eng, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Copper Wire", "quantity": "1", "rate": "10.00"}]}, owner)
    posted = door.approve(eng, invoice["card_id"], invoice["digest"], owner)
    assert posted["kind"] == "posted", posted
    paid = door.act(eng, "record_payment", {"invoice": posted["data"]["number"], "amount": "10.00",
                                            "account": "1100 Bank", "method": "bank transfer"}, owner)
    assert door.approve(eng, paid["card_id"], paid["digest"], owner)["kind"] == "posted"
    refused = door.act(eng, "reverse_payment", {"customer": "Acme Corporation"}, owner)
    assert refused["kind"] == "refusal" and refused["code"] == "payment_ambiguous", refused
    assert len(refused["choices"]) == 2


def test_reverse_latest_without_customer_still_asks(base):
    eng, owner = base
    refused = door.act(eng, "reverse_payment", {"latest": True}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "payment_missing"


def test_reverse_sent_payment_wins_over_latest(base):
    eng, owner = base
    card = door.act(eng, "reverse_payment",
                    {"payment": "PAY-2026-00002", "customer": "Acme Corporation", "latest": True},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("date", "2026-11-15")]


def _invoice_174(eng, owner, monkeypatch):
    return _play(eng, owner, "create_invoice",
                 {"customer": "Acme Corporation",
                  "items": [{"item": "Circuit Board", "quantity": "2", "rate": "45.00"},
                            {"item": "Copper Wire", "quantity": "3", "rate": "28.00"}]},
                 "2026-11-15", monkeypatch)


def test_cancel_lists_date_and_reverses(base, monkeypatch):
    eng, owner = base
    posted_inv = _invoice_174(eng, owner, monkeypatch)
    assert posted_inv["data"] == {"number": "INV-2026-00007", "total": "174.00"}
    before = snapshot(eng)
    card = door.act(eng, "cancel_invoice", {"invoice": "INV-2026-00007"}, owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("date", "2026-11-15")]
    figures = _figures(card)
    assert figures["Total"] == ["174.00"]
    assert figures["Circuit Board"] == ["60.00", "1200.00"]
    assert figures["Copper Wire"] == ["54.00", "1080.00"]
    assert _books(card) == ["174.00", "174.00", "114.00", "114.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "INV-2026-00007"}
    assert sorted((ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)) == [
        ("1200", "credit", "174.00", "Acme Corporation"),
        ("1300", "debit", "114.00", None),
        ("4100", "debit", "174.00", None),
        ("5100", "credit", "114.00", None),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_cancel_with_date_sent_lists_nothing(base, monkeypatch):
    eng, owner = base
    _invoice_174(eng, owner, monkeypatch)
    card = door.act(eng, "cancel_invoice",
                    {"invoice": "INV-2026-00007", "date": "2026-11-15"}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == []


def test_cancel_draft_lists_no_date(base, monkeypatch):
    eng, owner = base
    draft = _play(eng, owner, "create_invoice",
                  {"customer": "Hooli", "submit": False,
                   "items": [{"item": "Copper Wire", "quantity": "1", "rate": "28.00"}]},
                  "2026-11-15", monkeypatch)
    card = door.act(eng, "cancel_invoice", {"invoice": draft["data"]["number"]}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == []


def _order_6_wire(eng, owner, monkeypatch):
    posted = _play(eng, owner, "create_sales_order",
                   {"customer": "Hooli",
                    "items": [{"item": "Copper Wire", "quantity": "6"}],
                    "delivery_date": "2026-11-20"},
                   "2026-11-15", monkeypatch)
    assert posted["data"]["number"] == "SO-2026-00001", posted["data"]
    return posted


def test_delivery_lists_date_and_warehouse(base, monkeypatch):
    eng, owner = base
    _order_6_wire(eng, owner, monkeypatch)
    before = snapshot(eng)
    card = door.act(eng, "deliver_order",
                    {"order": "SO-2026-00001",
                     "items": [{"item": "Copper Wire", "quantity": "4"}]},
                    owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("date", "2026-11-15"), ("items.0.warehouse", "Main Warehouse")]
    assert _figures(card)["Cost"] == ["72.00"]
    assert _books(card) == ["72.00", "72.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "DN-2026-00001", "order": "SO-2026-00001",
                              "status": "partly_delivered"}
    assert [(ln["account"], ln["side"], ln["amount"]) for ln in _ledger_lines(posted)] == [
        ("5100", "debit", "72.00"),
        ("1300", "credit", "72.00"),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_delivery_of_rest_lists_date_only(base, monkeypatch):
    eng, owner = base
    _order_6_wire(eng, owner, monkeypatch)
    card = door.act(eng, "deliver_order", {"order": "SO-2026-00001"}, owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("date", "2026-11-15")]


def test_delivery_with_warehouse_sent_lists_date_only(base, monkeypatch):
    eng, owner = base
    _order_6_wire(eng, owner, monkeypatch)
    card = door.act(eng, "deliver_order",
                    {"order": "SO-2026-00001",
                     "items": [{"item": "Copper Wire", "quantity": "4",
                                "warehouse": "Main Warehouse"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == [("date", "2026-11-15")]


def test_credit_note_lists_date(base):
    eng, owner = base
    before = snapshot(eng)
    card = door.act(eng, "create_credit_note",
                    {"invoice": "INV-2026-00005",
                     "items": [{"item": "Circuit Board", "quantity": "1"}]},
                    owner)
    assert card["kind"] == "card", card
    assert changes(before, snapshot(eng)).keys() == {"approval"}
    assert _filled(card) == [("date", "2026-11-15")]
    figures = _figures(card)
    assert figures["Invoice"] == ["135.00"]
    assert figures["Credit"] == ["45.00", "45.00"]
    assert figures["Back into stock"] == ["30.00"]
    assert figures["Total credit"] == ["45.00"]
    assert figures["Outstanding after"] == ["90.00"]
    assert _books(card) == ["45.00", "45.00", "30.00", "30.00"]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"number": "CN-2026-00001", "total": "45.00"}
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"]) for ln in _ledger_lines(posted)] == [
        ("4130", "debit", "45.00", None),
        ("1200", "credit", "45.00", "Hooli"),
        ("5100", "credit", "30.00", None),
        ("1300", "debit", "30.00", None),
    ]
    assert sorted(ln["amount"] for ln in _ledger_lines(posted)) == sorted(_books(card))


def test_credit_note_with_date_sent_lists_nothing(base):
    eng, owner = base
    card = door.act(eng, "create_credit_note",
                    {"invoice": "INV-2026-00005", "date": "2026-11-15",
                     "items": [{"item": "Circuit Board", "quantity": "1"}]},
                    owner)
    assert card["kind"] == "card", card
    assert _filled(card) == []


def test_open_invoice_count_is_four(base):
    eng, owner = base
    read = door.act(eng, "get_metric", {"metric": "open_invoice_count"}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["metric"] == "open_invoice_count"
    assert read["data"]["value"] == "4"
    assert read["data"]["unit"] == "count"
    assert read["amounts"] == []
