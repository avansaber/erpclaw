"""The order's progress and status: computed from planted receipt, return, bill and
credit rows, over every case of the status rule, the back cases included."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

pytest.importorskip("erpclaw_purchases.order_tables", reason="needs the purchase order tables")
pytest.importorskip("erpclaw_core.items", reason="needs the item use check")
pytest.importorskip("erpclaw_core.declarations", reason="needs the declaration models")

from erpclaw_core import contracts as _contracts

if not hasattr(_contracts, "ApprovalNeeds") or not hasattr(_contracts.Preview, "needs"):
    pytest.skip("needs the approval declaration", allow_module_level=True)

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id, now
from erpclaw_purchases import progress
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases.tables import purchase_bill, purchase_bill_line

from order_helpers import (ACCOUNT, BOARD, DELIVERY, SUPPLIER, WIRE, add_item, add_supplier, commit, context,
                           make_stock)

DAY = date(2026, 10, 26)


def _order(ctx, **over):
    args = {"supplier": SUPPLIER, "delivery_date": DELIVERY,
            "lines": [{"item": BOARD, "quantity": "10", "rate": "30.00"}]}
    args.update(over)
    out = commit(ctx, args, f"key-{now().microsecond}-{new_id()[:8]}")
    return dict(ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id,
        ot.purchase_order.c.number == out.data["number"])).mappings().one())


def _lines(ctx, order):
    return progress.order_lines(ctx, order["id"])


def _receipt(ctx, order, number, accepted, rate="30.00", rejected="0", line_no=1):
    rid = new_id()
    ctx.conn.execute(ot.purchase_receipt.insert().values(
        id=rid, company_id=ctx.company_id, number=number, order_id=order["id"],
        supplier_id=order["supplier_id"], receipt_date=DAY, currency="USD",
        total=Decimal(accepted) * Decimal(rate), status="open", created_at=now()))
    rlid = new_id()
    ctx.conn.execute(ot.purchase_receipt_line.insert().values(
        id=rlid, company_id=ctx.company_id, receipt_id=rid,
        order_line_id=_lines(ctx, order)[line_no - 1]["id"], currency="USD", line_no=line_no,
        received=Decimal(accepted) + Decimal(rejected), rejected=Decimal(rejected),
        accepted=Decimal(accepted), rate=Decimal(rate), amount=Decimal(accepted) * Decimal(rate)))
    return rid, rlid


def _cancel_receipt(ctx, receipt_id):
    ctx.conn.execute(ot.purchase_receipt.update().where(
        ot.purchase_receipt.c.id == receipt_id).values(
        status="cancelled", cancel_operation_key=new_id()))


def _return(ctx, order, receipt_id, rline_id, number, quantity, rate="30.00"):
    rid = new_id()
    ctx.conn.execute(ot.purchase_return.insert().values(
        id=rid, company_id=ctx.company_id, number=number, receipt_id=receipt_id,
        supplier_id=order["supplier_id"], return_date=DAY, currency="USD",
        total=Decimal(quantity) * Decimal(rate), created_at=now()))
    ctx.conn.execute(ot.purchase_return_line.insert().values(
        id=new_id(), company_id=ctx.company_id, return_id=rid, receipt_line_id=rline_id,
        currency="USD", line_no=1, quantity=Decimal(quantity),
        value=Decimal(quantity) * Decimal(rate), cost=Decimal(quantity) * Decimal(rate),
        stock_entry_id=new_id()))


def _account_id(ctx):
    return ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == "6200")).scalar_one()


def _bill(ctx, order, number, lines, status="submitted", rline=None):
    """A bill with goods lines: each (order line number, quantity, rate, cleared).

    Planted as a draft with its lines, then submitted: the bill's own rule.
    With `rline`, every line bills that receipt line."""
    bid = new_id()
    total = sum(Decimal(q) * Decimal(r) for _, q, r, _ in lines)
    ctx.conn.execute(purchase_bill.insert().values(
        id=bid, company_id=ctx.company_id, number=number, supplier_id=order["supplier_id"],
        bill_date=DAY, due_date=date(2026, 11, 25), currency="USD", total=total, status="draft",
        created_at=now(), functional_currency="USD", functional_total=total))
    olines = _lines(ctx, order)
    for n, (line_no, qty, rate, cleared) in enumerate(lines, 1):
        ctx.conn.execute(purchase_bill_line.insert().values(
            id=new_id(), company_id=ctx.company_id, bill_id=bid, currency="USD",
            account_id=_account_id(ctx), amount=Decimal(qty) * Decimal(rate), line_no=n,
            item_id=olines[line_no - 1]["item_id"], order_line_id=olines[line_no - 1]["id"],
            receipt_line_id=rline, quantity=Decimal(qty), rate=Decimal(rate), cleared=cleared))
    if status != "draft":
        assert status == "submitted"
        ctx.conn.execute(purchase_bill.update().where(
            purchase_bill.c.id == bid).values(status="submitted"))
    return bid


def _credit(ctx, order, bill_id, number, bill_line_n, quantity, rate="30.00", clearing=None):
    cid = new_id()
    ctx.conn.execute(ot.supplier_credit.insert().values(
        id=cid, company_id=ctx.company_id, number=number, bill_id=bill_id,
        supplier_id=order["supplier_id"], credit_date=DAY, currency="USD",
        total=Decimal(quantity) * Decimal(rate), created_at=now()))
    blines = [dict(r) for r in ctx.conn.execute(select(purchase_bill_line).where(
        purchase_bill_line.c.company_id == ctx.company_id,
        purchase_bill_line.c.bill_id == bill_id).order_by(purchase_bill_line.c.line_no)).mappings()]
    ctx.conn.execute(ot.supplier_credit_line.insert().values(
        id=new_id(), company_id=ctx.company_id, credit_id=cid,
        bill_line_id=blines[bill_line_n - 1]["id"], currency="USD", line_no=1,
        quantity=Decimal(quantity), amount=Decimal(quantity) * Decimal(rate), clearing=clearing))


def test_fresh_order_progress_is_ordered_only(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        [entry] = progress.line_progress(ctx, order["id"])
        assert entry["ordered"] == Decimal("10")
        assert (entry["received"], entry["rejected"], entry["returned"]) == (Decimal(0),) * 3
        assert (entry["billed"], entry["credited"]) == (Decimal(0), Decimal(0))
        assert (entry["still_due"], entry["to_bill"]) == (Decimal("10"), Decimal(0))
        assert (entry["received_value"], entry["billed_value"], entry["credited_value"]) == (Decimal(0),) * 3
        assert (entry["cleared"], entry["rest"], entry["line_total"]) == (
            Decimal("0"), Decimal("0"), Decimal("300.00"))
        figures = progress.order_figures(ctx, order)
        assert (figures["total"], figures["open_value"]) == (Decimal("300.00"), Decimal("300.00"))
        assert progress.recompute_status(ctx, order) == "submitted"


def test_part_receipt_moves_to_partly_received(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _receipt(ctx, order, "PRN-2026-00001", "6")
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["received"], entry["still_due"], entry["to_bill"]) == (
            Decimal("6"), Decimal("4"), Decimal("6"))
        assert (entry["received_value"], entry["rest"]) == (Decimal("180.00"), Decimal("180.00"))
        assert progress.recompute_status(ctx, order) == "partly_received"
        assert progress.lock_order(ctx, order["id"])["status"] == "partly_received"


def test_full_receipt_then_part_bill_is_partly_billed(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _receipt(ctx, order, "PRN-2026-00001", "6")
        _receipt(ctx, order, "PRN-2026-00002", "4")
        assert progress.recompute_status(ctx, order) == "received"
        _bill(ctx, order, "BILL-2026-00001", [(1, "6", "30.00", Decimal("180.00"))])
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["billed"], entry["billed_value"]) == (Decimal("6"), Decimal("180.00"))
        assert (entry["cleared"], entry["rest"]) == (Decimal("180.00"), Decimal("120.00"))
        assert progress.recompute_status(ctx, order) == "partly_billed"


def test_full_bill_closes_the_order(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _receipt(ctx, order, "PRN-2026-00001", "10")
        _bill(ctx, order, "BILL-2026-00001", [(1, "10", "30.00", Decimal("300.00"))])
        assert progress.recompute_status(ctx, order) == "closed"
        figures = progress.order_figures(ctx, order)
        assert (figures["billed_value"], figures["open_value"]) == (Decimal("300.00"), Decimal("0.00"))


def test_draft_bills_bill_nothing(engine):
    """Only submitted bills count as billed: a draft's goods lines bill nothing."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _receipt(ctx, order, "PRN-2026-00001", "10")
        _bill(ctx, order, "BILL-2026-00001", [(1, "10", "30.00", None)], status="draft")
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["billed"], entry["billed_value"]) == (Decimal("0"), Decimal("0"))
        assert progress.recompute_status(ctx, order) == "received"


def test_return_before_bill_steps_received_back(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        rid, rlid = _receipt(ctx, order, "PRN-2026-00001", "10")
        assert progress.recompute_status(ctx, order) == "received"
        _return(ctx, order, rid, rlid, "RTN-2026-00001", "2")
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["received"], entry["returned"], entry["still_due"]) == (
            Decimal("8"), Decimal("2"), Decimal("2"))
        assert (entry["received_value"], entry["rest"]) == (Decimal("240.00"), Decimal("240.00"))
        assert progress.recompute_status(ctx, order) == "partly_received"


def test_bill_above_price_return_and_credit_keep_gross_billed_value(engine):
    """10 boards at 30, received and billed at 33; 2 back with a credit of 66:
    billed reads 330.00 gross, the order steps back to partly received."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        rid, rlid = _receipt(ctx, order, "PRN-2026-00001", "10")
        bid = _bill(ctx, order, "BILL-2026-00001", [(1, "10", "33.00", Decimal("300.00"))])
        assert progress.recompute_status(ctx, order) == "closed"
        _return(ctx, order, rid, rlid, "RTN-2026-00001", "2")
        _credit(ctx, order, bid, "PCN-2026-00001", 1, "2", "33.00", Decimal("60.00"))
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["billed"], entry["credited"]) == (Decimal("8"), Decimal("2"))
        assert (entry["billed_value"], entry["credited_value"]) == (Decimal("330.00"), Decimal("66.00"))
        assert (entry["cleared"], entry["received_value"], entry["rest"]) == (
            Decimal("240.00"), Decimal("240.00"), Decimal("0.00"))
        assert progress.recompute_status(ctx, order) == "partly_received"


def test_rest_can_go_negative(engine):
    """Billed 7 at 30 and cleared 210, then 1 back: 180 received less 210 cleared."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        rid, rlid = _receipt(ctx, order, "PRN-2026-00001", "7")
        _bill(ctx, order, "BILL-2026-00001", [(1, "7", "30.00", Decimal("210.00"))])
        _return(ctx, order, rid, rlid, "RTN-2026-00001", "1")
        [entry] = progress.line_progress(ctx, order["id"])
        assert entry["rest"] == Decimal("-30.00")


def test_rejected_units_stay_out_of_received(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _receipt(ctx, order, "PRN-2026-00001", "6", rejected="2")
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["received"], entry["rejected"], entry["still_due"]) == (
            Decimal("6"), Decimal("2"), Decimal("4"))
        assert progress.recompute_status(ctx, order) == "partly_received"


def test_cancelled_receipt_counts_nothing_and_steps_back(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        rid, _ = _receipt(ctx, order, "PRN-2026-00001", "6")
        assert progress.recompute_status(ctx, order) == "partly_received"
        _cancel_receipt(ctx, rid)
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["received"], entry["received_value"]) == (Decimal("0"), Decimal("0"))
        assert progress.recompute_status(ctx, order) == "submitted"


def test_service_order_full_flow(engine):
    """A service line has no receipt leg: nothing billed is the base, a full
    bill closes, a part bill is partly billed."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_item(ctx, "Freight", "60.00")
        order = _order(ctx, lines=[{"item": "Freight", "quantity": "2", "rate": "60.00",
                                         "account": ACCOUNT}])
        [entry] = progress.line_progress(ctx, order["id"])
        assert (entry["received"], entry["rest"]) == (Decimal("0"), Decimal("0"))
        assert entry["to_bill"] == Decimal("2")
        assert progress.recompute_status(ctx, order) == "submitted"
        _bill(ctx, order, "BILL-2026-00001", [(1, "1", "60.00", None)])
        assert progress.recompute_status(ctx, progress.lock_order(ctx, order["id"])) == "partly_billed"
        _bill(ctx, order, "BILL-2026-00002", [(1, "1", "60.00", None)])
        assert progress.recompute_status(ctx, progress.lock_order(ctx, order["id"])) == "closed"


def test_sent_and_confirmed_are_the_base(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(sent_at=date(2026, 10, 27)))
        assert progress.recompute_status(ctx, progress.lock_order(ctx, order["id"])) == "sent"
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(
            confirmed_at=date(2026, 10, 28), confirmation_no="C-1"))
        assert progress.recompute_status(ctx, progress.lock_order(ctx, order["id"])) == "confirmed"


def test_cancelled_and_card_closed_orders_stay(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        gone = _order(ctx)
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == gone["id"]).values(
            status="cancelled", cancelled_at=date(2026, 10, 27)))
        assert progress.recompute_status(ctx, progress.lock_order(ctx, gone["id"])) == "cancelled"
        shut = _order(ctx)
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == shut["id"]).values(
            status="received", closed_at=date(2026, 10, 27)))
        assert progress.recompute_status(ctx, progress.lock_order(ctx, shut["id"])) == "received"


def test_recompute_writes_only_when_the_status_changes(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        assert progress.recompute_status(ctx, order) == "submitted"
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(status="received"))
        wrong = progress.lock_order(ctx, order["id"])
        assert progress.recompute_status(ctx, wrong) == "submitted"
        assert progress.lock_order(ctx, order["id"])["status"] == "submitted"


def test_open_value_is_total_less_billed_plus_credited(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, WIRE)
        order = _order(ctx, lines=[{"item": WIRE, "quantity": "4", "rate": "18.00"}])
        _receipt(ctx, order, "PRN-2026-00001", "4")
        bid = _bill(ctx, order, "BILL-2026-00001", [(1, "2", "18.00", Decimal("36.00"))])
        figures = progress.order_figures(ctx, order)
        assert (figures["total"], figures["billed_value"], figures["open_value"]) == (
            Decimal("72.00"), Decimal("36.00"), Decimal("36.00"))
        _credit(ctx, order, bid, "PCN-2026-00001", 1, "1", "18.00", Decimal("18.00"))
        figures = progress.order_figures(ctx, order)
        assert figures["open_value"] == Decimal("54.00")


def test_net_rate_is_amount_over_quantity_to_four_places():
    assert progress.net_rate({"amount": Decimal("300.00"), "quantity": Decimal("10")}) == Decimal("30")
    assert progress.net_rate({"amount": Decimal("270.00"), "quantity": Decimal("10")}) == Decimal("27")
    assert progress.net_rate({"amount": Decimal("10.00"), "quantity": Decimal("3")}) == Decimal("3.3333")
    assert format(
        progress.net_rate({"amount": Decimal("300.00"), "quantity": Decimal("10")}), "f") == "30.0000"


def test_net_rate_of_a_stored_line(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        [line] = progress.order_lines(ctx, order["id"])
        assert format(progress.net_rate(line), "f") == "30.0000"


def test_receipt_line_totals_net_returns_and_bills(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        rid, rlid = _receipt(ctx, order, "PRN-2026-00001", "10")
        totals = progress.receipt_line_totals(ctx, rlid)
        assert totals == {"accepted": Decimal("10"), "returned": Decimal("0"), "billed": Decimal("0"),
                          "rest": Decimal("10"), "rate": Decimal("30.0000"), "value": Decimal("300.00")}
        _return(ctx, order, rid, rlid, "RTN-2026-00001", "2")
        _bill(ctx, order, "BILL-2026-00001", [(1, "6", "30.00", Decimal("180.00"))], rline=rlid)
        totals = progress.receipt_line_totals(ctx, rlid)
        assert (totals["accepted"], totals["returned"], totals["billed"], totals["rest"]) == (
            Decimal("10"), Decimal("2"), Decimal("6"), Decimal("2"))
        assert (totals["rate"], totals["value"]) == (Decimal("30.0000"), Decimal("300.00"))


def test_receipt_line_totals_count_a_draft_bill(engine):
    """A draft's goods lines bill its receipt line, as a submitted bill's do."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _, rlid = _receipt(ctx, order, "PRN-2026-00001", "10")
        _bill(ctx, order, "BILL-2026-00001", [(1, "4", "30.00", None)], status="draft", rline=rlid)
        totals = progress.receipt_line_totals(ctx, rlid)
        assert (totals["billed"], totals["rest"]) == (Decimal("4"), Decimal("6"))


def test_receipt_line_totals_rate_falls_back_to_the_order_line(engine):
    """Nothing accepted: the rate is the order line's net rate, not the receipt's."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        _, rlid = _receipt(ctx, order, "PRN-2026-00001", "0", rejected="2")
        totals = progress.receipt_line_totals(ctx, rlid)
        assert totals == {"accepted": Decimal("0"), "returned": Decimal("0"), "billed": Decimal("0"),
                          "rest": Decimal("0"), "rate": Decimal("30.0000"), "value": Decimal("0.00")}


def test_receipt_line_totals_of_a_missing_line_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            progress.receipt_line_totals(ctx, new_id())
        assert caught.value.code == "receipt_unknown"


def test_find_order_by_number_and_short_form(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        order = _order(ctx)
        assert progress.find_order(ctx, "PO-2026-00001")["id"] == order["id"]
        assert progress.find_order(ctx, "po-2026-00001")["id"] == order["id"]
        assert progress.find_order(ctx, "1")["id"] == order["id"]
        with pytest.raises(Refusal) as caught:
            progress.find_order(ctx, "PO-2026-00009")
        assert caught.value.code == "order_unknown"
        assert "PO-2026-00001" in caught.value.message


def test_find_order_with_no_orders_has_no_choices(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            progress.find_order(ctx, "PO-2026-00001")
        assert (caught.value.code, caught.value.options) == ("order_unknown", [])


def test_lock_order_missing_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            progress.lock_order(ctx, new_id())
        assert caught.value.code == "order_unknown"


def test_line_of_single_ambiguous_and_numbered(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        make_stock(ctx, WIRE)
        order = _order(ctx, lines=[{"item": BOARD, "quantity": "6", "rate": "30.00"},
                                   {"item": WIRE, "quantity": "4", "rate": "28.00"},
                                   {"item": BOARD, "quantity": "2", "rate": "30.00"}])
        assert progress.line_of(ctx, order, WIRE)["line_no"] == 2
        with pytest.raises(Refusal) as caught:
            progress.line_of(ctx, order, BOARD)
        assert caught.value.code == "line_ambiguous"
        assert [c["ref"] for c in caught.value.data["choices"]] == [1, 3]
        assert progress.line_of(ctx, order, BOARD, line=3)["quantity"] == Decimal("2")
        with pytest.raises(Refusal) as caught:
            progress.line_of(ctx, order, "Motor Housing Unit")
        assert caught.value.code == "item_not_on_order"
        with pytest.raises(Refusal) as caught:
            progress.line_of(ctx, order, BOARD, line=9)
        assert (caught.value.code, caught.value.message) == (
            "line_unknown", "PO-2026-00001 has no line 9.")
        with pytest.raises(Refusal) as caught:
            progress.line_of(ctx, order, BOARD, line=2)
        assert (caught.value.code, caught.value.message) == (
            "line_unknown", "Line 2 of PO-2026-00001 is not Circuit Board.")
