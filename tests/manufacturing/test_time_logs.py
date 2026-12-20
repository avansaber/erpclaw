"""Manufacturing scenarios for frozen operation modes and logged work-center cost."""
from pathlib import Path
import re

import pytest
from sqlalchemy import select

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_manufacturing import tables as t
from erpclaw_stock import tables as stock

from test_operation_cost import Works, ops
from work_order_books import D, MAIN, Shop


@pytest.fixture
def shop(engine):
    books = Works(engine, "Part", "Widget")
    books.received("Part", "30", "10.00")
    books.play("add_work_center", name="Mill", hour_rate="60.00", expense_account="6200")
    books.play("add_work_center", name="Assembly", hour_rate="90.00", expense_account="6210")
    return books


def bill(shop, *, fixed=False):
    return {
        "finished_item": "Widget", "warehouse": MAIN, "lines": [{"component": "Part", "qty": "1"}],
        "operations": [{"operation": "Mill", "work_center": "Mill", "minutes": "30"},
                       {"operation": "Assemble", "work_center": "Assembly", "mode": "actual",
                        "minutes": "60" if fixed else "20", "fixed_time": fixed}],
    }


@pytest.fixture
def order(shop):
    shop.play("mfg_bom_save", **bill(shop))
    return shop.released("Widget", "10")


def log(shop, order, minutes, good, operation="Assemble"):
    return shop.play("record_time_log", order=order, operation=operation, minutes=minutes, good=good)


def logs(shop, order):
    return shop.read("list_time_logs", order=order)["data"]


def assembly_credit(shop, completion):
    return sum((credit for account, _, _, credit in
                shop.posting("mfg_completion", completion["data"]["voucher_id"]) if account == "6210"), D(0))


def test_actual_share_over_two_partials_sums_to_logged_cost(shop):
    """Tests 1, 9 and 12. Mixed modes, repeat approval, report, stock and named ledger accounts."""
    duplicate = bill(shop)
    cut = {**duplicate["operations"][1], "operation": "Cut", "sequence": 1}
    duplicate["operations"] = [cut, cut]
    assert shop.refused("mfg_bom_save", **duplicate)["code"] == "mfg_operation_ambiguous"
    save = shop.card("mfg_bom_save", **bill(shop))
    assert [line.rsplit(" ", 1)[-1] for line in ops(save)] == ["planned", "actual"]
    shop.approve(save)
    for result in (shop.read("get_bom", item="Widget")["data"],
                   shop.read("list_boms")["data"]["boms"][0]):
        assert [op["mode"] for op in result["operations"]] == ["planned", "actual"]
        assert result["operation_modes"] == ["planned", "actual"]

    number = shop.order("Widget", "10")
    args = dict(order=number, operation=2, minutes="200", good="6")
    draft = shop.refused("record_time_log", **args)
    assert (draft["code"], draft["text"]) == (
        "mfg_not_released", f"Work order {number} is not released; release it first.")
    release = shop.card("release_work_order", order=number)
    assert [line.rsplit(" ", 1)[-1] for line in ops(release)] == ["planned", "actual"]
    assert dict(shop.rows(release))["Operation cost"] == (
        "600.00 USD planned for the order. Actual operations use logged cost.")
    shop.approve(release)
    for fields, code in [({"order": "missing"}, "order_unknown"),
                         ({"operation": "missing"}, "mfg_operation_unknown"),
                         ({"minutes": "0"}, "mfg_bad_minutes"), ({"good": "0"}, "bad_quantity"),
                         ({"operation": "Mill", "good": "11"}, "mfg_log_too_many")]:
        refused = shop.refused("record_time_log", **(args | fields))
        assert refused["code"] == code
    assert logs(shop, number)["logs"] == []

    entries = shop.entries()
    card = shop.card("record_time_log", **args)
    assert card["fields"] == args
    rows = dict(shop.rows(card))
    assert rows["Mode"] == "actual" and "90.00 USD" in rows["Frozen rate"]
    assert rows["Minutes"] == "200" and rows["Good units"] == "6"
    assert rows["Logged cost"] == "300.00 USD" and rows["Total logged cost"] == "300.00 USD"
    assert shop.needs(card) == {}
    first_log = shop.approve(card)
    assert first_log["kind"] == "posted" and first_log["ledger"] == []
    assert shop.approve(card)["data"] == first_log["data"]
    planned_log = shop.card("record_time_log", order=number, operation="Mill", minutes="600", good="10")
    assert "This operation uses planned cost for finished goods." in planned_log["warnings"]
    assert shop.approve(planned_log)["data"]["cost"] == "600.00"
    assert shop.entries() == entries

    inventory = shop.main_account()
    first = shop.card("complete_work_order", order=number, good="4")
    assert shop.needs(first)["amount"] == "360.00"
    assert "2. Assemble on Assembly: 200.00 USD, from 4 of 6 logged good units still available" in ops(first)
    first = shop.approve(first)
    assert shop.posting("mfg_completion", first["data"]["voucher_id"]) == [
        (inventory, "stock", D("360.00"), D(0)), (inventory, "stock", D(0), D("40.00")),
        ("6200", None, D(0), D("120.00")), ("6210", None, D(0), D("200.00"))]

    log(shop, number, "100", "4")
    second = shop.play("complete_work_order", order=number, good="6", scrapped="1")
    assert shop.posting("mfg_completion", second["data"]["voucher_id"]) == [
        (inventory, "stock", D("500.00"), D(0)), (inventory, "stock", D(0), D("70.00")),
        ("6200", None, D(0), D("180.00")), ("6210", None, D(0), D("250.00"))]
    assert shop.held("Widget") == ("10", D("860.00"))
    assert (shop.on("6200"), shop.on("6210"), shop.balance(inventory)) == (D("-300"), D("-450"), D("1050"))
    shown = logs(shop, number)
    assert [(r["operation"], r["minutes"], r["good"], r["cost"]) for r in shown["logs"]] == [
        ("Assemble", "200", "6", "300.00"), ("Mill", "600", "10", "600.00"), ("Assemble", "100", "4", "150.00")]
    assert [(r["operation"], r["minutes"], r["good"], r["cost"]) for r in shown["totals"]] == [
        ("Mill", "600", "10", "600.00"), ("Assemble", "300", "10", "450.00")]
    line = shop.traveler(number).references[-1]
    mill, assembly = line.split("; ")
    assert all(s in mill for s in ("planned", "300 minutes", "300.00 USD planned", "600 minutes logged",
                                    "600.00 USD logged", "300.00 USD absorbed"))
    assert all(s in assembly for s in ("actual", "200 minutes", "300.00 USD planned", "300 minutes logged",
                                        "450.00 USD logged", "450.00 USD absorbed"))
    open_orders = shop.read("get_report", report="mfg_open_orders")
    assert "600.00 USD planned, 450.00 USD actual logged, 750.00 USD absorbed" in open_orders["text"]
    report = open_orders["data"]["rows"][0]
    assert (report["operations_planned"], report["operations_logged"], report["operations_absorbed"]) == (
        "600.00", "450.00", "750.00")
    cogs = shop.net("cost_of_goods_sold")
    sale = shop.play("create_sales_order", customer="Acme Corporation", delivery_date="2026-12-31",
                     items=[{"item": "Widget", "quantity": "1"}])["data"]["number"]
    shop.play("deliver_order", order=sale)
    assert shop.held("Widget") == ("9", D("770.00"))
    assert shop.balance(inventory) == D("960.00")
    assert shop.net("cost_of_goods_sold") - cogs == D("90.00")

    shop.stock_item("Parent")
    shop.play("mfg_bom_save", finished_item="Parent", warehouse=MAIN,
              lines=[{"component": "Widget", "qty": "2"}],
              operations=[{"operation": "Fit", "work_center": "Mill", "minutes": "6"}])
    assert shop.read("get_bom", item="Parent")["data"]["operation_modes"] == ["planned"]
    parent = shop.released("Parent", "1")
    assert shop.play("complete_work_order", order=parent, good="1")["data"]["value"] == "186.00"
    assert shop.held("Parent") == ("1", D("186.00")) and shop.held("Widget") == ("7", D("590.00"))
    assert shop.on("6210") == D("-450.00")
    checklist = shop.read("run_year_end_checklist", year=2026)["data"]
    assert next(item for item in checklist["items"] if item["name"] == "stock") == {
        "name": "stock", "pass": True, "figure": "966.00 = 966.00"}
    shop.verified()


def test_operation_choices_round_trip_past_names_that_look_like_labels(shop):
    shop.play("add_work_center", name="Press", hour_rate="600000000000000", expense_account="6200")
    shop.play("mfg_bom_save", **(bill(shop) | {"operations": [
        {"sequence": 1, "operation": "Cut", "work_center": "Mill", "minutes": "1"},
        {"sequence": 1, "operation": "Polish", "work_center": "Assembly", "minutes": "1"},
        {"sequence": 2, "operation": "1. Cut", "work_center": "Press", "minutes": "0.0001", "mode": "actual"},
    ]}))
    number = shop.released("Widget", "10")
    fields = dict(order=number, minutes="60", good="1")
    refused = shop.refused("record_time_log", operation=1, **fields)
    assert (refused["code"], refused["field"]) == ("mfg_operation_ambiguous", "operation")
    assert [choice["label"] for choice in refused["choices"]] == [
        "1. Cut on Mill (line 1)", "1. Polish on Assembly (line 2)"]
    for choice, cost in zip(refused["choices"], ["60.00", "90.00"], strict=True):
        posted = shop.play("record_time_log", **fields, **choice["fields"])
        assert posted["data"]["cost"] == cost
    assert [r["operation"] for r in logs(shop, number)["logs"]] == ["Cut", "Polish"]

    entries = shop.entries()
    press = dict(order=number, operation="1. Cut", good="1")
    too_large = shop.refused("record_time_log", minutes="10000000000000", **press)
    assert too_large["code"] == "mfg_log_cost_too_large"
    valid = shop.play("record_time_log", minutes="99.9999", **press)
    assert valid["data"]["cost"] == "999999000000000.00"
    assert valid["data"]["operation"] == "1. Cut"
    too_large = shop.refused("record_time_log", minutes="0.0001", **press)
    assert too_large["code"] == "mfg_log_cost_too_large"
    assert [r["cost"] for r in logs(shop, number)["logs"]] == ["60.00", "90.00", "999999000000000.00"]
    assert shop.entries() == entries


def test_actual_mode_takes_no_planned_fallback(shop, order):
    """Test 2. The first receipt has no actual share. Later logged units are available to the next receipt."""
    first = shop.play("complete_work_order", order=order, good="3")
    assert first["data"]["value"] == "120.00" and assembly_credit(shop, first) == 0
    log(shop, order, "90", "3")
    second = shop.play("complete_work_order", order=order, good="3")
    assert second["data"]["value"] == "255.00" and assembly_credit(shop, second) == D("135.00")
    shop.verified()


def test_logged_cost_uses_the_frozen_rate(shop, order):
    """Test 3. A rate change affects the work center and leaves the order's rate in use."""
    revised = bill(shop)
    revised["operations"][1]["mode"] = "planned"
    save = shop.card("mfg_bom_save", **revised)
    assert ops(save) == ["1. Mill on Mill: 30 minutes for one unit",
                         "2. Assemble on Assembly: 20 minutes for one unit"]
    assert ("Change", "2. Assemble costing: actual to planned") in shop.rows(save)
    shop.approve(save)
    assert shop.read("get_bom", item="Widget")["data"]["operation_modes"] == ["planned", "planned"]
    shop.play("change_work_center", work_center="Assembly", hour_rate="120.00")
    card = shop.card("record_time_log", order=order, operation="Assemble", minutes="60", good="2")
    assert dict(shop.rows(card))["Mode"] == "actual"
    assert shop.approve(card)["data"]["cost"] == "90.00"
    assert "90.00 USD an hour" in shop.traveler(order).references[-1]


def test_a_log_after_the_last_completion_posts_nothing(shop, order):
    """Test 4. Late cost is visible but stays in the work center's account."""
    log(shop, order, "200", "6")
    assert assembly_credit(shop, shop.play("complete_work_order", order=order, good="10")) == D("300.00")
    entries = shop.entries()
    before = shop.held("Widget"), shop.on("6210")
    card = shop.card("record_time_log", order=order, operation="Assemble", minutes="60", good="4")
    assert any("stays in the work center's account" in warning for warning in card["warnings"])
    assert shop.approve(card)["ledger"] == []
    assert shop.entries() == entries and (shop.held("Widget"), shop.on("6210")) == before
    line = shop.traveler(order).references[-1]
    assert "390.00 USD logged" in line and "90.00 USD unabsorbed" in line
    refused = shop.refused("record_time_log", order=order, operation="Assemble", minutes="1", good="1")
    assert (refused["code"], refused["text"]) == (
        "mfg_log_too_many", f"Only 0 more good units can be logged on work order {order}.")


@pytest.mark.parametrize("before_close", ["10", "8"])
def test_short_close_strands_the_unabsorbed_logged_cost(shop, order, before_close):
    """Tests 5 and 11. Closing stops absorption and a later log can fill the remaining allowance."""
    log(shop, order, "400" if before_close == "10" else "320", before_close)
    receipt = shop.play("complete_work_order", order=order, good="6")
    assert assembly_credit(shop, receipt) == D("360.00")
    entries = shop.entries()
    assert shop.play("close_work_order", order=order)["ledger"] == []
    if before_close == "8":
        assert log(shop, order, "80", "2")["ledger"] == []
    assert shop.entries() == entries and shop.on("6210") == D("-360.00")
    assert shop.held("Widget") == ("6", D("600.00"))
    assert "600.00 USD logged, 360.00 USD absorbed, 240.00 USD unabsorbed" in shop.traveler(order).references[-1]
    assert shop.open_orders()["rows"] == []
    shop.verified()


def test_cancel_reverses_actual_shares_and_keeps_the_logs(shop, order):
    """Test 6. The cancel restores both absorbed totals, stock, and the work-center accounts."""
    log(shop, order, "200", "6")
    receipt = shop.play("complete_work_order", order=order, good="4")
    assert assembly_credit(shop, receipt) == D("200.00")
    before_cancel = logs(shop, order)
    shop.play("cancel_work_order", order=order)
    assert shop.held("Widget") == ("0", D(0)) and shop.held("Part") == ("30", D("300.00"))
    assert shop.on("6200") == shop.on("6210") == 0
    assert shop.balance(shop.main_account()) == D("300.00")
    assert logs(shop, order) == before_cancel
    x = t.work_order_operation
    with shop.engine.connect() as conn:
        assert conn.execute(select(x.c.absorbed, x.c.absorbed_units)).all() == [("0.00", "0")] * 2
    refused = shop.refused("record_time_log", order=order, operation=2, minutes="1", good="1")
    assert (refused["code"], refused["text"]) == (
        "mfg_order_cancelled", f"Work order {order} is cancelled; time cannot be logged on it.")
    shop.verified()


@pytest.mark.parametrize(("minutes", "good", "partials", "credits"),
                         [("90", "10", ["4", "6"], ["54.00", "81.00"]),
                          ("1.005", "4", ["1", "1", "2"], ["0.38", "0.38", "0.75"])])
def test_fixed_time_actual_operation_enters_once(shop, minutes, good, partials, credits):
    """Tests 7 and 10. The fixed-time memo is frozen once and the last logged unit takes the remaining cents."""
    shop.play("mfg_bom_save", **bill(shop, fixed=True))
    number = shop.released("Widget", "10")
    assert shop.frozen(number)[1][6] == "90.00"
    actual = log(shop, number, minutes, good)["data"]["cost"]
    taken = [assembly_credit(shop, shop.play("complete_work_order", order=number, good=units)) for units in partials]
    assert taken == list(map(D, credits))
    assert sum(taken) == D(actual)
    assert shop.frozen(number)[1][6] == "90.00"
    shop.verified()


def test_a_log_between_card_and_approval_refuses_the_completion(shop, order):
    """Test 8. A new log makes an already displayed completion stale."""
    old = shop.card("complete_work_order", order=order, good="4")
    entries = shop.entries()
    log(shop, order, "200", "6")
    result = shop.approve(old)
    assert result["kind"] == "card" and result["replaces"] and result["card_id"] != old["card_id"]
    assert shop.entries() == entries and shop.completions(order) == 0
    assert shop.needs(result)["amount"] == "360.00"
    assert assembly_credit(shop, shop.approve(result)) == D("200.00")


def test_logs_take_no_person_and_no_rate():
    """Test 9. The input schema accepts only the four fields used by the shop."""
    import erpclaw_manufacturing as app

    path = Path(app.__file__).with_name("contracts") / "time_log.py"
    assert path.is_file(), path.name
    assert not re.search(r"(?<![a-z])(?:persons?|employees?|wages?|pay[ _-]?rates?)(?![a-z])",
                         path.read_text(), re.IGNORECASE)
    load_plugins()
    assert set(REGISTRY.contracts["record_time_log"].input_model.model_fields) == {
        "order", "operation", "minutes", "good"}


@pytest.mark.parametrize("field", ["lot", "serial", None], ids=["lot", "serial", "untracked-bin"])
def test_finished_lot_is_stored_on_the_completion(engine, field):
    """Test 13. The completion and traveler use stock tracking even when a bin label starts with Lot."""
    shop = Shop(engine, "Part")
    item = "Widget" if field else "Lot Widget"
    shop.stock_item(item, **({f"{field}_tracked": True} if field else {}))
    shop.play("add_bin", warehouse=MAIN, code="B-01")
    units = "9" if field == "serial" else "1"
    shop.received("Part", units, "10.00")
    shop.bom(item, ("Part", "1"))
    number = shop.released(item, units)
    mark = "Widget-42"
    receipt = shop.play("complete_work_order", order=number, good="1", bin="B-01",
                        **({field: mark} if field else {}))
    voucher = receipt["data"]["voucher_id"]
    with engine.connect() as conn:
        saved = conn.execute(select(t.work_order_completion).where(
            t.work_order_completion.c.id == voucher)).mappings().one()
        ledger = stock.entry
        line = ledger.c.voucher_id == voucher, ledger.c.item_id == shop.ids[item]
        if field:
            tracking = stock.lot if field == "lot" else stock.serial
            number_on_entry = conn.execute(select(tracking.c.number).join(
                ledger, tracking.c.id == ledger.c[f"{field}_id"]
            ).where(*line)).scalar_one()
            assert saved[field] == number_on_entry == mark
        else:
            assert conn.execute(select(ledger.c.lot_id, ledger.c.serial_id).where(*line)).one() == (None, None)
            assert (saved["lot"], saved["serial"]) == (None, None)
            assert {"lot", "serial"}.isdisjoint(receipt["data"])
    references = shop.traveler(number).references
    if field:
        assert any(mark in ref for ref in references)
    else:
        assert all("Widget @ B-01" not in ref for ref in references)
    if field == "serial":
        entries = [f"1. serial {mark}"]
        for n in range(2, 10):
            serial = f"Widget-{n}-" + "A" * 50
            shop.play("complete_work_order", order=number, good="1", serial=serial)
            entries.append(f"{n}. serial {serial}")
        assert shop.traveler(number).references[-1] == (
            "Finished cost so far: 90.00 USD; finished tracking: " + "; ".join(entries[:6]) + "; 3 more")
    shop.verified()
