"""The cancel of a work order whose completion put the finished goods into a bin and took a component from a bin:
the cancel takes the finished goods back out of the bin the completion filled, and puts the component back into
the bin it came from, as its card says. That holds both when stock of the finished item outside bins could cover
the quantity and when every unit of it sits in bins. After the cancel the same bins work as before: a new
completion takes from them and fills them, and a move takes the goods out of the bin again. The figures are worked
by hand from the receipts below."""
from __future__ import annotations

from collections import Counter

import pytest
from sqlalchemy import event, select

from erpclaw_core.db import read_only
from erpclaw_core.plugins import call_service
from erpclaw_manufacturing.contracts.work_order import CancelWorkOrder, read_set_cancel
from erpclaw_stock import tables as stock

from work_order_books import D, MAIN, Shop  # tests/manufacturing is on the path


@pytest.fixture
def shop(engine):
    """100 Bolt at 1.00 (100.00), all of it moved into bin B-01, and 100 Nut at 0.50 (50.00) outside bins, in
    Main Warehouse, which also has an empty bin K-01 for finished goods; a Widget is 2 Bolt and 3 Nut, so one
    Widget costs 3.50."""
    s = Shop(engine, "Bolt", "Nut", "Widget")
    for code in ("B-01", "K-01"):
        s.play("add_bin", warehouse=MAIN, code=code)
    s.received("Bolt", "100", "1.00")
    s.received("Nut", "100", "0.50")
    s.play("move_between_bins", warehouse=MAIN, item="Bolt", quantity="100", to_bin="B-01")
    s.bom("Widget", ("Bolt", "2"), ("Nut", "3"))
    return s


def bin_stock(shop: Shop, item: str) -> list[str]:
    """What get_bin_stock says each place of Main Warehouse holds of the item, and its value."""
    out = shop.read("get_bin_stock", item=item, warehouse=MAIN)
    return out["text"].splitlines()[1:] if out["data"]["count"] else []


def bins_rows(card: dict) -> list[str]:
    return sorted(value for label, value in Shop.rows(card) if label == "Bins")


@pytest.mark.parametrize("outside", ["10", None], ids=["outside_stock_covers", "all_in_bins"])
def test_cancel_undoes_the_bins_of_the_completion(shop, outside):
    """With `outside`, 10 Widgets at 5.00 (50.00) were received outside bins first, enough to
    cover the cancel without touching a bin; without, every Widget sits in bin K-01. An order of 4
    Widgets completes all 4 into K-01, taking its 8 Bolt (8.00) from B-01 and its 12 Nut, value 6.00, from outside
    bins: 4 Widgets at 14.00, K-01 holding them at its share of the warehouse value. The cancel card says the
    Widgets leave K-01 and the Bolt go back into B-01, and its approval does just that: K-01 holds no Widget, B-01
    holds all 100 Bolt again, and each warehouse figure is as before the completion.

    Then the bins are used again: a new order of 3 Widgets completes 1 (3.50) and then 2 (7.00) into K-01,
    each taking its Bolt from B-01, and a move takes 2 Widgets out of K-01. Its cancel is refused with stock's
    bin-short words, since K-01 no longer holds what the newer completion put there. With one Widget moved back,
    K-01 holds 2: enough for the newer completion alone, but not for both, so the card is refused with the same
    words for the 3 Widgets both take out of K-01, and nothing is saved. Once the other is moved back, the card
    has one row for the 3 Widgets that leave K-01 and one for the 6 Bolt that go back into B-01; its approval undoes
    both completions, newest first, in their own bins, and every bin, warehouse quantity and value is back as after
    the first cancel."""
    widgets, binned = [], [f"{MAIN}, K-01: 4 each, value 14.00 USD"]
    if outside:
        shop.received("Widget", outside, "5.00")
        widgets = [f"{MAIN}, unassigned: 10 each, value 50.00 USD"]
        # a bin's value is its share of the warehouse's 64.00 for 14: 4/14 of it is 18.29, the rest 45.71
        binned = [f"{MAIN}, K-01: 4 each, value 18.29 USD", f"{MAIN}, unassigned: 10 each, value 45.71 USD"]
    number = shop.released("Widget", "4")
    done = shop.play("complete_work_order", order=number, good="4", bin="K-01",
                     components=[{"component": "Bolt", "bin": "B-01"}])
    assert done["data"]["value"] == "14.00"
    assert bin_stock(shop, "Widget") == binned
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 92 each, value 92.00 USD"]

    card = shop.card("cancel_work_order", order=number)
    assert bins_rows(card) == [f"4 each of Widget leave bin K-01 of {MAIN}.",
                               f"8 each of Bolt go back into bin B-01 of {MAIN}."]
    out = shop.approve(card)
    assert out["kind"] == "posted", out
    assert (out["data"]["value"], out["data"]["reversed"]) == ("14.00", 1)
    assert shop.order_row(number)["status"] == "cancelled"
    assert shop.held("Widget") == (("10", D("50.00")) if outside else ("0", D("0")))
    assert bin_stock(shop, "Widget") == widgets
    assert shop.held("Bolt") == ("100", D("100.00")) and shop.held("Nut") == ("100", D("50.00"))
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 100 each, value 100.00 USD"]
    assert bin_stock(shop, "Nut") == [f"{MAIN}, unassigned: 100 each, value 50.00 USD"]
    shop.verified()

    again = shop.released("Widget", "3")
    for good, value in (("1", "3.50"), ("2", "7.00")):
        done = shop.play("complete_work_order", order=again, good=good, bin="K-01",
                         components=[{"component": "Bolt", "bin": "B-01"}])
        assert done["data"]["value"] == value
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 94 each, value 94.00 USD"]
    assert shop.held("Bolt") == ("94", D("94.00")) and shop.held("Nut") == ("91", D("45.50"))
    shop.play("move_between_bins", warehouse=MAIN, item="Widget", quantity="2", from_bin="K-01")
    assert shop.held("Widget") == (("13", D("60.50")) if outside else ("3", D("10.50")))
    # outside: K-01's share of 60.50 for 13 is 1/13 of it, 4.65, the rest 55.85
    assert bin_stock(shop, "Widget") == ([f"{MAIN}, K-01: 1 each, value 4.65 USD",
                                          f"{MAIN}, unassigned: 12 each, value 55.85 USD"] if outside else
                                         [f"{MAIN}, K-01: 1 each, value 3.50 USD",
                                          f"{MAIN}, unassigned: 2 each, value 7.00 USD"])
    refused = shop.refused("cancel_work_order", order=again)
    assert (refused["code"], refused["text"]) == (
        "bin_short", f"This reversal takes 2 each of Widget out of bin K-01 of {MAIN}, where they went in; the bin "
        "now holds 1 each. Move them back into bin K-01 first, then reverse.")
    shop.play("move_between_bins", warehouse=MAIN, item="Widget", quantity="1", to_bin="K-01")
    # the newer completion takes 2 out of K-01 first; the older one's 1 is then more than K-01 still holds
    refused = shop.refused("cancel_work_order", order=again)
    assert (refused["code"], refused["text"]) == (
        "bin_short", f"This reversal takes 3 each of Widget out of bin K-01 of {MAIN}, where they went in; the bin "
        "now holds 2 each. Move them back into bin K-01 first, then reverse.")
    assert shop.order_row(again)["status"] == "released" and shop.completions(again) == 2
    assert shop.held("Widget") == (("13", D("60.50")) if outside else ("3", D("10.50")))
    # outside: K-01's share of 60.50 for 13 is 2/13 of it, 9.31, the rest 51.19
    assert bin_stock(shop, "Widget") == ([f"{MAIN}, K-01: 2 each, value 9.31 USD",
                                          f"{MAIN}, unassigned: 11 each, value 51.19 USD"] if outside else
                                         [f"{MAIN}, K-01: 2 each, value 7.00 USD",
                                          f"{MAIN}, unassigned: 1 each, value 3.50 USD"])
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 94 each, value 94.00 USD"]
    shop.play("move_between_bins", warehouse=MAIN, item="Widget", quantity="1", to_bin="K-01")

    card = shop.card("cancel_work_order", order=again)
    assert bins_rows(card) == [f"3 each of Widget leave bin K-01 of {MAIN}.",
                               f"6 each of Bolt go back into bin B-01 of {MAIN}."]
    out = shop.approve(card)
    assert out["kind"] == "posted", out
    assert (out["data"]["value"], out["data"]["reversed"]) == ("10.50", 2)
    assert shop.held("Widget") == (("10", D("50.00")) if outside else ("0", D("0")))
    assert bin_stock(shop, "Widget") == widgets
    assert shop.held("Bolt") == ("100", D("100.00")) and shop.held("Nut") == ("100", D("50.00"))
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 100 each, value 100.00 USD"]
    assert shop.balance(shop.main_account()) == D("150.00") + (D("50.00") if outside else D("0"))
    shop.verified()


@pytest.mark.parametrize("second", ["K-01", "K-02"], ids=["one_bin", "two_bins"])
def test_cancel_card_adds_up_the_bins_of_its_completions(shop, second):
    """An order of 4 Widgets completes 2 and then 2 more, value 7.00 each time, the first into K-01 and the second
    into `second`, each taking its 4 Bolt from B-01. The cancel card has one row for each item, bin and direction,
    with what both completions move there together, the very moves its approval makes: into one bin, the 4 Widgets
    leave K-01; into two, 2 leave K-01 and 2 leave K-02; either way the 8 Bolt go back into B-01. After the approval
    no bin holds a Widget, B-01 holds all 100 Bolt again, and each warehouse quantity and value is as before."""
    if second == "K-02":
        shop.play("add_bin", warehouse=MAIN, code="K-02")
    number = shop.released("Widget", "4")
    for place in ("K-01", second):
        done = shop.play("complete_work_order", order=number, good="2", bin=place,
                         components=[{"component": "Bolt", "bin": "B-01"}])
        assert done["data"]["value"] == "7.00"
    assert bin_stock(shop, "Widget") == ([f"{MAIN}, K-01: 4 each, value 14.00 USD"] if second == "K-01" else
                                         [f"{MAIN}, K-01: 2 each, value 7.00 USD",
                                          f"{MAIN}, K-02: 2 each, value 7.00 USD"])
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 92 each, value 92.00 USD"]

    card = shop.card("cancel_work_order", order=number)
    widgets = ([f"4 each of Widget leave bin K-01 of {MAIN}."] if second == "K-01" else
               [f"2 each of Widget leave bin K-01 of {MAIN}.", f"2 each of Widget leave bin K-02 of {MAIN}."])
    assert bins_rows(card) == sorted([*widgets, f"8 each of Bolt go back into bin B-01 of {MAIN}."])
    out = shop.approve(card)
    assert out["kind"] == "posted", out
    assert (out["data"]["value"], out["data"]["reversed"]) == ("14.00", 2)
    assert shop.held("Widget") == ("0", D("0")) and bin_stock(shop, "Widget") == []
    assert shop.held("Bolt") == ("100", D("100.00")) and shop.held("Nut") == ("100", D("50.00"))
    assert bin_stock(shop, "Bolt") == [f"{MAIN}, B-01: 100 each, value 100.00 USD"]
    assert shop.balance(shop.main_account()) == D("150.00")
    shop.verified()


def test_cancel_queries_each_of_fifty_completions_once_per_plan(shop):
    """Test 1. Count voucher reads to cancel fifty completions, including those with no posting.

    The Washers cost one cent in total, so only one completion has book lines and the card fits the limit.
    """
    shop.stock_item("Washer")
    shop.received("Washer", "50", "0.0002")
    shop.play("move_between_bins", warehouse=MAIN, item="Washer", quantity="50", to_bin="B-01")
    shop.bom("Widget", ("Washer", "1"))
    number = shop.released("Widget", "50")
    vouchers = set()
    for _ in range(50):
        done = shop.play("complete_work_order", order=number, good="1", bin="K-01",
                         components=[{"component": "Washer", "bin": "B-01"}])
        vouchers.add(done["data"]["voucher_id"])
    assert len(vouchers) == 50
    assert shop.postings("mfg_completion") == 1

    lookups = Counter()

    def count_voucher_lookup(conn, cursor, statement, parameters, context, executemany):
        if (statement.startswith("SELECT stock_ledger_entry.id,")
                and "stock_ledger_entry.reverses_entry_id IS NULL" in statement):
            if isinstance(parameters, dict):
                hit = parameters.get("voucher_type_1") == "mfg_completion" and parameters.get("voucher_id_1") in vouchers
                voucher = parameters.get("voucher_id_1")
            else:  # file books bind by position, not by name
                voucher = next((p for p in parameters if p in vouchers), None)
                hit = voucher is not None and "mfg_completion" in parameters
            if hit:
                lookups[voucher] += 1

    event.listen(shop.engine, "before_cursor_execute", count_voucher_lookup)
    try:
        card = shop.card("cancel_work_order", order=number)
        card_lookups = lookups.copy()
        lookups.clear()
        out = shop.approve(card)
    finally:
        event.remove(shop.engine, "before_cursor_execute", count_voucher_lookup)

    assert out["kind"] == "posted", out
    assert (out["data"]["value"], out["data"]["reversed"]) == ("0.01", 50)
    assert shop.order_row(number)["status"] == "cancelled"
    assert shop.held("Widget") == ("0", D("0"))
    assert bin_stock(shop, "Washer") == [f"{MAIN}, B-01: 50 each, value 0.01 USD"]
    assert shop.postings("mfg_completion:reversal") == 1
    assert (sum(card_lookups.values()), sum(lookups.values())) == (100, 200)
    assert card_lookups == {voucher: 2 for voucher in vouchers}
    assert lookups == {voucher: 4 for voucher in vouchers}


def test_cancel_preview_read_set_covers_the_newer_completions_bins(shop):
    """Test 2. The older completion uses unassigned stock, the newer uses bins, and each absorbs $1 per Widget."""
    shop.received("Bolt", "2", "1.00")
    shop.play("add_work_center", name="Mill", hour_rate="60.00", expense_account="6200")
    shop.play("mfg_bom_save", finished_item="Widget", warehouse=MAIN,
              lines=[{"component": "Bolt", "qty": "2"}, {"component": "Nut", "qty": "3"}],
              operations=[{"operation": "Mill", "work_center": "Mill", "minutes": "1"}])
    number = shop.released("Widget", "3")
    older = shop.play("complete_work_order", order=number, good="1")["data"]["voucher_id"]
    newer = shop.play("complete_work_order", order=number, good="2", bin="K-01",
                      components=[{"component": "Bolt", "bin": "B-01"}])["data"]["voucher_id"]

    entry_count = shop.entries()
    with read_only(shop.engine) as conn:
        ctx = shop.ctx(conn)
        preview = call_service(ctx, "manufacturing", "stock.preview_reverse_consumed", {
            "original": {"voucher_type": "mfg_completion", "voucher": older},
            "reversed_first": [{"voucher_type": "mfg_completion", "voucher": newer}],
            "reversal_date": ctx.today.isoformat(),
        })
        cancel_rows = read_set_cancel(ctx, CancelWorkOrder(order=number))
        bin_rows = set()
        for item, code in (("Bolt", "B-01"), ("Widget", "K-01")):
            bin_id, held_id = conn.execute(select(stock.bin.c.id, stock.bin_stock.c.id)
                .join(stock.bin_stock, stock.bin_stock.c.bin_id == stock.bin.c.id)
                .where(stock.bin.c.warehouse_id == shop.ids[MAIN], stock.bin.c.code == code,
                       stock.bin_stock.c.item_id == shop.ids[item])).one()
            bin_rows.update([("stock_bin", bin_id), ("stock_bin_stock", held_id)])
        account = conn.execute(select(stock.warehouse.c.account_id)
                               .where(stock.warehouse.c.id == shop.ids[MAIN])).scalar_one()

    assert shop.entries() == entry_count
    assert {(e["item"], e["direction"], e["qty"], e["value"]) for e in preview["mirror_entries"]} == {
        (shop.ids["Bolt"], "in", "2", "2.00"), (shop.ids["Nut"], "in", "3", "1.50"),
        (shop.ids["Widget"], "out", "1", "4.50"),
    }
    assert len(preview["mirror_entries"]) == 3
    assert preview["contribution"] == [{"account": account, "net": "-1.00", "currency": "USD"}]
    assert bin_rows | {("mfg_work_order_completion", older), ("mfg_work_order_completion", newer)} <= set(cancel_rows)
    assert bin_rows <= {tuple(row) for row in preview["read_set"]}
