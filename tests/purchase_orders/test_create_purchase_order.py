"""The purchase order card: its rows, figures, filled-in pairs, stored rows and refusals.

Played through the contract's own preview and commit on fresh made-up books,
with suppliers and items from the core's own writers. An order posts nothing.
"""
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

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_purchases import orders
from erpclaw_purchases.bills import NO_TAX_NOTICE

from order_helpers import (ACCOUNT, BOARD, DELIVERY, SUPPLIER, WIRE, add_item, add_supplier, card_rows, commit,
                           context, hold_supplier, make_stock, preview, row_figures, stored_lines, stored_order)


def _args(**over):
    args = {"supplier": SUPPLIER, "delivery_date": DELIVERY,
            "lines": [{"item": BOARD, "quantity": "10", "rate": "30.00"}]}
    args.update(over)
    return args


def test_first_card_figures_filled_in_number_and_nothing_posted(engine):
    """The first order of the year: one line's figures, the filled-in expected
    date, the first PO number, and no posting."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        before = conn.execute(select(func.count()).select_from(m.posting)).scalar_one()
        shown = preview(ctx, _args())
        card = shown.card
        assert card.title == "Create a purchase order"
        rows = card_rows(card)
        assert rows["Supplier"] == SUPPLIER
        assert rows["Delivery date"] == "20 Nov 2026"
        assert rows[BOARD] == "10 x 30.00 = 300.00"
        assert rows["Tax"] == NO_TAX_NOTICE
        assert rows["Total"] == "300.00 USD"
        assert "Payment terms" not in rows
        assert card.books == ["Nothing posts to the books: an order is a promise, not a debt."]
        assert [(p["field"], p["value"]) for p in card.filled_in] == [
            ("lines.0.expected_date", "2026-11-20")]
        assert row_figures(card)[BOARD] == ["30.00", "300.00"]
        assert row_figures(card)["Total"] == ["300.00"]
        assert shown.needs is not None and shown.needs.amount == Decimal("300.00")
        out = commit(ctx, _args(), "key-first-order")
        assert out.text == ("Saved purchase order PO-2026-00001 for Elm Bearing Foundry: 300.00, "
                            "for delivery by 20 Nov 2026.")
        assert out.data == {"number": "PO-2026-00001", "total": "300.00"}
        stored = stored_order(ctx, "PO-2026-00001")
        assert (stored["status"], stored["revision"], stored["currency"]) == ("submitted", 1, "USD")
        assert (stored["order_date"], stored["delivery_date"]) == (date(2026, 10, 26), date(2026, 11, 20))
        assert (stored["untaxed"], stored["tax"], stored["total"]) == (
            Decimal("300.00"), Decimal("0.00"), Decimal("300.00"))
        assert stored["payment_days"] is None
        [line] = stored_lines(ctx, stored["id"])
        assert (line["line_no"], line["quantity"], line["rate"], line["amount"]) == (
            1, Decimal("10"), Decimal("30.00"), Decimal("300.00"))
        assert (line["discount_percent"], line["account_id"]) == (None, None)
        assert line["expected_date"] == date(2026, 11, 20)
        assert line["dimension_set_id"] is None
        after = conn.execute(select(func.count()).select_from(m.posting)).scalar_one()
        assert after == before
        audits = conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id,
            m.audit_log.c.action == "create_purchase_order")).mappings().all()
        assert len(audits) == 1


def test_two_line_order_totals_and_fills_each_line(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        make_stock(ctx, WIRE)
        shown = preview(ctx, _args(lines=[
            {"item": BOARD, "quantity": "6", "rate": "30.00"},
            {"item": WIRE, "quantity": "4", "rate": "28.00"}]))
        card = shown.card
        figures = row_figures(card)
        assert figures[BOARD] == ["30.00", "180.00"]
        assert figures[WIRE] == ["28.00", "112.00"]
        assert figures["Total"] == ["292.00"]
        assert [(p["field"], p["value"]) for p in card.filled_in] == [
            ("lines.0.expected_date", "2026-11-20"), ("lines.1.expected_date", "2026-11-20")]
        out = commit(ctx, _args(lines=[
            {"item": BOARD, "quantity": "6", "rate": "30.00"},
            {"item": WIRE, "quantity": "4", "rate": "28.00"}]), "key-two-lines")
        assert out.data == {"number": "PO-2026-00001", "total": "292.00"}


def test_rate_left_out_uses_the_item_standard_rate(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, WIRE)
        shown = preview(ctx, _args(supplier=SUPPLIER, delivery_date=DELIVERY,
                                   lines=[{"item": WIRE, "quantity": "4"}]))
        card = shown.card
        assert card_rows(card)[WIRE] == "4 x 28.00 = 112.00"
        assert [(p["field"], p["value"]) for p in card.filled_in] == [
            ("lines.0.rate", "28.00"), ("lines.0.expected_date", "2026-11-20")]


def test_four_place_rate_rounds_the_line_amount(engine):
    """3 wire at 3.3333 is 10.00: the rate keeps its places, the amount rounds."""
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, WIRE)
        shown = preview(ctx, _args(lines=[{"item": WIRE, "quantity": "3", "rate": "3.3333"}]))
        card = shown.card
        assert card_rows(card)[WIRE] == "3 x 3.3333 = 10.00"
        assert row_figures(card)[WIRE] == ["3.3333", "10.00"]
        assert row_figures(card)["Total"] == ["10.00"]


def test_discount_lessens_the_line_and_is_stored(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        args = _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00", "discount_percent": "10"}])
        shown = preview(ctx, args)
        card = shown.card
        assert card_rows(card)[BOARD] == "10 x 30.00 less 10% = 270.00"
        assert row_figures(card)[BOARD] == ["30.00", "270.00"]
        assert row_figures(card)["Total"] == ["270.00"]
        out = commit(ctx, args, "key-discount")
        assert out.data["total"] == "270.00"
        [line] = stored_lines(ctx, stored_order(ctx, "PO-2026-00001")["id"])
        assert (line["discount_percent"], line["amount"]) == ("10", Decimal("270.00"))


@pytest.mark.parametrize("discount", ["100", "120", "-1", "10.125"])
def test_discount_outside_0_to_below_100_is_refused(engine, discount):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00",
                                              "discount_percent": discount}]))
        assert caught.value.code == "bad_discount"


def test_order_with_a_tax_template_shows_untaxed_tax_and_total(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_tax_rate", {"name": "VAT 20", "kind": "purchase", "rate": "20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        args = _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00", "taxes": ["VAT 20"]}])
        shown = preview(ctx, args)
        rows = card_rows(shown.card)
        assert rows["Untaxed"] == "300.00 USD"
        assert rows["Tax"] == "VAT 20 on 300.00 = 60.00"
        assert rows["Total"] == "360.00 USD"
        out = commit(ctx, args, "key-taxed")
        assert out.data == {"number": "PO-2026-00001", "total": "360.00"}
        stored = stored_order(ctx, "PO-2026-00001")
        assert (stored["untaxed"], stored["tax"], stored["total"]) == (
            Decimal("300.00"), Decimal("60.00"), Decimal("360.00"))


def test_compute_order_tax_gives_untaxed_tax_and_by_tax(engine):
    owner = door.person(engine)
    card = door.act(engine, "add_tax_rate", {"name": "VAT 20", "kind": "purchase", "rate": "20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.begin() as conn:
        ctx = context(conn)
        taxed = orders.compute_order_tax(
            ctx, [orders.OrderTaxLine(Decimal("300.00"), Decimal("10"), ("VAT 20",))],
            date(2026, 10, 26), "USD")
        assert (taxed.untaxed, taxed.tax_total) == (Decimal("300.00"), Decimal("60.00"))
        [entry] = taxed.by_tax
        assert (entry["name"], entry["base"], entry["amount"]) == (
            "VAT 20", Decimal("300.00"), Decimal("60.00"))
        plain = orders.compute_order_tax(
            ctx, [orders.OrderTaxLine(Decimal("300.00"), Decimal("10"), ())],
            date(2026, 10, 26), "USD")
        assert (plain.untaxed, plain.tax_total, plain.by_tax) == (
            Decimal("300.00"), Decimal("0.00"), ())


def test_service_line_names_its_expense_account(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        args = _args(supplier=SUPPLIER, delivery_date=DELIVERY, lines=[
            {"item": "Freight", "quantity": "2", "rate": "60.00", "account": ACCOUNT}])
        add_item(ctx, "Freight", "60.00")
        shown = preview(ctx, args)
        assert card_rows(shown.card)["Freight"] == "2 x 60.00 = 120.00"
        out = commit(ctx, args, "key-service")
        assert out.data["total"] == "120.00"
        [line] = stored_lines(ctx, stored_order(ctx, "PO-2026-00001")["id"])
        account = conn.execute(select(m.account.c.number).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == line["account_id"])).scalar_one()
        assert account == "6200"


def test_service_line_without_an_account_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_item(ctx, "Freight", "60.00")
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": "Freight", "quantity": "2", "rate": "60.00"}]))
        assert caught.value.code == "account_missing"


def test_service_line_with_a_non_expense_account_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_item(ctx, "Freight", "60.00")
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": "Freight", "quantity": "2", "rate": "60.00",
                                              "account": "Bank"}]))
        assert caught.value.code == "account_not_expense"


def test_stock_line_with_an_account_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00",
                                              "account": ACCOUNT}]))
        assert caught.value.code == "account_on_stock_line"


def test_unknown_supplier_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(supplier="Nowhere Parts", lines=[
                {"item": BOARD, "quantity": "2", "rate": "30.00"}]))
        assert caught.value.code == "supplier_unknown"
        assert "Nowhere Parts" in caught.value.message


def test_unknown_item_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": "Flux Capacitor", "quantity": "2", "rate": "30.00"}]))
        assert caught.value.code == "item_unknown"
        assert "Flux Capacitor" in caught.value.message


def test_blocked_item_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        add_item(ctx, "Old Valve", "5.00", status="blocked_buy")
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": "Old Valve", "quantity": "2", "rate": "5.00"}]))
        assert caught.value.code == "item_blocked"


def test_supplier_on_hold_is_refused_until_its_release_day(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        supplier = add_supplier(ctx)
        make_stock(ctx, BOARD)
        hold_supplier(ctx, supplier["id"], date(2026, 11, 1))
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args())
        assert caught.value.code == "supplier_blocked"
        assert caught.value.message == (
            "Elm Bearing Foundry is on hold until 1 Nov 2026, so no order can be made.")
        hold_supplier(ctx, supplier["id"], None)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args())
        assert caught.value.code == "supplier_blocked"
        assert caught.value.message == "Elm Bearing Foundry is on hold, so no order can be made."
        hold_supplier(ctx, supplier["id"], date(2026, 10, 26))
        shown = preview(ctx, _args())
        assert shown.card.title == "Create a purchase order"


def test_supplier_in_another_currency_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, currency="EUR")
        make_stock(ctx, BOARD)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args())
        assert caught.value.code == "order_currency_unsupported"
        assert caught.value.message == "Orders in EUR are not in ERPClaw yet."


def test_stock_item_needs_the_stock_plugin_on(engine):
    from erpclaw_core.plugins import disable_plugin

    with engine.begin() as conn:
        disable_plugin(conn, "warehouse")
        disable_plugin(conn, "manufacturing")
        disable_plugin(conn, "stock")
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args())
        assert (caught.value.code, caught.value.capability) == ("planned", "planned.stock")
    with engine.begin() as conn:
        ctx = context(conn)
        add_item(ctx, "Freight", "60.00")
        shown = preview(ctx, _args(lines=[{"item": "Freight", "quantity": "1", "rate": "60.00",
                                                  "account": ACCOUNT}]))
        assert shown.card.title == "Create a purchase order"


def test_tagged_line_shows_its_tags_and_stores_the_set(engine):
    owner = door.person(engine)
    for action, fields in (("add_dimension_kind", {"name": "Department"}),
                           ("add_dimension_value", {"kind": "Department", "name": "North"})):
        card = door.act(engine, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        args = _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00",
                              "dimensions": {"Department": "North"}}])
        shown = preview(ctx, args)
        assert card_rows(shown.card)[BOARD] == "10 x 30.00 = 300.00; tags Department: North"
        kinds = [table for table, _ in orders.read_set(ctx, orders.CreatePurchaseOrder.model_validate(args))]
        assert "dimension_value" in kinds
        out = commit(ctx, args, "key-tagged")
        assert out.data["number"] == "PO-2026-00001"
        [line] = stored_lines(ctx, stored_order(ctx, "PO-2026-00001")["id"])
        assert line["dimension_set_id"] is not None


def test_unknown_tag_is_refused(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        with pytest.raises(Refusal) as caught:
            preview(ctx, _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00",
                                              "dimensions": {"Department": "North"}}]))
        assert caught.value.code == "dimension_kind_unknown"


def test_payment_days_come_from_the_supplier(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx, payment_days=30)
        make_stock(ctx, BOARD)
        shown = preview(ctx, _args())
        assert card_rows(shown.card)["Payment terms"] == "30 days"
        commit(ctx, _args(), "key-terms")
        assert stored_order(ctx, "PO-2026-00001")["payment_days"] == 30


def test_texts_are_stored_as_typed(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        commit(ctx, _args(terms_note="Net 30, as agreed.", delivery_note="Leave at the dock.",
                           requester="Lisa", supplier_ref="Q-77"), "key-texts")
        stored = stored_order(ctx, "PO-2026-00001")
        assert (stored["terms_note"], stored["delivery_note"], stored["requester"],
                stored["supplier_ref"]) == ("Net 30, as agreed.", "Leave at the dock.", "Lisa", "Q-77")


def test_sent_expected_date_and_description_are_kept(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        args = _args(lines=[{"item": BOARD, "quantity": "10", "rate": "30.00",
                              "expected_date": "2026-12-01", "description": "Blue ones"}])
        shown = preview(ctx, args)
        assert shown.card.filled_in == []
        assert card_rows(shown.card)[BOARD] == "10 x 30.00 = 300.00, Blue ones"
        commit(ctx, args, "key-expected")
        [line] = stored_lines(ctx, stored_order(ctx, "PO-2026-00001")["id"])
        assert (line["expected_date"], line["description"]) == (date(2026, 12, 1), "Blue ones")


def test_find_by_operation_key_reads_the_order_back(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        add_supplier(ctx)
        make_stock(ctx, BOARD)
        assert orders.order_by_key(ctx, "key-missing") is None
        out = commit(ctx, _args(), "key-readback")
        found = orders.order_by_key(ctx, "key-readback")
        assert found is not None and (found.text, found.data) == (out.text, out.data)


def test_read_set_names_the_rows_the_card_depends_on(engine):
    with engine.begin() as conn:
        ctx = context(conn)
        supplier = add_supplier(ctx)
        item = make_stock(ctx, BOARD)
        rows = orders.read_set(ctx, orders.CreatePurchaseOrder.model_validate(_args()))
        assert ("company", ctx.company_id) in rows
        assert ("party", supplier["id"]) in rows
        assert ("item", item["id"]) in rows
        assert "fiscal_period" in [table for table, _ in rows]


def test_contract_moves_no_money_declares_total_and_sits_in_its_area(engine):
    from erpclaw_purchases import MANIFEST

    contract = orders.CREATE_PURCHASE_ORDER
    assert contract.moves_money is False
    assert contract.amounts == ("total",)
    assert contract.planned is None
    assert orders.CONTRACTS == [contract]
    assert orders.DECLARES["approval_amounts"] == ["create_purchase_order"]
    assert "tax.compute?" in MANIFEST.uses
    place = orders.DECLARES["tool_areas"]["create_purchase_order"]
    assert (place.area, place.place) == ("purchase_orders", 10)
