"""Every bill path recomputes the status of the orders it touches.

A bill recorded and submitted at once, a draft bill submitted later, a
bill's cancel, a supplier credit and a cover each leave the order in the
status its rows give: a draft counts as nothing billed, a fully billed
order is closed, and a cancel or a credit steps it back.

The worked order: 10 Circuit Boards at 30.00 from Elm Bearing Foundry,
all 10 received, so the order stands at received before any bill.
"""
from __future__ import annotations

from bill_status_books import BOARD, CITY, ELM, EXPENSE, FREIGHT, desk  # noqa: F401


def _received_order(desk) -> str:
    order = desk.order(ELM, [{"item": BOARD, "quantity": "10", "rate": "30.00"}])
    assert desk.status(order) == "submitted"
    desk.receive(order, BOARD, "10")
    assert desk.status(order) == "received"
    return order


def test_a_draft_submitted_to_the_full_order_closes_it(desk):
    order = _received_order(desk)
    draft = desk.goods_bill(order, "10", submit=False)
    assert desk.bill_status(draft) == "draft"
    assert desk.status(order) == "received"
    desk.submit(draft)
    assert desk.bill_status(draft) == "submitted"
    assert desk.status(order) == "closed"


def test_a_draft_submitted_for_part_of_the_order_bills_it_partly(desk):
    order = _received_order(desk)
    draft = desk.goods_bill(order, "4", submit=False)
    assert desk.status(order) == "received"
    desk.submit(draft)
    assert desk.status(order) == "partly_billed"


def test_a_second_draft_submitted_for_the_rest_closes_the_order(desk):
    order = _received_order(desk)
    first = desk.goods_bill(order, "6")
    assert desk.status(order) == "partly_billed"
    rest = desk.goods_bill(order, "4", submit=False)
    assert desk.status(order) == "partly_billed"
    desk.submit(rest)
    assert desk.status(order) == "closed"
    assert desk.bill_status(first) == "submitted"


def test_a_bill_recorded_and_submitted_at_once_closes_the_order(desk):
    order = _received_order(desk)
    desk.goods_bill(order, "10")
    assert desk.status(order) == "closed"


def test_cancelling_the_submitted_draft_steps_the_order_back(desk):
    order = _received_order(desk)
    draft = desk.goods_bill(order, "10", submit=False)
    desk.submit(draft)
    assert desk.status(order) == "closed"
    desk.cancel(draft)
    assert desk.bill_status(draft) == "cancelled"
    assert desk.status(order) == "received"


def test_cancelling_one_of_two_bills_leaves_the_order_partly_billed(desk):
    order = _received_order(desk)
    first = desk.goods_bill(order, "6")
    second = desk.goods_bill(order, "4")
    assert desk.status(order) == "closed"
    desk.cancel(second)
    assert desk.status(order) == "partly_billed"
    assert desk.bill_status(first) == "submitted"


def test_a_supplier_credit_steps_a_closed_order_back_to_partly_billed(desk):
    order = _received_order(desk)
    bill = desk.goods_bill(order, "10")
    assert desk.status(order) == "closed"
    desk.credit(bill, "2")
    assert desk.status(order) == "partly_billed"


def test_a_supplier_credit_on_a_submitted_draft_steps_the_order_back(desk):
    order = _received_order(desk)
    draft = desk.goods_bill(order, "10", submit=False)
    desk.submit(draft)
    assert desk.status(order) == "closed"
    desk.credit(draft, "10")
    assert desk.status(order) == "received"


def test_a_cover_to_the_full_service_order_closes_it(desk):
    order = desk.order(CITY, [{"item": FREIGHT, "quantity": "10", "rate": "28.00", "account": EXPENSE}])
    assert desk.status(order) == "submitted"
    bill = desk.post("record_bill", {"supplier": CITY, "lines": [
        {"account": EXPENSE, "amount": "280.00"}]})["data"]["number"]
    assert desk.status(order) == "submitted"
    desk.post("cover_bill_with_order", {"bill": bill, "order": order, "lines": [
        {"bill_line": 1, "item": FREIGHT, "quantity": "10", "rate": "28.00"}]})
    assert desk.status(order) == "closed"


def test_deleting_a_draft_leaves_the_order_as_it_was(desk):
    order = _received_order(desk)
    draft = desk.goods_bill(order, "10", submit=False)
    desk.post("delete_draft_bill", {"bill": draft})
    assert desk.status(order) == "received"
