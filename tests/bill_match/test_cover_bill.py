"""Covering a posted service bill with its order: every refusal with its figures, the cover,
and what the cover stores.

Orders go through the order card's own commit and bills through the real card path; the
cover itself goes through the new contract's preview and commit. The books hold a service
order of 10 Freight at 28.00 with its 280.00 bill, and a stock order with its own bill.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import check_answer, moves_money
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import order_reads, progress
from erpclaw_purchases import order_tables as ot

from match_cover_setup import (ACCOUNT, BOARD, CITY, DAY, FREIGHT, SUPPLIER, WIRE, add_item,
                               add_supplier, bill_lines, cancel_bill, card_rows, context, cover_bill,
                               plain_bill, preview_cover, record_bill, row_figures, service_order,
                               stock_order)


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY.isoformat())


def _cover(bill: str, order: str, bill_line: int, item: str, quantity: str, rate: str) -> dict:
    return {"bill": bill, "order": order,
            "lines": [{"bill_line": bill_line, "item": item, "quantity": quantity, "rate": rate}]}


def _made(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        add_item(ctx, FREIGHT)
        order = service_order(ctx)
    number = plain_bill(engine, CITY, "280.00")
    return order["number"], number


def test_amount_differs_names_both_figures(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 1, FREIGHT, "10", "29.00"))
        assert exc.value.code == "cover_amount_differs"
        assert exc.value.message == ("10 x 29.00 = 290.00, but the bill line is 280.00.")


def test_quantity_above_ordered_is_refused_with_the_tolerance_figures(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 1, FREIGHT, "14", "20.00"))
        assert exc.value.code == "bill_outside_tolerance"
        assert exc.value.data.get("next_action") == "set_match_tolerances"
        for figure in ("10", "0", "0", "10"):
            assert figure in exc.value.message
        assert exc.value.message == (
            f"{FREIGHT} on {order_number}: ordered 10, received 10, billed 0; "
            "this bill 14, at most 10 may be billed. "
            "Receive the rest first, or widen the tolerance.")


def test_rate_above_order_rate_is_refused_with_the_price_figures(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 1, FREIGHT, "8", "35.00"))
        assert exc.value.code == "bill_outside_tolerance"
        assert exc.value.data.get("next_action") == "set_match_tolerances"
        for figure in ("28.00", "35.00", "28.00"):
            assert figure in exc.value.message


def test_stock_line_is_refused_with_the_record_bill_next_step(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        order = stock_order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        order_number = order["number"]
    number = plain_bill(engine, SUPPLIER, "72.00")
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 1, WIRE, "4", "18.00"))
        assert exc.value.code == "cover_stock_line"
        assert exc.value.data.get("next_action") == "record_bill"
        assert exc.value.message == (f"{order_number} line 1 is goods kept in stock; "
                                     "record the bill against the order instead.")


def _ledger_2300(ctx):
    account = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == "2300")).scalar_one()
    return ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.account_id == account)).all()


def test_cover_attaches_the_line_posts_nothing_and_closes_the_order(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        card = preview_cover(ctx, _cover(number, order_number, 1, FREIGHT, "10", "28.00")).card
        assert card.title == "Cover a bill with an order"
        rows = card_rows(card)
        assert rows["Bill"] == number
        assert rows["Order"] == order_number
        assert rows[FREIGHT] == "28.00, 280.00"
        assert rows["Total"] == "280.00 USD"
        assert rows["Match"] == "within the tolerance: billed 10 of 10 ordered"
        assert row_figures(card) == {FREIGHT: ["28.00", "280.00"], "Total": ["280.00"]}
        assert card.books == ["No posting: the bill already posted."]
        out = cover_bill(ctx, _cover(number, order_number, 1, FREIGHT, "10", "28.00"))
        assert out.data == {"number": number}
        assert out.amounts == []
        [stored] = bill_lines(ctx, number)
        assert stored["quantity"] == Decimal("10") and stored["rate"] == Decimal("28.00")
        assert stored["amount"] == Decimal("280.00")
        assert stored["receipt_line_id"] is None and stored["cleared"] is None
        order = dict(ctx.conn.execute(select(ot.purchase_order).where(
            ot.purchase_order.c.company_id == ctx.company_id,
            ot.purchase_order.c.number == order_number)).mappings().one())
        assert progress.recompute_status(ctx, order) == "closed"
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["billed"], entry["billed_value"]) == (Decimal("10"), Decimal("280.00"))
        assert entry["rest"] == Decimal("0")
        assert _ledger_2300(ctx) == []


def test_covered_line_keeps_its_expense_account_for_the_later_credit(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        cover_bill(ctx, _cover(number, order_number, 1, FREIGHT, "10", "28.00"))
        [stored] = bill_lines(ctx, number)
        account = dict(ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == stored["account_id"])).mappings().one())
        assert (account["number"], account["name"]) == ("6200", ACCOUNT)
        assert stored["item_id"] is not None and stored["order_line_id"] is not None


def test_second_cover_of_one_line_is_refused(engine):
    order_number, number = _made(engine)
    args = _cover(number, order_number, 1, FREIGHT, "10", "28.00")
    with engine.begin() as conn:
        cover_bill(context(conn), args)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, args)
        assert exc.value.code == "bill_line_covered"
        with pytest.raises(Refusal) as exc:
            cover_bill(ctx, args)
        assert exc.value.code == "bill_line_covered"


def test_naming_one_bill_line_twice_is_refused(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, {"bill": number, "order": order_number,
                                "lines": [{"bill_line": 1, "item": FREIGHT, "quantity": "5",
                                           "rate": "56.00"},
                                          {"bill_line": 1, "item": FREIGHT, "quantity": "5",
                                           "rate": "56.00"}]})
        assert exc.value.code == "bill_line_covered"


def test_bill_of_another_supplier_is_refused(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        other = stock_order(ctx)["number"]
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, {"bill": number, "order": other,
                                "lines": [{"bill_line": 1, "item": FREIGHT, "quantity": "10",
                                           "rate": "28.00"}]})
        assert exc.value.code == "order_other_supplier"


def test_draft_and_cancelled_bills_cannot_be_covered(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, CITY)
        add_item(ctx, FREIGHT)
        order_number = service_order(ctx)["number"]
    draft = record_bill(engine, {"supplier": CITY, "date": DAY.isoformat(),
                                 "lines": [{"account": ACCOUNT, "amount": "280.00"}],
                                 "submit": False}).data["number"]
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(draft, order_number, 1, FREIGHT, "10", "28.00"))
        assert exc.value.code == "bill_not_open"
    gone = plain_bill(engine, CITY, "280.00")
    cancel_bill(engine, gone)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(gone, order_number, 1, FREIGHT, "10", "28.00"))
        assert exc.value.code == "bill_not_open"


def test_unknown_bill_line_and_unknown_item(engine):
    order_number, number = _made(engine)
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 2, FREIGHT, "10", "28.00"))
        assert exc.value.code == "bill_line_unknown"
        with pytest.raises(Refusal) as exc:
            preview_cover(ctx, _cover(number, order_number, 1, BOARD, "10", "28.00"))
        assert exc.value.code == "item_not_on_order"


def test_card_path_covers_and_reads_back_by_operation_key(engine):
    load_plugins()
    contract = REGISTRY.contracts["cover_bill_with_order"]
    assert moves_money(contract) is False
    assert contract.amounts == ()
    order_number, number = _made(engine)
    args = _cover(number, order_number, 1, FREIGHT, "10", "28.00")
    card = approvals.propose(engine, contract, args)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert out.data == {"number": number}
    with engine.connect() as conn:
        ctx = context(conn)
        back = contract.find_by_operation_key(ctx, card.operation_key)
        assert back is not None and back.data == {"number": number}
        assert back.text == out.text


def test_covered_order_reads_closed_with_full_billed_value(engine):
    load_plugins()
    order_number, number = _made(engine)
    with engine.begin() as conn:
        cover_bill(context(conn), _cover(number, order_number, 1, FREIGHT, "10", "28.00"))
    with engine.begin() as conn:
        ctx = context(conn)
        result = order_reads.get_purchase_order(
            ctx, order_reads.GetPurchaseOrder.model_validate({"order": order_number}))
        assert result.data["status"] == "closed"
        crossed = check_answer(order_reads.GET_PURCHASE_ORDER, result)
        by_what = {a["what"]: a for a in crossed}
        assert by_what["billed_value"]["value"] == "280.00"
