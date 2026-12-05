"""Landed cost splits, methods, warehouses and purchase receipts.

By quantity and equal with the leftover on the last line, the default split,
moving average, two warehouses with their own inventory accounts, a purchase
receipt by its number, and two receipts at one rate sharing a FIFO group.
Each flow commits and the stock books agree after it.
"""
from __future__ import annotations

from landed_cost_books import (DAY, amount_rows, book_figures, check_ok, company, extra_stock_account, figures,
                               head_of, landed_posting, make_item, make_warehouse, play, propose, read_landed,
                               record_bill, receive_gr, sell, setup_books)


def test_split_by_quantity_over_two_receipts(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "12.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "10.00",
                                 "bill": "BILL-2026-00001", "split": "by_qty", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["1", "1", "3.33", "3.33", "0.00"]
    assert figures(card, "Widget (GR-2026-00002 line 1)") == ["2", "2", "6.67", "6.67", "0.00"]
    assert figures(card, "To stock") == ["10.00"]
    assert figures(card, "Stays in freight") == ["0.00"]
    out = play(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "10.00",
                             "bill": "BILL-2026-00001", "split": "by_qty", "date": DAY})[1]
    assert out.data["number"] == "LC-2026-00001"
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("3", "44.00")
    assert read_landed(engine, cid).data == {"count": 2}
    check_ok(engine, cid)


def test_split_equal_over_three_lines(engine):
    cid = company(engine)
    setup_books(engine, cid)
    make_item(engine, cid, "Sprocket", rate="25.00", method="fifo")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"},
                             {"item": "Gizmo", "quantity": "5", "rate": "40.00"},
                             {"item": "Sprocket", "quantity": "2", "rate": "25.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "100.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "100.00",
                                 "bill": "BILL-2026-00001", "split": "equal", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "10", "33.33", "33.33", "0.00"]
    assert figures(card, "Gizmo (GR-2026-00001 line 2)") == ["5", "5", "33.34", "33.34", "0.00"]
    assert figures(card, "Sprocket (GR-2026-00001 line 3)") == ["2", "2", "33.33", "33.33", "0.00"]
    assert figures(card, "To stock") == ["100.00"]
    assert book_figures(card) == ["100.00", "100.00"]
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "100.00",
                       "bill": "BILL-2026-00001", "split": "equal", "date": DAY})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "133.33")
    assert head_of(engine, cid, "Gizmo", "Main Warehouse") == ("5", "233.34")
    assert head_of(engine, cid, "Sprocket", "Main Warehouse") == ("2", "83.33")
    check_ok(engine, cid)


def test_moving_average_uses_the_head_on_hand(engine):
    cid = company(engine)
    setup_books(engine, cid, method="moving_average")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}])
    sell(engine, cid, "Widget", "4", "20.00")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                                 "bill": "BILL-2026-00001"})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "6", "60.00", "36.00", "24.00"]
    play(engine, cid, {"receipts": ["GR-2026-00001"], "charge": "60.00",
                       "bill": "BILL-2026-00001"})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("6", "96.00")
    check_ok(engine, cid)


def test_two_warehouses_post_two_inventory_debits(engine):
    cid = company(engine)
    setup_books(engine, cid)
    leeds_account = extra_stock_account(engine, cid, "1301", "Inventory - Leeds")
    make_warehouse(engine, cid, "Leeds", account=leeds_account)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "10.00"}],
               warehouse="Main Warehouse")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}], warehouse="Leeds")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "60.00",
                                 "bill": "BILL-2026-00001", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["10", "10", "27.27", "27.27", "0.00"]
    assert figures(card, "Widget (GR-2026-00002 line 1)") == ["10", "10", "32.73", "32.73", "0.00"]
    assert book_figures(card) == ["27.27", "32.73", "60.00"]
    play(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "60.00",
                       "bill": "BILL-2026-00001", "date": DAY})
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "27.27"),
                                                            ("1301", "debit", "32.73"),
                                                            ("6010", "credit", "60.00")]
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "127.27")
    assert head_of(engine, cid, "Widget", "Leeds") == ("10", "152.73")
    check_ok(engine, cid)


def test_purchase_receipt_by_its_number(engine):
    cid = company(engine)
    setup_books(engine, cid)
    play(engine, cid, {"supplier": "Elm Bearing Foundry", "delivery_date": "2026-11-20",
                       "lines": [{"item": "Widget", "quantity": "10", "rate": "10.00"}]},
         "create_purchase_order")
    play(engine, cid, {"order": "PO-2026-00001",
                       "lines": [{"item": "Widget", "received": "10"}],
                       "warehouse": "Main Warehouse", "date": DAY}, "receive_purchase_order")
    record_bill(engine, cid, [{"account": "6010", "amount": "60.00"}])
    card = propose(engine, cid, {"receipts": ["PRN-2026-00001"], "charge": "60.00",
                                 "bill": "BILL-2026-00001", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (PRN-2026-00001 line 1)") == ["10", "10", "60.00", "60.00", "0.00"]
    assert figures(card, "To stock") == ["60.00"]
    out = play(engine, cid, {"receipts": ["PRN-2026-00001"], "charge": "60.00",
                             "bill": "BILL-2026-00001", "date": DAY})[1]
    assert out.data["number"] == "LC-2026-00001"
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "160.00")
    landed = read_landed(engine, cid, receipt="PRN-2026-00001")
    assert landed.data == {"count": 1}
    assert amount_rows(landed.amounts)[0] == ("share", "LC-2026-00001 | PRN-2026-00001 line 1", "60.00")
    check_ok(engine, cid)


def test_two_receipts_at_one_rate_share_a_group(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "1", "rate": "10.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "2", "rate": "10.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "9.00"}])
    card = propose(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "9.00",
                                 "bill": "BILL-2026-00001", "date": DAY})
    assert card.status == "card", card.text
    assert figures(card, "Widget (GR-2026-00001 line 1)") == ["1", "1", "3.00", "3.00", "0.00"]
    assert figures(card, "Widget (GR-2026-00002 line 1)") == ["2", "2", "6.00", "6.00", "0.00"]
    play(engine, cid, {"receipts": ["GR-2026-00001", "GR-2026-00002"], "charge": "9.00",
                       "bill": "BILL-2026-00001", "date": DAY})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("3", "39.00")
    check_ok(engine, cid)
