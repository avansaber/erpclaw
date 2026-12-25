"""Any number of freights on one delivery; a bill gives its amount only once; goods never join a cost group with
freight money in it; the undo is an exact mirror while the goods are still there.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from landed_cost_books import (TODAY, check_ok, company, head_of, landed_posting, play, propose, receive_gr, record_bill,
                               sell, setup_books)
from landed_cost_reversal_books import balance

GR1, GR2 = "GR-2026-00001", "GR-2026-00002"
BILL1, BILL2 = "BILL-2026-00001", "BILL-2026-00002"


def _undo(engine, cid, number: str):
    return play(engine, cid, {"landed_cost": number}, "reverse_landed_cost")[1]


def _refused(engine, cid, args: dict, contract: str = "add_landed_cost"):
    from erpclaw_core.common import Refusal

    with pytest.raises(Refusal) as caught:
        card = propose(engine, cid, args, contract)
        assert card.status != "card", card.text
    return caught.value


@pytest.mark.parametrize("method", ["fifo", "moving_average"])
def test_two_freights_on_one_delivery_and_the_small_undo_of_the_second(engine, method):
    cid = company(engine)
    setup_books(engine, cid, method=method)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "5.00"}])
    play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})
    play(engine, cid, {"receipts": [GR1], "charge": "5.00", "bill": BILL2})
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "35.00")
    assert balance(engine, cid, "6010") == "0.00"

    _undo(engine, cid, "LC-2026-00002")

    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "30.00")
    assert balance(engine, cid, "6010") == "5.00"
    play(engine, cid, {"receipts": [GR1], "charge": "5.00", "bill": BILL2})  # the bill is free again
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "35.00")
    invoice = sell(engine, cid, "Widget", "3", "9.00")[1].data["number"]

    refused = _refused(engine, cid, {"landed_cost": "LC-2026-00003"}, "reverse_landed_cost")

    assert refused.code == "landed_cost_stock_moved"
    assert str(refused) == (f"LC-2026-00003 can only be undone while its goods are still there. {invoice} took 3 "
                            f"of them after it. Cancel {invoice} first.")
    play(engine, cid, {"invoice": invoice}, "cancel_invoice")
    _undo(engine, cid, "LC-2026-00003")
    _undo(engine, cid, "LC-2026-00001")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "20.00")
    assert balance(engine, cid, "6010") == "15.00"
    play(engine, cid, {"delivery": GR1}, "reverse_goods_received")  # the undone freights stand in nobody's way
    play(engine, cid, {"bill": BILL1}, "cancel_bill")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("0", "0.00")
    check_ok(engine, cid)


def test_a_live_freight_is_named_when_the_delivery_is_undone(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})

    refused = _refused(engine, cid, {"delivery": GR1}, "reverse_goods_received")

    assert str(refused).endswith("Undo LC-2026-00001 first."), str(refused)


def test_one_bill_on_two_deliveries_gives_its_amount_once(engine):
    cid = company(engine)
    setup_books(engine, cid)
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    receive_gr(engine, cid, [{"item": "Gizmo", "quantity": "5", "rate": "4.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    play(engine, cid, {"receipts": [GR1], "charge": "7.00", "bill": BILL1})

    refused = _refused(engine, cid, {"receipts": [GR2], "charge": "5.00", "bill": BILL1})

    assert refused.code == "bill_freight_used"
    assert str(refused) == (f"{BILL1} has 10.00 of freight, and LC-2026-00001 already uses 7.00 of it. "
                            "3.00 is left.")
    play(engine, cid, {"receipts": [GR2], "charge": "3.00", "bill": BILL1})
    refused = _refused(engine, cid, {"receipts": [GR2], "charge": "1.00", "bill": BILL1})
    assert str(refused) == f"{BILL1} has 10.00 of freight, and LC-2026-00001, LC-2026-00002 already use all of it."
    assert balance(engine, cid, "6010") == "0.00"
    _undo(engine, cid, "LC-2026-00002")
    play(engine, cid, {"receipts": [GR2], "charge": "3.00", "bill": BILL1})  # free again after the undo
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", "27.00")
    assert head_of(engine, cid, "Gizmo", "Main Warehouse") == ("5", "23.00")
    assert balance(engine, cid, "6010") == "0.00"
    check_ok(engine, cid)


@pytest.mark.parametrize("bill, posted, too_much", [
    ({"currency": "MXN", "rate": "0.05", "lines": [{"account": "6010", "amount": "1000.00"}]}, "50.00", "1000.00"),
    ({"lines": [{"account": "6010", "amount": "120.00", "taxes": ["IN20"]}]}, "100.00", "120.00"),
    ({"currency": "EUR", "rate": "1.1", "lines": [{"account": "6010", "amount": "100.00"}]}, "110.00", "110.01"),
], ids=["other currency", "tax in the price", "other currency above one"])
def test_the_limit_is_what_the_bill_posted_in_the_books_currency(engine, bill, posted, too_much):
    cid = company(engine)
    setup_books(engine, cid)
    if "taxes" in bill["lines"][0]:
        play(engine, cid, {"name": "IN20", "kind": "purchase", "rate": "20", "price_included": True},
             "add_tax_rate")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "12.00"}])
    record_bill(engine, cid, bill["lines"], **{k: v for k, v in bill.items() if k != "lines"})
    assert balance(engine, cid, "6010") == posted

    refused = _refused(engine, cid, {"receipts": [GR1], "charge": too_much, "bill": BILL1})

    assert refused.code == "charge_not_on_bill"
    play(engine, cid, {"receipts": [GR1], "charge": posted, "bill": BILL1})
    assert balance(engine, cid, "6010") == "0.00"
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("10", f"{Decimal('120.00') + Decimal(posted):,}")
    check_ok(engine, cid)


def _move_line(engine, cid, bill: str, line: int, account: str) -> None:
    play(engine, cid, {"voucher": bill, "line": line, "account": account}, "recategorize_transaction")


def test_a_bill_line_moved_to_another_account_counts_where_it_is_now(engine):
    # The bill's line of 10.00 is moved from Freight In to Travel first: the freight finds it on Travel, so
    # Freight In never goes below nothing.
    cid = company(engine)
    setup_books(engine, cid)
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    _move_line(engine, cid, BILL1, 1, "6020")

    card = propose(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})

    assert card.status == "card", card.text
    play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})
    assert landed_posting(engine, cid, "LC-2026-00001") == [("1300", "debit", "10.00"), ("6020", "credit", "10.00")]
    assert balance(engine, cid, "6010") == "0.00"
    assert balance(engine, cid, "6020") == "0.00"
    check_ok(engine, cid)


def test_a_bill_line_cannot_move_while_a_live_freight_uses_the_bill(engine):
    # The freight first: the line stays on Freight In until the freight is undone.
    cid = company(engine)
    setup_books(engine, cid)
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})

    refused = _refused(engine, cid, {"voucher": BILL1, "line": 1, "account": "6020"}, "recategorize_transaction")

    assert refused.code == "held_by_freight"
    assert str(refused) == (f"LC-2026-00001 uses the freight of {BILL1}, so line 1 of it cannot be moved. "
                            "Undo LC-2026-00001 first, then move the line.")
    assert balance(engine, cid, "6010") == "0.00"
    _undo(engine, cid, "LC-2026-00001")
    _move_line(engine, cid, BILL1, 1, "6020")  # free again after the undo
    assert balance(engine, cid, "6010") == "0.00"
    assert balance(engine, cid, "6020") == "10.00"
    check_ok(engine, cid)


def test_the_move_of_a_bill_line_cannot_be_undone_while_a_live_freight_uses_the_bill(engine):
    # The line is moved to Travel, then the freight takes its 10.00 off Travel. Undoing the move then would put
    # Freight In up 10.00 and Travel down 10.00, so it waits until the freight is undone.
    cid = company(engine)
    setup_books(engine, cid)
    play(engine, cid, {"name": "Travel", "parent": "6000", "number": "6020"}, "add_account")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "10.00"}])
    move = play(engine, cid, {"voucher": BILL1, "line": 1, "account": "6020"},
                "recategorize_transaction")[1].data["number"]
    play(engine, cid, {"receipts": [GR1], "charge": "10.00", "bill": BILL1})

    refused = _refused(engine, cid, {"journal": move}, "reverse_journal")

    assert refused.code == "held_by_freight"
    assert str(refused) == (f"LC-2026-00001 uses the freight of {BILL1}, so {move}, which moved a line of it, "
                            f"cannot be undone. Undo LC-2026-00001 first, then undo {move}.")
    assert (balance(engine, cid, "6010"), balance(engine, cid, "6020")) == ("0.00", "0.00")
    _undo(engine, cid, "LC-2026-00001")
    assert (balance(engine, cid, "6010"), balance(engine, cid, "6020")) == ("0.00", "10.00")
    play(engine, cid, {"journal": move}, "reverse_journal")  # free again after the undo of the freight
    assert (balance(engine, cid, "6010"), balance(engine, cid, "6020")) == ("10.00", "0.00")
    check_ok(engine, cid)


def test_goods_never_join_a_cost_group_with_freight_money(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    record_bill(engine, cid, [{"account": "6010", "amount": "5.00"}])
    play(engine, cid, {"receipts": [GR1], "charge": "5.00", "bill": BILL1})
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.50"}], day=TODAY)  # the group's price
    _undo(engine, cid, "LC-2026-00001")
    cost_before = balance(engine, cid, "5100")

    sell(engine, cid, "Widget", "5", "9.00")

    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("15", "35.00")
    assert Decimal(balance(engine, cid, "5100")) - Decimal(cost_before) == Decimal("10.00")
    check_ok(engine, cid)


def test_two_deliveries_at_one_price_in_one_cost_group_and_a_sale(engine):
    cid = company(engine)
    setup_books(engine, cid, method="fifo")
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])
    receive_gr(engine, cid, [{"item": "Widget", "quantity": "10", "rate": "2.00"}])  # joins: no freight yet
    sell(engine, cid, "Widget", "5", "9.00")  # the oldest units: five of the first delivery
    record_bill(engine, cid, [{"account": "6010", "amount": "4.00"}])
    cost_before = balance(engine, cid, "5100")

    play(engine, cid, {"receipts": [GR1], "charge": "4.00", "bill": BILL1})

    assert landed_posting(engine, cid, "LC-2026-00001") == [
        ("1300", "debit", "2.00"), ("5100", "debit", "2.00"), ("6010", "credit", "4.00")]
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("15", "32.00")
    assert Decimal(balance(engine, cid, "5100")) - Decimal(cost_before) == Decimal("2.00")
    sell(engine, cid, "Widget", "15", "9.00")
    assert head_of(engine, cid, "Widget", "Main Warehouse") == ("0", "0.00")
    check_ok(engine, cid)
