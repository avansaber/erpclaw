"""Work orders through the door: made from a bill of materials revision or from lines given by hand, released,
completed in parts with scrap, closed and cancelled. Each completion consumes its own components and receives the
good finished units at exactly their consumed stock cost, in one posting of inventory lines alone; the traveler and
the open-orders report read what the orders hold. The figures are worked by hand from the receipts below, never
taken from the engine."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_stock import lots
from erpclaw_stock.bins import bin_quantities

from work_order_books import D, MAIN, Shop  # tests/manufacturing is on the path

APP = Path(__file__).resolve().parents[2] / "plugins/erpclaw-manufacturing/src/erpclaw_manufacturing"
COMPANY = "Stark Manufacturing"


@pytest.fixture
def shop(engine):
    """100 Part-A at 1.00 (100.00) and 100 Part-B at 0.50 (50.00) in Main Warehouse; a Widget is 2 Part-A and 3
    Part-B, so one Widget costs 3.50."""
    s = Shop(engine, "Part-A", "Part-B", "Widget")
    s.received("Part-A", "100", "1.00")
    s.received("Part-B", "100", "0.50")
    s.bom("Widget", ("Part-A", "2"), ("Part-B", "3"))
    return s


def completion_postings(shop: Shop) -> list[dict]:
    with shop.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(m.posting).where(
            m.posting.c.company_id == shop.company, m.posting.c.voucher_type == "mfg_completion"
        ).order_by(m.posting.c.seq)).mappings()]


def test_finished_goods_take_the_consumed_cost(shop):
    """Tests 1, 5, 6 (its ledger part), 10, 11 and 12. The make card refuses an unknown item, a service item, an
    unknown warehouse, no lines and a bad quantity. An order of 1,000 Widgets is short of components: its
    completion is refused with stock's short-stock words and nothing posts (5); that order is closed, and a
    completion on it is refused (12). An order of 10 from revision 1 refuses a completion before its release (12),
    then completes all 10 in one completion: 20 Part-A (20.00) and 30 Part-B (15.00) consumed, 10 Widgets received
    at 35.00, the posting debiting and crediting Main's inventory account alone (1, 6), the card's approval amount
    35.00 (11). One more good unit is refused, recategorize names the undo, and the open-orders report lists the
    released order with nothing remaining and leaves out the closed one (10)."""
    inventory = shop.main_account()
    cogs = shop.net("cost_of_goods_sold")
    assert shop.balance(inventory) == D("150.00")

    shop.play("add_item", name="Machining", price="40.00", kind="service")
    for fields, code, text in (
            ({"item": "Sprocket"}, "unknown_item", "No item named Sprocket."),
            ({"item": "Machining"}, "not_stock_item", f"That item is not kept in stock by {COMPANY}."),
            ({"item": "Widget", "warehouse": "Leeds"}, "not_company_warehouse", f"{COMPANY} has no such warehouse."),
            ({"item": "Circuit Board"}, "mfg_no_lines", "Add at least one line."),
            ({"item": "Widget", "quantity": "1.23456"}, "bad_quantity",
             "The quantity 1.23456 has more than 4 decimal places."),
            ({"item": "Circuit Board", "lines": [{"component": "Machining", "qty": "1"}]}, "not_stock_item",
             f"That item is not kept in stock by {COMPANY}.")):
        out = shop.refused("create_work_order", **{"quantity": "10", **fields})
        assert (out["code"], out["text"]) == (code, text)

    big = shop.released("Widget", "1000")
    assert big == "WO-2026-00001"
    short = shop.refused("complete_work_order", order=big, good="1000")
    assert (short["code"], short["text"]) == (
        "insufficient_stock", "Main Warehouse holds 100 of that item, less than 2000. No other warehouse holds it.")
    assert shop.postings("mfg_completion") == 0
    assert shop.held("Part-A") == ("100", D("100.00")) and shop.held("Widget") == ("0", D("0"))
    closing = shop.card("close_work_order", order=big)
    assert dict(shop.rows(closing))["Left unmade"] == "1000 each"
    assert [b["text"] for b in closing["books"]] == ["Closing a work order moves no stock and posts nothing."]
    shop.approve(closing)
    assert shop.order_row(big)["status"] == "closed"
    closed = shop.refused("complete_work_order", order=big, good="1")
    assert (closed["code"], closed["text"]) == (
        "mfg_order_closed", "Work order WO-2026-00001 is closed; it cannot be completed.")

    card = shop.card("create_work_order", item="Widget", quantity="10", rev_no=1)
    rows = dict(shop.rows(card))
    assert rows["Finished item"] == "10 each of Widget into Main Warehouse"
    assert rows["Bill of materials"] == "revision 1"
    assert rows["Part-A"] == "20 each for the order, 2 per Widget"
    assert rows["Part-B"] == "30 each for the order, 3 per Widget"
    assert [b["text"] for b in card["books"]] == ["Making a work order moves no stock and posts nothing."]
    number = shop.approve(card)["data"]["number"]
    assert number == "WO-2026-00002"
    draft = shop.refused("complete_work_order", order=number, good="10")
    assert (draft["code"], draft["text"]) == (
        "mfg_not_released", "Work order WO-2026-00002 is not released; release it first.")
    release = shop.card("release_work_order", order=number)
    assert dict(shop.rows(release))["Part-A"] == "20 each for the order, 2 per Widget"
    assert shop.needs(release) == {}
    shop.approve(release)

    card = shop.card("complete_work_order", order=number, good="10")
    rows = dict(shop.rows(card))
    assert rows["Part-A"] == "20 each at book cost 20.00 USD"
    assert rows["Part-B"] == "30 each at book cost 15.00 USD"
    assert rows["Finished value"] == "35.00 USD, the components' cost"
    assert rows["Still to complete"] == "0 of 10 ordered"
    assert shop.needs(card)["amount"] == "35.00"
    posted = shop.approve(card)
    assert posted["kind"] == "posted", posted
    assert (posted["data"]["number"], posted["data"]["value"]) == (number, "35.00")
    voucher = posted["data"]["voucher_id"]
    assert shop.posting("mfg_completion", voucher) == [(inventory, "stock", D("35.00"), D("0")),
                                                       (inventory, "stock", D("0"), D("20.00")),
                                                       (inventory, "stock", D("0"), D("15.00"))]
    assert shop.held("Part-A") == ("80", D("80.00")) and shop.held("Part-B") == ("70", D("35.00"))
    assert shop.held("Widget") == ("10", D("35.00"))
    assert shop.net("cost_of_goods_sold") == cogs
    assert shop.balance(inventory) == D("150.00")

    more = shop.refused("complete_work_order", order=number, good="1")
    assert (more["code"], more["text"]) == (
        "mfg_too_many_good", "Only 0 good units can still be completed on work order WO-2026-00002.")
    [completion] = completion_postings(shop)
    fixed = shop.refused("recategorize_transaction", voucher=str(completion["seq"]), line=1, account="6300")
    assert (fixed["code"], fixed["text"]) == (
        "document_has_undo", f"{completion['seq']} is a work order completion; to fix it, cancel the work order "
        "and record it again.")

    report = shop.open_orders()
    assert report["rows"] == [{"order": number, "item": "Widget", "warehouse": MAIN, "status": "released",
                               "ordered": "10", "completed": "10", "scrapped": "0", "remaining": "0",
                               "operations_planned": "0.00", "operations_logged": "0.00",
                               "operations_absorbed": "0.00"}]
    shop.verified()


def test_two_partials_sum_exactly(engine):
    """Test 2: 3 Gadgets from 3 Part-C that cost 10.00 in all (3 at 3.3333). The first completion of 1 consumes
    3.33 and receives the Gadget at 3.33; the second, of 2, consumes the last 6.67; together 10.00 to the cent, each
    in its own posting. The component's lot and the finished lots and bin pass through as named. A third good unit
    beyond the order is refused."""
    shop = Shop(engine)
    shop.stock_item("Part-C", lot_tracked=True)
    shop.stock_item("Gadget", lot_tracked=True)
    shop.play("add_bin", warehouse=MAIN, code="K-01")
    shop.received("Part-C", "3", "3.3333", lot="C-1")
    shop.bom("Gadget", ("Part-C", "1"))
    number = shop.released("Gadget", "3")
    inventory = shop.main_account()

    first = shop.play("complete_work_order", order=number, good="1", lot="GA-1",
                      components=[{"component": "Part-C", "lot": "C-1"}])
    assert first["data"]["value"] == "3.33"
    too_many = shop.refused("complete_work_order", order=number, good="3", lot="GA-2",
                            components=[{"component": "Part-C", "lot": "C-1"}])
    assert (too_many["code"], too_many["text"]) == (
        "mfg_too_many_good", f"Only 2 good units can still be completed on work order {number}.")
    second = shop.play("complete_work_order", order=number, good="2", lot="GA-2", bin="K-01",
                       components=[{"component": "Part-C", "lot": "C-1"}])
    assert second["data"]["value"] == "6.67"
    assert first["data"]["voucher_id"] != second["data"]["voucher_id"]
    assert shop.posting("mfg_completion", first["data"]["voucher_id"]) == [
        (inventory, "stock", D("3.33"), D("0")), (inventory, "stock", D("0"), D("3.33"))]
    assert shop.posting("mfg_completion", second["data"]["voucher_id"]) == [
        (inventory, "stock", D("6.67"), D("0")), (inventory, "stock", D("0"), D("6.67"))]
    assert shop.held("Gadget") == ("3", D("10.00")) and shop.held("Part-C") == ("0", D("0"))
    with engine.connect() as conn:
        ctx = shop.ctx(conn)
        made = {h.number: (str(h.qty.normalize()), h.value) for h in lots.lots_on_hand(
            ctx, shop.ids["Gadget"], shop.ids[MAIN]) if h.qty > 0}
        binned = {p["code"]: p["qty"] for p in bin_quantities(ctx, shop.ids["Gadget"], shop.ids[MAIN])["bins"]}
    assert made == {"GA-1": ("1", D("3.33")), "GA-2": ("2", D("6.67"))}
    assert binned == {"K-01": D("2")}
    shop.verified()


def test_scrap_carries_no_value(engine):
    """Tests 3 and 9: an order of 100 Brackets (1 Part-A each). The first completion takes 90 good and 10 scrapped:
    the components of all 100 are consumed (100.00), the 90 good Brackets are received at the whole 100.00, and the
    order records the 10 scrapped with no value. Scrap does not count toward the order, so 10 good are still open;
    after 10 more Part-A at 1.25 the second completion of 10 takes 12.50 and balances. The traveler shows the
    ordered, completed and scrapped quantities and the finished cost so far after each."""
    shop = Shop(engine, "Part-A", "Bracket")
    shop.received("Part-A", "100", "1.00")
    shop.bom("Bracket", ("Part-A", "1"))
    number = shop.released("Bracket", "100")
    inventory = shop.main_account()

    card = shop.card("complete_work_order", order=number, good="90", scrapped="10")
    rows = dict(shop.rows(card))
    assert rows["Part-A"] == "100 each at book cost 100.00 USD"
    assert rows["Scrapped units"] == "10 each, with no value of their own"
    assert rows["Finished value"] == "100.00 USD, the components' cost"
    assert rows["Still to complete"] == "10 of 100 ordered"
    first = shop.approve(card)
    assert shop.posting("mfg_completion", first["data"]["voucher_id"]) == [
        (inventory, "stock", D("100.00"), D("0")), (inventory, "stock", D("0"), D("100.00"))]
    assert shop.held("Bracket") == ("90", D("100.00")) and shop.held("Part-A") == ("0", D("0"))
    traveler = shop.traveler(number)
    assert (traveler.kind, traveler.title, traveler.number, traveler.mark) == (
        "mfg_work_order_traveler", "Work order traveler", number, None)
    assert traveler.references == ["Finished item: Bracket, into Main Warehouse", "Bill of materials: revision 1",
                                   "Ordered: 100 each", "Completed good: 90 each", "Scrapped: 10 each",
                                   "Finished cost so far: 100.00 USD"]
    assert traveler.table.rows == [{"component": "Part-A", "per_unit": "1", "consumed": "100", "unit": "each"}]

    too_many = shop.refused("complete_work_order", order=number, good="11")
    assert (too_many["code"], too_many["text"]) == (
        "mfg_too_many_good", f"Only 10 good units can still be completed on work order {number}.")
    shop.received("Part-A", "10", "1.25")
    second = shop.play("complete_work_order", order=number, good="10")
    assert second["data"]["value"] == "12.50"
    assert shop.posting("mfg_completion", second["data"]["voucher_id"]) == [
        (inventory, "stock", D("12.50"), D("0")), (inventory, "stock", D("0"), D("12.50"))]
    assert shop.held("Bracket") == ("100", D("112.50"))
    traveler = shop.traveler(number)
    assert traveler.references[3:] == ["Completed good: 100 each", "Scrapped: 10 each",
                                       "Finished cost so far: 112.50 USD"]
    assert traveler.table.rows == [{"component": "Part-A", "per_unit": "1", "consumed": "110", "unit": "each"}]
    shop.verified()


def test_cancel_reverses_each_completion(shop):
    """Tests 4 and 12. A draft order cancels with no posting and then refuses a completion. An order of 10 refuses
    a completion before release, then completes 6 (12.00 of Part-A and 9.00 of Part-B, 21.00) and is closed short,
    which posts and moves nothing more; the closed order still cancels, and its cancel reverses the completion's
    stock and posting in one commit: Part-A back to 100.00, Part-B to 50.00, Widget to 0.00, the
    inventory account at its figure before the order, and a completion after the cancel is refused. Another order
    completes 2 Widgets and one is delivered: its cancel is refused with stock's not-latest words, and nothing
    moves."""
    inventory = shop.main_account()
    draft = shop.order("Widget", "5")
    card = shop.card("cancel_work_order", order=draft)
    assert [b["text"] for b in card["books"]] == ["Nothing was completed on this work order, so nothing posts."]
    assert shop.needs(card)["amount"] == "0.00"
    shop.approve(card)
    assert shop.order_row(draft)["status"] == "cancelled"
    gone = shop.refused("complete_work_order", order=draft, good="1")
    assert (gone["code"], gone["text"]) == (
        "mfg_order_cancelled", f"Work order {draft} is cancelled; it cannot be completed.")

    number = shop.order("Widget", "10")
    assert shop.refused("complete_work_order", order=number, good="6")["code"] == "mfg_not_released"
    shop.play("release_work_order", order=number)
    made = shop.play("complete_work_order", order=number, good="6")
    assert made["data"]["value"] == "21.00"
    assert shop.held("Widget") == ("6", D("21.00"))
    moved = shop.entries()
    closed = shop.play("close_work_order", order=number)
    assert (closed["data"]["status"], closed["data"]["left"]) == ("closed", "4")
    assert shop.postings("mfg_completion") == 1 and shop.entries() == moved
    card = shop.card("cancel_work_order", order=number)
    rows = dict(shop.rows(card))
    assert rows["Completion 1"].startswith("6 each of Widget at 21.00 USD, dated ")
    assert rows["Value reversed"] == "21.00 USD"
    assert shop.needs(card)["amount"] == "21.00"
    out = shop.approve(card)
    assert (out["kind"], out["data"]["value"]) == ("posted", "21.00")
    assert shop.order_row(number)["status"] == "cancelled"
    assert shop.held("Part-A") == ("100", D("100.00")) and shop.held("Part-B") == ("100", D("50.00"))
    assert shop.held("Widget") == ("0", D("0"))
    assert shop.postings("mfg_completion") == 1 and shop.postings("mfg_completion:reversal") == 1
    assert shop.balance(inventory) == D("150.00")
    again = shop.refused("complete_work_order", order=number, good="1")
    assert (again["code"], again["text"]) == (
        "mfg_order_cancelled", f"Work order {number} is cancelled; it cannot be completed.")

    other = shop.released("Widget", "10")
    assert shop.play("complete_work_order", order=other, good="2")["data"]["value"] == "7.00"
    sale = shop.play("create_sales_order", customer="Acme Corporation", delivery_date="2026-12-31",
                     items=[{"item": "Widget", "quantity": "1"}])["data"]["number"]
    shop.play("deliver_order", order=sale)
    moved = shop.entries()
    refused = shop.refused("cancel_work_order", order=other)
    assert (refused["code"], refused["text"]) == (
        "not_latest", "Stock has moved since this document, so it cannot be reversed.")
    assert shop.entries() == moved and shop.order_row(other)["status"] == "released"
    assert shop.held("Widget") == ("1", D("3.50"))
    shop.verified()


def test_no_labour_or_wage_line():
    """Test 6, the guard: the work-order card module and its cost module name no wage, labour or pay account or
    field, and no completion tool takes a person, an hour rate or a pay rate. The completion's ledger lines are
    checked against the inventory accounts in test 1."""
    for name in ("contracts/work_order.py", "work_order_cost.py"):
        path = APP / name
        if path.exists():
            found = re.findall(r"\b(wages?|labou?rs?|pay)\b", path.read_text(), flags=re.IGNORECASE)
            assert not found, f"{name} names {sorted(set(found))}"
    load_plugins()
    contract = REGISTRY.contracts.get("complete_work_order")
    if contract is not None:
        fields = set(contract.input_model.model_fields)
        for part in contract.input_model.model_fields["components"].annotation.__args__[0].model_fields:
            fields.add(part)
        assert not [f for f in fields if re.search(r"person|employee|hour|rate|wage|labou?r|pay", f)], fields


def test_subassembly_costs_once(engine):
    """Test 7: a child order makes 10 Sub from 10 Part-A (10.00) and 4 Part-B (2.00), 12.00; a parent order, its
    lines given by hand, consumes those 10 Sub at their stock cost with 5 Part-A (5.00) for 5 Parent. The parent's
    finished value holds the 12.00 once plus its own 5.00, 17.00, and the Sub's components are not consumed again."""
    shop = Shop(engine, "Part-A", "Part-B", "Sub", "Parent")
    shop.received("Part-A", "100", "1.00")
    shop.received("Part-B", "100", "0.50")
    shop.bom("Sub", ("Part-A", "1"), ("Part-B", "0.4"))
    inventory = shop.main_account()
    child = shop.released("Sub", "10")
    assert shop.play("complete_work_order", order=child, good="10")["data"]["value"] == "12.00"

    card = shop.card("create_work_order", item="Parent", quantity="5", warehouse=MAIN,
                     lines=[{"component": "Sub", "qty": "2"}, {"component": "Part-A", "qty": "1"}])
    assert dict(shop.rows(card))["Bill of materials"] == "lines given by hand"
    parent = shop.approve(card)["data"]["number"]
    shop.play("release_work_order", order=parent)
    made = shop.play("complete_work_order", order=parent, good="5")
    assert made["data"]["value"] == "17.00"
    assert shop.posting("mfg_completion", made["data"]["voucher_id"]) == [
        (inventory, "stock", D("17.00"), D("0")), (inventory, "stock", D("0"), D("12.00")),
        (inventory, "stock", D("0"), D("5.00"))]
    assert shop.held("Parent") == ("5", D("17.00")) and shop.held("Sub") == ("0", D("0"))
    assert shop.held("Part-A") == ("85", D("85.00")) and shop.held("Part-B") == ("96", D("48.00"))
    assert shop.balance(inventory) == D("150.00")
    shop.verified()
