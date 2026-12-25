"""A check of the move that fails on an account which deliveries and bills entered by hand hold says so."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx
from movein_flow import (BALANCES_MAP_LOWER, START, _account_ids, move_books, record_balances, verify)

assert move_books is not None  # the shared books fixture

TB_CSV = """account,debit,credit
6100,318.75,
"""
SAID = ("Deliveries and bills that you entered by hand are not part of the move, so they are not counted "
        "here: 318.75 on 6100.")


def _hand_bill(eng):
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        ledger.post(ctx, START, "supplier_bill", "HAND-BILL-1", [
            ledger.Line(ids["6100"], debit=Decimal("318.75")),
            ledger.Line(ids["1100"], credit=Decimal("318.75"))], memo="A bill entered by hand")


def test_a_bill_by_hand_on_an_account_is_named_with_its_account_and_amount(move_books):
    eng, owner = move_books
    record_balances(eng, "balances-tb.csv", TB_CSV, [("6100", "318.75", None, "check")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="318.75", credit="0.00", plug="0.00")
    _hand_bill(eng)
    read = verify(eng, owner)
    assert read["data"]["matches"] is False
    assert SAID in read["text"]
    assert read["data"]["by_hand"] == [{"account": "6100", "amount": "318.75"}]
    assert {"what": "by_hand", "of": "6100", "value": "318.75", "currency": "USD"} in read["amounts"]
    assert "agree" not in read["text"].lower()
    assert "equals the source" not in read["text"]


def test_a_move_with_no_hand_entry_says_nothing_of_them(move_books):
    eng, owner = move_books
    record_balances(eng, "balances-tb.csv", TB_CSV, [("6100", "318.75", None, "check")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="318.75", credit="0.00", plug="0.00")
    read = verify(eng, owner)
    assert "entered by hand" not in read["text"]
    assert "by_hand" not in read["data"]


def test_a_delivery_by_hand_is_named_on_the_stock_account(move_books):
    """record_goods_received posts under its own kind, paid now from a bank account."""
    eng, owner = move_books
    record_balances(eng, "balances-tb.csv", "account,debit,credit\n1300,60.00,\n", [("1300", "60.00", None, "check")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="60.00", credit="0.00", plug="0.00")
    for action, fields in [("add_supplier", {"name": "Initech Supply"}),
                           ("add_item", {"name": "Bench Vise", "price": "45.00", "unit": "each", "kind": "stock",
                                         "valuation_method": "fifo"}),
                           ("record_goods_received", {
                               "supplier": "Initech Supply", "settlement": "paid_now", "paid_from": "1100",
                               "lines": [{"item": "Bench Vise", "quantity": "2", "rate": "30.00"}]})]:
        card = door.act(eng, action, fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
    read = verify(eng, owner)
    assert read["data"]["matches"] is False
    assert ("Deliveries and bills that you entered by hand are not part of the move, so they are not counted "
            "here: 60.00 on 1300.") in read["text"]
    assert read["data"]["by_hand"] == [{"account": "1300", "amount": "60.00"}]
    assert {"what": "by_hand", "of": "1300", "value": "60.00", "currency": "USD"} in read["amounts"]


def test_a_delivery_by_hand_that_was_undone_does_not_hide_the_bill_beside_it(move_books):
    """The undo of a delivery is counted with it: 50.00 and its undo leave nothing, so only the bill is named."""
    eng, owner = move_books
    record_balances(eng, "balances-tb.csv", TB_CSV, [("6100", "318.75", None, "check")],
                    owner["name"], column_map=BALANCES_MAP_LOWER, debit="318.75", credit="0.00", plug="0.00")
    ids = _account_ids(eng)
    with eng.begin() as conn:
        ctx = company_ctx(conn)
        for kind, debit, credit in [("stock_goods_received", "6100", "1100"),
                                    ("stock_goods_received:reversal", "1100", "6100")]:
            ledger.post(ctx, START, kind, f"HAND-{kind}", [
                ledger.Line(ids[debit], debit=Decimal("50.00")),
                ledger.Line(ids[credit], credit=Decimal("50.00"))], memo="By hand")
    _hand_bill(eng)
    read = verify(eng, owner)
    assert SAID in read["text"]
    assert read["data"]["by_hand"] == [{"account": "6100", "amount": "318.75"}]
