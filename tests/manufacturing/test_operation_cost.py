"""Operation cost in the production cost, through the door.

Release freezes each operation of the order's bill of materials revision: its work center's hour rate and expense
account that day, its minutes for the order (minutes for one unit times the order quantity, or once when the
operation is fixed-time) and its planned cost, rate times minutes over 60, rounded once. Each completion takes the
operations' share for its good units into the finished goods, in the same posting as the components: the finished
goods are received at the components' cost plus the share, and each frozen account is credited. The share is the
frozen total times the good units so far over the order quantity, rounded once, less what is already absorbed, so
all completions sum to the frozen total to the cent; scrapped units carry none. A cancel reverses every share line
with the rest. The figures are worked by hand from the receipts and rates below, never taken from the engine.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.documents import DocumentModel
from erpclaw_manufacturing import tables as t

from work_order_books import D, MAIN, Shop  # tests/manufacturing is on the path

WIDGET_PARTS = [{"component": "Part-A", "qty": "2"}, {"component": "Part-B", "qty": "1"}]
WIDGET_OPERATIONS = [{"operation": "Mill", "work_center": "Mill", "minutes": "30"},
                     {"operation": "Assemble", "work_center": "Assembly", "minutes": "60", "fixed_time": True}]


class Works(Shop):
    """The work-order books with two work centers (Mill at 60.00 an hour on 6200, Assembly at 30.00 on 6210) and
    the readers of the frozen operation rows and of one account's net."""

    def frozen(self, number: str) -> list[tuple]:
        """The order's frozen operations: sequence, operation, rate, account number, minutes, fixed-time, planned
        cost and what is absorbed so far."""
        x, a = t.work_order_operation, m.account
        order = self.order_row(number)
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(
                select(x.c.sequence, x.c.operation, x.c.hour_rate, a.c.number, x.c.minutes, x.c.fixed_time,
                       x.c.planned_cost, x.c.absorbed)
                .join(a, a.c.id == x.c.expense_account_id)
                .where(x.c.order_id == order["id"]).order_by(x.c.line_no))]

    def on(self, number: str) -> D:
        """The net debit of one account, by its number."""
        le, a = m.ledger_entry, m.account
        with self.engine.connect() as conn:
            rows = conn.execute(select(le.c.debit, le.c.credit).join(a, a.c.id == le.c.account_id).where(
                le.c.company_id == self.company, a.c.number == number)).all()
        return sum((D(r.debit) - D(r.credit) for r in rows), D(0))

    def reversal(self, voucher: str) -> list[tuple]:
        return self.posting("mfg_completion:reversal", voucher)


@pytest.fixture
def works(engine):
    """60 Part-A at 30.00 (1,800.00) and 30 Part-B at 40.00 (1,200.00) in Main Warehouse; a Widget is 2 Part-A and 1
    Part-B, so its components cost 100.00, then Mill for 30 minutes a unit and Assemble for 60 minutes once per
    order."""
    w = Works(engine, "Part-A", "Part-B", "Widget", "Gizmo")
    w.received("Part-A", "60", "30.00")
    w.received("Part-B", "30", "40.00")
    w.play("add_work_center", name="Mill", hour_rate="60.00", expense_account="6200")
    w.play("add_work_center", name="Assembly", hour_rate="30.00", expense_account="6210")
    w.play("mfg_bom_save", finished_item="Widget", warehouse=MAIN, lines=WIDGET_PARTS, operations=WIDGET_OPERATIONS)
    return w


def ops(card: dict) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == "Operation"]


def test_two_partials_with_scrap_sum_to_the_frozen_total(works):
    """Tests 1, 2 (the fixed-time share over a whole order) and 7. The release card shows and freezes Mill at
    60.00 on 6200 for 300 minutes (300.00) and Assemble at 30.00 on 6210 for 60 minutes once (30.00). The first
    completion of 4 takes 120.00 and 12.00 into the 400.00 of components: one posting of 532.00 into Main's
    inventory, the components and each work center's account credited, and the card's approval amount 532.00 (7).
    Seven more good units are refused and nothing posts. The second completion of 6 good with 1 scrapped consumes 7
    units of components (700.00) and takes the remainder, 180.00 and 18.00: the scrapped unit carries no share. The
    10 Widgets hold 1,430.00, components plus 330.00 to the cent; Assemble took 30.00 once over the order (2). Every
    completion line is a stock line or a work center's account (7). The traveler and the open-orders report show the
    frozen figures and what is absorbed."""
    inventory = works.main_account()
    assert works.balance(inventory) == D("3000.00")
    number = works.order("Widget", "10")

    release = works.card("release_work_order", order=number)
    assert ops(release) == ["1. Mill on Mill: 300 minutes at 60.00 USD an hour, 300.00 USD planned for the order, planned",
                            "2. Assemble on Assembly: 60 minutes once per order at 30.00 USD an hour, 30.00 USD "
                            "planned for the order, planned"]
    assert dict(works.rows(release))["Operation cost"] == (
        "330.00 USD for the order, taken into the finished goods as they are completed")
    assert works.needs(release) == {}
    released = works.approve(release)
    assert released["ledger"] == []
    assert works.frozen(number) == [(1, "Mill", "60.00", "6200", "300", False, "300.00", "0.00"),
                                    (2, "Assemble", "30.00", "6210", "60", True, "30.00", "0.00")]

    card = works.card("complete_work_order", order=number, good="4")
    rows = dict(works.rows(card))
    assert rows["Part-A"] == "8 each at book cost 240.00 USD" and rows["Part-B"] == "4 each at book cost 160.00 USD"
    assert ops(card) == ["1. Mill on Mill: 120.00 USD, its share of 300.00 USD for the order",
                         "2. Assemble on Assembly: 12.00 USD, its share of 30.00 USD for the order"]
    assert rows["Finished value"] == "532.00 USD: the components' 400.00 USD and the operations' 132.00 USD"
    assert works.needs(card)["amount"] == "532.00"
    first = works.approve(card)
    assert first["data"]["value"] == "532.00"
    assert works.posting("mfg_completion", first["data"]["voucher_id"]) == [
        (inventory, "stock", D("532.00"), D("0")), (inventory, "stock", D("0"), D("240.00")),
        (inventory, "stock", D("0"), D("160.00")), ("6200", None, D("0"), D("120.00")),
        ("6210", None, D("0"), D("12.00"))]
    assert [f[7] for f in works.frozen(number)] == ["120.00", "12.00"]

    moved = works.entries()
    too_many = works.refused("complete_work_order", order=number, good="7")
    assert (too_many["code"], too_many["text"]) == (
        "mfg_too_many_good", f"Only 6 good units can still be completed on work order {number}.")
    assert works.entries() == moved

    card = works.card("complete_work_order", order=number, good="6", scrapped="1")
    assert ops(card) == ["1. Mill on Mill: 180.00 USD, its share of 300.00 USD for the order",
                         "2. Assemble on Assembly: 18.00 USD, its share of 30.00 USD for the order"]
    assert works.needs(card)["amount"] == "898.00"
    second = works.approve(card)
    assert second["data"]["value"] == "898.00"
    assert works.posting("mfg_completion", second["data"]["voucher_id"]) == [
        (inventory, "stock", D("898.00"), D("0")), (inventory, "stock", D("0"), D("420.00")),
        (inventory, "stock", D("0"), D("280.00")), ("6200", None, D("0"), D("180.00")),
        ("6210", None, D("0"), D("18.00"))]
    assert works.frozen(number) == [(1, "Mill", "60.00", "6200", "300", False, "300.00", "300.00"),
                                    (2, "Assemble", "30.00", "6210", "60", True, "30.00", "30.00")]
    assert works.held("Widget") == ("10", D("1430.00"))
    assert works.held("Part-A") == ("38", D("1140.00")) and works.held("Part-B") == ("19", D("760.00"))
    assert (works.on("6200"), works.on("6210")) == (D("-300.00"), D("-30.00"))
    assert works.balance(inventory) == D("3330.00")
    for voucher in (first, second):
        for account, kind, _, _ in works.posting("mfg_completion", voucher["data"]["voucher_id"]):
            assert kind == "stock" or account in ("6200", "6210")

    traveler = works.traveler(number)
    assert traveler.references[3:] == [
        "Completed good: 10 each, scrapped: 1 each", "Finished cost so far: 1,430.00 USD",
        "Operations: 1. Mill on Mill, planned, 60.00 USD an hour, 300 minutes, 300.00 USD planned, "
        "0 minutes logged, 0.00 USD logged, 300.00 USD absorbed; 2. Assemble on Assembly, planned, "
        "30.00 USD an hour, 60 minutes once per order, 30.00 USD planned, 0 minutes logged, 0.00 USD logged, "
        "30.00 USD absorbed"]
    assert works.open_orders()["rows"] == [
        {"order": number, "item": "Widget", "warehouse": MAIN, "status": "released", "ordered": "10",
         "completed": "10", "scrapped": "1", "remaining": "0", "operations_planned": "330.00",
         "operations_logged": "0.00", "operations_absorbed": "330.00"}]
    works.verified()


def test_an_operations_line_too_long_ends_with_how_many_more(works):
    """The traveler's operations line stays within the document model's longest reference line, 500 characters. A
    Widget order's two operations fit: both show whole, with no "more". A Gizmo of 1 Part-B with nine operations on
    Mill at 5 minutes a unit, "Machine face 1 of the gearbox housing to drawing" to 9, ordered 3: each operation
    reads with its mode and planned, logged and absorbed figures. The line shows the first two whole and ends
    with ", and 7 more"."""
    limit = DocumentModel.model_json_schema()["properties"]["references"]["items"]["maxLength"]
    assert limit == 500
    widgets = works.released("Widget", "10")
    line = works.traveler(widgets).references[-1]
    assert line == (
        "Operations: 1. Mill on Mill, planned, 60.00 USD an hour, 300 minutes, 300.00 USD planned, "
        "0 minutes logged, 0.00 USD logged, 0.00 USD absorbed; 2. Assemble on Assembly, planned, "
        "30.00 USD an hour, 60 minutes once per order, 30.00 USD planned, 0 minutes logged, 0.00 USD logged, "
        "0.00 USD absorbed")
    assert "more" not in line

    names = [f"Machine face {k} of the gearbox housing to drawing" for k in range(1, 10)]
    works.play("mfg_bom_save", finished_item="Gizmo", warehouse=MAIN, lines=[{"component": "Part-B", "qty": "1"}],
               operations=[{"operation": name, "work_center": "Mill", "minutes": "5"} for name in names])
    gizmos = works.released("Gizmo", "3")
    line = works.traveler(gizmos).references[-1]
    said = [f"{k}. {name} on Mill, planned, 60.00 USD an hour, 15 minutes, 15.00 USD planned, "
            "0 minutes logged, 0.00 USD logged, 0.00 USD absorbed"
            for k, name in enumerate(names, 1)]
    assert line == "Operations: " + "; ".join(said[:2]) + ", and 7 more"
    assert len(line) <= limit < len("Operations: " + "; ".join(said[:3]) + ", and 6 more")
    works.verified()


def test_cancel_reverses_every_share_line(works):
    """Test 5. The whole order of 10 completed at once: 1,000.00 of components and the frozen 300.00 and 30.00, so
    the Widgets hold 1,330.00. The cancel card states 1,330.00 to reverse, and its reversal mirrors each share line:
    the work-center accounts end at nothing, the components and Main's inventory at their figures before the order,
    and nothing stays absorbed on the frozen rows."""
    inventory = works.main_account()
    number = works.released("Widget", "10")
    done = works.play("complete_work_order", order=number, good="10")
    assert done["data"]["value"] == "1330.00"
    assert (works.on("6200"), works.on("6210")) == (D("-300.00"), D("-30.00"))

    card = works.card("cancel_work_order", order=number)
    assert dict(works.rows(card))["Value reversed"] == "1,330.00 USD"
    assert works.needs(card)["amount"] == "1330.00"
    works.approve(card)
    assert works.reversal(done["data"]["voucher_id"]) == [
        (inventory, "stock", D("0"), D("1330.00")), (inventory, "stock", D("600.00"), D("0")),
        (inventory, "stock", D("400.00"), D("0")), ("6200", None, D("300.00"), D("0")),
        ("6210", None, D("30.00"), D("0"))]
    assert (works.on("6200"), works.on("6210")) == (D("0"), D("0"))
    assert works.held("Widget") == ("0", D("0"))
    assert works.held("Part-A") == ("60", D("1800.00")) and works.held("Part-B") == ("30", D("1200.00"))
    assert works.balance(inventory) == D("3000.00")
    assert works.order_row(number)["status"] == "cancelled"
    assert [f[7] for f in works.frozen(number)] == ["0.00", "0.00"]
    works.verified()


def test_fixed_time_enters_once(works):
    """Test 2, with the running total. Assembly is archived after the bills are saved, and still freezes its rate.
    A Widget order of 3 freezes Mill for 90 minutes (90.00) and Assemble for 60 minutes once (30.00), not 180. A
    Gizmo (1 Part-B, then Drill on Mill for 10 minutes a unit and Pack on Assembly for 20 minutes once) of 3 freezes
    Drill at 30.00 and Pack at 10.00; completed one at a time, Pack's shares are 3.33, 3.34 and 3.33, never 3.33
    three times, and its 10.00 enters once over the order, never once per completion."""
    works.play("mfg_bom_save", finished_item="Gizmo", warehouse=MAIN, lines=[{"component": "Part-B", "qty": "1"}],
               operations=[{"operation": "Drill", "work_center": "Mill", "minutes": "10"},
                           {"operation": "Pack", "work_center": "Assembly", "minutes": "20", "fixed_time": True}])
    works.play("archive_work_center", work_center="Assembly")

    widgets = works.released("Widget", "3")
    assert works.frozen(widgets) == [(1, "Mill", "60.00", "6200", "90", False, "90.00", "0.00"),
                                     (2, "Assemble", "30.00", "6210", "60", True, "30.00", "0.00")]
    number = works.released("Gizmo", "3")
    assert works.frozen(number) == [(1, "Drill", "60.00", "6200", "30", False, "30.00", "0.00"),
                                    (2, "Pack", "30.00", "6210", "20", True, "10.00", "0.00")]
    shares, values = [], []
    for _ in range(3):
        done = works.play("complete_work_order", order=number, good="1")
        lines = works.posting("mfg_completion", done["data"]["voucher_id"])
        shares.append([credit for account, _, _, credit in lines if account in ("6200", "6210")])
        values.append(done["data"]["value"])
    assert shares == [[D("10.00"), D("3.33")], [D("10.00"), D("3.34")], [D("10.00"), D("3.33")]]
    assert values == ["53.33", "53.34", "53.33"]
    assert works.held("Gizmo") == ("3", D("160.00"))
    assert (works.on("6200"), works.on("6210")) == (D("-30.00"), D("-10.00"))
    assert works.frozen(number)[1][6:] == ("10.00", "10.00")
    works.verified()


def test_rate_change_after_release_leaves_the_order_alone(works):
    """Test 3, with the stale card. An order released at 60.00 keeps it: Mill raised to 90.00 afterwards, the
    complete order still absorbs 300.00 at 60.00. A release card shown at 60.00 and approved after the raise is not
    released at 60.00: its card is made again at 90.00, and that order freezes 450.00."""
    number = works.released("Widget", "10")
    later = works.order("Widget", "10")
    shown = works.card("release_work_order", order=later)
    assert ops(shown)[0] == "1. Mill on Mill: 300 minutes at 60.00 USD an hour, 300.00 USD planned for the order, planned"
    works.play("change_work_center", work_center="Mill", hour_rate="90.00")
    stale = works.approve(shown)
    assert stale["kind"] != "posted"
    assert works.order_row(later)["status"] == "draft" and works.frozen(later) == []

    card = works.card("complete_work_order", order=number, good="10")
    assert ops(card)[0] == "1. Mill on Mill: 300.00 USD, its share of 300.00 USD for the order"
    done = works.approve(card)
    assert done["data"]["value"] == "1330.00"
    assert works.posting("mfg_completion", done["data"]["voucher_id"])[3:] == [
        ("6200", None, D("0"), D("300.00")), ("6210", None, D("0"), D("30.00"))]
    assert works.frozen(number)[0] == (1, "Mill", "60.00", "6200", "300", False, "300.00", "300.00")

    fresh = works.card("release_work_order", order=later)
    assert ops(fresh)[0] == "1. Mill on Mill: 300 minutes at 90.00 USD an hour, 450.00 USD planned for the order, planned"
    works.approve(fresh)
    assert works.frozen(later)[0] == (1, "Mill", "90.00", "6200", "300", False, "450.00", "0.00")
    works.verified()


def test_an_account_change_after_release_credits_the_frozen_account(works):
    """The frozen account. Released with Mill on 6200; Mill then moved to 6300 and raised to 90.00; the completion
    credits 6200 with 300.00 at the frozen 60.00, and 6300 takes nothing."""
    number = works.released("Widget", "10")
    works.play("change_work_center", work_center="Mill", expense_account="6300", hour_rate="90.00")
    [mill] = [w for w in works.read("list_work_centers")["data"]["work_centers"] if w["name"] == "Mill"]
    assert (mill["account"], mill["hour_rate"]) == ("6300", "90.00")
    done = works.play("complete_work_order", order=number, good="10")
    assert works.posting("mfg_completion", done["data"]["voucher_id"])[3:] == [
        ("6200", None, D("0"), D("300.00")), ("6210", None, D("0"), D("30.00"))]
    assert (works.on("6200"), works.on("6300")) == (D("-300.00"), D("0"))
    works.verified()


def test_short_close_posts_nothing_more(works):
    """Tests 4 and 8. 6 of 10 completed: Mill absorbs round(300.00 x 6 / 10) = 180.00 and Assemble 18.00, so the
    Widgets hold 798.00. Five more good units are refused, as only 4 are open, and nothing posts. The close posts
    nothing and moves nothing: the rest of the frozen totals stays unposted, and the order leaves the open-orders
    report."""
    number = works.released("Widget", "10")
    done = works.play("complete_work_order", order=number, good="6")
    assert done["data"]["value"] == "798.00"
    moved = works.entries()
    refused = works.refused("complete_work_order", order=number, good="5")
    assert (refused["code"], refused["text"]) == (
        "mfg_too_many_good", f"Only 4 good units can still be completed on work order {number}.")
    assert works.entries() == moved
    report = works.open_orders()["rows"]
    assert [(r["order"], r["operations_planned"], r["operations_absorbed"]) for r in report] == [
        (number, "330.00", "198.00")]

    closing = works.card("close_work_order", order=number)
    assert [b["text"] for b in closing["books"]] == ["Closing a work order moves no stock and posts nothing."]
    works.approve(closing)
    assert works.entries() == moved and works.postings("mfg_completion") == 1
    assert [f[6:] for f in works.frozen(number)] == [("300.00", "180.00"), ("30.00", "18.00")]
    assert (works.on("6200"), works.on("6210")) == (D("-180.00"), D("-18.00"))
    assert works.held("Widget") == ("6", D("798.00"))
    assert works.open_orders()["rows"] == []
    works.verified()


def test_subassembly_operations_are_not_counted_again(engine):
    """Test 6. A Sub of 1 Part-A (30.00) with Mill for 6 minutes a unit: its order of 10 absorbs 60.00 and the 10
    Sub hold 360.00. A Parent of 2 Sub and 1 Part-B (40.00) with Assemble for 60 minutes once: its order of 5
    consumes the 10 Sub at their stock cost, 360.00, once, with 200.00 of Part-B and its own 30.00: 590.00. Mill's
    account is credited only by the Sub's completion."""
    works = Works(engine, "Part-A", "Part-B", "Sub", "Parent")
    works.received("Part-A", "10", "30.00")
    works.received("Part-B", "5", "40.00")
    works.play("add_work_center", name="Mill", hour_rate="60.00", expense_account="6200")
    works.play("add_work_center", name="Assembly", hour_rate="30.00", expense_account="6210")
    works.play("mfg_bom_save", finished_item="Sub", warehouse=MAIN, lines=[{"component": "Part-A", "qty": "1"}],
               operations=[{"operation": "Mill", "work_center": "Mill", "minutes": "6"}])
    works.play("mfg_bom_save", finished_item="Parent", warehouse=MAIN,
               lines=[{"component": "Sub", "qty": "2"}, {"component": "Part-B", "qty": "1"}],
               operations=[{"operation": "Assemble", "work_center": "Assembly", "minutes": "60",
                            "fixed_time": True}])
    inventory = works.main_account()

    child = works.released("Sub", "10")
    made = works.play("complete_work_order", order=child, good="10")
    assert made["data"]["value"] == "360.00"
    assert works.held("Sub") == ("10", D("360.00"))

    parent = works.released("Parent", "5")
    assert [f[1] for f in works.frozen(parent)] == ["Assemble"]
    done = works.play("complete_work_order", order=parent, good="5")
    assert done["data"]["value"] == "590.00"
    assert works.posting("mfg_completion", done["data"]["voucher_id"]) == [
        (inventory, "stock", D("590.00"), D("0")), (inventory, "stock", D("0"), D("360.00")),
        (inventory, "stock", D("0"), D("200.00")), ("6210", None, D("0"), D("30.00"))]
    assert works.held("Parent") == ("5", D("590.00")) and works.held("Sub") == ("0", D("0"))
    assert (works.on("6200"), works.on("6210")) == (D("-60.00"), D("-30.00"))
    assert works.balance(inventory) == D("590.00")
    works.verified()
