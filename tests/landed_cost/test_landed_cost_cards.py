"""Landed cost over goods receipts: part sold, all sold, and the split by value.

Each flow plays the card through the real approval path and checks its
figures, its filled-in date, its posting, the stock on hand and value, the
landed-cost read and that the stock books agree.
"""
from __future__ import annotations

from landed_cost_books import (DAY, TODAY, amount_rows, book_figures, check_ok, company, filled, figures,
                               head_of, landed_posting, play, propose, read_landed, read_stock, read_vs_books,
                               record_bill, receive_gr, sell, setup_books)


def test_part_sold_raises_only_the_on_hand_share(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                                 "bill": "BILL-2026-00001"})
    assert card.status == "card", card.text
    assert card.card["title"] == "Add landed cost"
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "6", "60.00", "36.00", "24.00"]
    assert figures(card, "To stock") == ["36.00"]
    assert figures(card, "To cost of goods") == ["24.00"]
    assert book_figures(card) == ["36.00", "24.00", "60.00"]
    assert filled(card) == [("date", TODAY)]
    assert card.card["needs"]["amount"] == "60.00"
    out = play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                             "bill": "BILL-2026-00001"})[1]
    assert out.data["number"] == "LC-2026-00001"
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "36.00"), ("5100", "debit", "24.00"),
                                                            ("6010", "credit", "60.00")]
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "108.00")
    seen = read_stock(engine, cid, item="Widget")
    assert ("value", "Widget @ Main Warehouse", "108.00") in amount_rows(seen.amounts)
    books = read_vs_books(engine, cid)
    assert ("gap", "Main Warehouse", "0.00") in amount_rows(books.amounts)
    landed = read_landed(engine, cid, receipt="GR-2026-00001")
    assert landed.data == {"count": 1}
    assert amount_rows(landed.amounts) == [
        ("share", "LC-2026-00001 | GR-2026-00001 line 1", "60.00"),
        ("on_hand_share", "LC-2026-00001 | GR-2026-00001 line 1", "36.00"),
        ("sold_share", "LC-2026-00001 | GR-2026-00001 line 1", "24.00")]
    check_ok(engine, cid)


def test_all_sold_sends_the_whole_charge_to_cost_of_goods(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "10", "rate": "40.00"}])
    sell(engine, cid, "Gizmo", "10", "60.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                                 "bill": "BILL-2026-00001"})
    assert card.status == "card", card.text
    assert figures(card, "Gizmo (GR-2026-00001 line 1)") == ["10", "0", "60.00", "0.00", "60.00"]
    assert figures(card, "To stock") == ["0.00"]
    assert figures(card, "To cost of goods") == ["60.00"]
    assert book_figures(card) == ["60.00", "60.00"]
    out = play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                             "bill": "BILL-2026-00001"})[1]
    assert out.data["number"] == "LC-2026-00001"
    assert landed_posting(engine, cid, "LC-2026-00001") == [("5100", "debit", "60.00"), ("6010", "credit", "60.00")]
    assert head_of(engine, cid, "Gizmo", "Main Warehouse") == ("0", "0.00")
    landed = read_landed(engine, cid, receipt="GR-2026-00001")
    assert landed.data == {"count": 1}
    assert amount_rows(landed.amounts) == [
        ("share", "LC-2026-00001 | GR-2026-00001 line 1", "60.00"),
        ("on_hand_share", "LC-2026-00001 | GR-2026-00001 line 1", "0.00"),
        ("sold_share", "LC-2026-00001 | GR-2026-00001 line 1", "60.00")]
    check_ok(engine, cid)


def test_split_by_value_leaves_the_leftover_on_the_last_line(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"},
                             {"item": "Gizmo", "quantity": "5", "rate": "40.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "100.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "100.00",
                                 "bill": "BILL-2026-00001", "split": "by_value", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "10", "33.33", "33.33", "0.00"]
    assert figures(card, "Gizmo (GR-2026-00001 line 2)") == ["5", "5", "66.67", "66.67", "0.00"]
    assert figures(card, "To stock") == ["100.00"]
    assert figures(card, "To cost of goods") == ["0.00"]
    assert book_figures(card) == ["100.00", "100.00"]
    assert filled(card) == []
    out = play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "100.00",
                             "bill": "BILL-2026-00001", "split": "by_value", "date": DAY})[1]
    assert out.data["number"] == "LC-2026-00001"
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "100.00"),
                                                            ("6010", "credit", "100.00")]
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "133.33")
    assert head_of(engine, cid, "Gizmo", "Main Warehouse") == ("5", "266.67")
    landed = read_landed(engine, cid, receipt="GR-2026-00001")
    assert landed.data == {"count": 2}
    check_ok(engine, cid)
