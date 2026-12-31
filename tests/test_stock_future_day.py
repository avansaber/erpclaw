"""No stock movement is dated after today: each action that writes a stock entry refuses such a day on its card and
again at the commit, with the code future_date. Books that already hold an entry dated after today get it back: its
undo takes the entry's own day, and an entry undone on its own day no longer blocks an earlier day."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-10-01"
AHEAD = "2027-10-01"
FUTURE = "A stock movement can't be dated in the future."


@pytest.fixture
def books(monkeypatch):
    """Books in USD, today 1 Oct 2026, one place for goods, 13 Widgets on hand worth 529.99."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        post(eng, owner, "set_up_company", {
            "name": "Future Day Test Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-09-01"})
        post(eng, owner, "add_supplier", {"name": "Supco"})
        post(eng, owner, "add_customer", {"name": "Alpha LLC"})
        post(eng, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "stock"})
        post(eng, owner, "record_opening_stock", {"lines": [
            {"item": "Widget", "warehouse": "Main Warehouse", "quantity": "10", "rate": "40.00"}]})
        post(eng, owner, "record_goods_received", {"supplier": "Supco", "date": "2026-09-10", "lines": [
            {"item": "Widget", "quantity": "3", "rate": "43.33"}]})
        assert on_hand(eng, owner) == ("13", "529.99")
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def refused(eng, owner, action, fields):
    got = door.act(eng, action, fields, owner)
    assert got["kind"] != "card", got
    return got


def on_hand(eng, owner):
    """The Widget's quantity and value in Main Warehouse, as the stock list gives them."""
    got = door.act(eng, "list_stock", {"item": "Widget"}, owner)
    assert got["kind"] == "read", got
    figures = {a["what"]: a["value"] for a in got["amounts"] if a["of"] == "Widget @ Main Warehouse"}
    return figures["on_hand"], figures["value"]


def inventory_on(eng, day):
    """The books' inventory accounts on a day: every line of every posting dated on it or before."""
    from decimal import Decimal
    from sqlalchemy import text
    with eng.connect() as conn:
        rows = conn.execute(text(
            "select l.functional_debit, l.functional_credit from ledger_entry l join account a on a.id = l.account_id"
            " join posting p on p.id = l.posting_id where a.account_type = 'stock' and p.posting_date <= :day"),
            {"day": day}).all()
    return str(sum((Decimal(str(d or 0)) - Decimal(str(c or 0)) for d, c in rows), Decimal("0.00")))


def sell_one(eng, owner):
    return post(eng, owner, "create_invoice", {"customer": "Alpha LLC", "submit": True,
                                              "items": [{"item": "Widget", "quantity": "1", "no_tax": True}]})


def last_delivery(eng):
    from sqlalchemy import text
    with eng.connect() as conn:
        return conn.execute(text("select number from stock_goods_received order by number desc")).scalars().first()


def test_a_delivery_a_year_ahead_is_refused_and_the_sale_of_today_posts(books):
    eng, owner = books
    # 1. "Received 1 Widget from Supco at 40.00" with the date a year ahead: refused before any card
    got = refused(eng, owner, "record_goods_received", {
        "supplier": "Supco", "date": AHEAD, "lines": [{"item": "Widget", "quantity": "1", "rate": "40.00"}]})
    assert got["code"] == "future_date", got
    assert got["text"] == FUTURE
    assert on_hand(eng, owner) == ("13", "529.99")
    # 2. the invoice for 1 Widget today posts
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_books_that_hold_a_delivery_a_year_ahead_undo_it_today(books, monkeypatch):
    eng, owner = books
    # books written before the rule: the delivery a year ahead was taken
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    post(eng, owner, "record_goods_received", {
        "supplier": "Supco", "date": AHEAD, "lines": [{"item": "Widget", "quantity": "1", "rate": "40.00"}]})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    assert on_hand(eng, owner) == ("14", "569.99")
    number = last_delivery(eng)
    got = refused(eng, owner, "create_invoice", {"customer": "Alpha LLC", "submit": True,
                                                "items": [{"item": "Widget", "quantity": "1", "no_tax": True}]})
    assert got["code"] == "backdated", got
    # the undo of the delivery, asked today with no date, takes the delivery's own day and says so on the card
    card, posted = post(eng, owner, "reverse_goods_received", {"delivery": number})
    assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == [AHEAD], card
    assert any(number in f["text"] and "after today" in f["text"] for f in card["filled_in"]), card
    assert on_hand(eng, owner) == ("13", "529.99")
    # the delivery and its undo stand on one day: the books show 529.99 on each day, before it and after it
    assert (inventory_on(eng, TODAY), inventory_on(eng, AHEAD)) == ("529.99", "529.99")
    # the entry and its undo no longer block today: the sale posts
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_each_stock_action_refuses_a_day_ahead(books):
    eng, owner = books
    post(eng, owner, "add_warehouse", {"name": "Shop"})
    _, off = post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken"})
    post(eng, owner, "record_bill", {"supplier": "Supco", "lines": [{"account": "6300", "amount": "10.00"}]})
    from sqlalchemy import text
    with eng.connect() as conn:
        write_off = conn.execute(text("select number from stock_voucher where kind = 'write_off'")).scalar_one()
        bill = conn.execute(text("select number from purchase_bill")).scalar_one()
    asks = [
        ("record_goods_received", {"supplier": "Supco", "lines": [{"item": "Widget", "quantity": "1",
                                                                   "rate": "40.00"}]}),
        ("record_stock_count", {"lines": [{"item": "Widget", "counted": "12"}]}),
        ("write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken"}),
        ("move_stock", {"source": "Main Warehouse", "target": "Shop", "lines": [{"item": "Widget",
                                                                                "quantity": "1"}]}),
        ("cancel_stock_movement", {"document": write_off}),
        ("add_landed_cost", {"receipts": [last_delivery(eng)], "charge": "10.00", "bill": bill}),
    ]
    codes = {}
    for action, fields in asks:
        got = door.act(eng, action, dict(fields, date=AHEAD), owner)
        codes[action] = (got.get("code"), got.get("text"))
    assert codes == {action: ("future_date", FUTURE) for action, _ in asks}
    assert on_hand(eng, owner) == ("12", "489.22")


def test_opening_stock_of_books_that_start_after_today_is_refused(monkeypatch):
    """Opening stock is dated when the books start, so books that start after today take it on that day. (A new
    start is never after today; the clock of these books goes back a month after their setup.)"""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-01")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        post(eng, owner, "set_up_company", {
            "name": "Future Day Test Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-11-01"})
        post(eng, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "stock"})
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        lines = [{"item": "Widget", "warehouse": "Main Warehouse", "quantity": "10", "rate": "40.00"}]
        got = refused(eng, owner, "record_opening_stock", {"lines": lines})
        assert (got["code"], got["text"]) == ("future_date", FUTURE), got
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-01")
        post(eng, owner, "record_opening_stock", {"lines": lines})
        assert on_hand(eng, owner) == ("10", "400.00")
    finally:
        drop_everything(eng)
        eng.dispose()


def test_kits_and_work_orders_refuse_a_day_ahead(books):
    eng, owner = books
    post(eng, owner, "switch_on_plugin", {"plugin": "manufacturing"})
    post(eng, owner, "add_item", {"name": "Kit A", "unit": "each", "price": "250.00", "kind": "stock"})
    post(eng, owner, "mfg_bom_save", {"finished_item": "Kit A", "warehouse": "Main Warehouse",
                                      "lines": [{"component": "Widget", "qty": "1"}]})
    post(eng, owner, "create_work_order", {"item": "Kit A", "quantity": "2"})
    post(eng, owner, "release_work_order", {"order": "WO-2026-00001"})
    post(eng, owner, "build_kit", {"item": "Kit A", "quantity": "1", "warehouse": "Main Warehouse"})
    asks = [
        ("build_kit", {"item": "Kit A", "quantity": "1", "warehouse": "Main Warehouse"}),
        ("unbuild_kit", {"build": "KB-2026-00001", "quantity": "1"}),
        ("complete_work_order", {"order": "WO-2026-00001", "good": "1"}),
    ]
    codes = {}
    for action, fields in asks:
        got = door.act(eng, action, dict(fields, date=AHEAD), owner)
        codes[action] = (got.get("code"), got.get("text"))
    assert codes == {action: ("future_date", FUTURE) for action, _ in asks}
    assert on_hand(eng, owner) == ("12", "489.22")


def test_the_commit_refuses_a_day_that_is_ahead_when_the_yes_comes(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    card = door.act(eng, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                             "date": AHEAD}, owner)
    assert card["kind"] == "card", card
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    got = door.approve(eng, card["card_id"], card["digest"], owner)
    assert got["kind"] != "posted", got
    assert got.get("code") == "future_date", got
    assert on_hand(eng, owner) == ("13", "529.99")


def test_books_that_hold_a_write_off_a_year_ahead_cancel_it_today(books, monkeypatch):
    eng, owner = books
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken", "date": AHEAD})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    from sqlalchemy import text
    with eng.connect() as conn:
        number = conn.execute(text("select number from stock_voucher where kind = 'write_off'")).scalar_one()
    assert refused(eng, owner, "record_stock_count", {"lines": [{"item": "Widget", "counted": "13"}]})[
        "code"] == "backdated"
    card, _ = post(eng, owner, "cancel_stock_movement", {"document": number})
    assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == [AHEAD], card
    assert on_hand(eng, owner) == ("13", "529.99")
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_undo_then_the_same_delivery_again(books):
    eng, owner = books
    lines = [{"item": "Widget", "quantity": "1", "rate": "40.00"}]
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines})
    assert on_hand(eng, owner) == ("14", "569.99")
    post(eng, owner, "reverse_goods_received", {"delivery": last_delivery(eng)})
    assert on_hand(eng, owner) == ("13", "529.99")
    assert refused(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines, "date": AHEAD})[
        "code"] == "future_date"
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines})
    assert on_hand(eng, owner) == ("14", "569.99")


def test_undo_of_a_delivery_a_year_ahead_then_the_same_delivery_today(books, monkeypatch):
    eng, owner = books
    lines = [{"item": "Widget", "quantity": "1", "rate": "40.00"}]
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines, "date": AHEAD})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    post(eng, owner, "reverse_goods_received", {"delivery": last_delivery(eng)})
    assert on_hand(eng, owner) == ("13", "529.99")
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines})
    assert on_hand(eng, owner) == ("14", "569.99")


def test_books_that_hold_a_freight_a_year_ahead_undo_it_today(books, monkeypatch):
    eng, owner = books
    post(eng, owner, "record_bill", {"supplier": "Supco", "lines": [{"account": "6300", "amount": "10.00"}]})
    from sqlalchemy import text
    with eng.connect() as conn:
        bill = conn.execute(text("select number from purchase_bill")).scalar_one()
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    post(eng, owner, "add_landed_cost", {"receipts": [last_delivery(eng)], "charge": "10.00", "bill": bill,
                                         "date": AHEAD})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    assert on_hand(eng, owner) == ("13", "539.99")
    with eng.connect() as conn:
        number = conn.execute(text("select number from stock_landed_cost")).scalar_one()
    card, _ = post(eng, owner, "reverse_landed_cost", {"landed_cost": number})
    assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == [AHEAD], card
    assert on_hand(eng, owner) == ("13", "529.99")
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_books_that_hold_a_work_order_completion_a_year_ahead_cancel_it_today(books, monkeypatch):
    eng, owner = books
    post(eng, owner, "switch_on_plugin", {"plugin": "manufacturing"})
    post(eng, owner, "add_item", {"name": "Kit A", "unit": "each", "price": "250.00", "kind": "stock"})
    post(eng, owner, "mfg_bom_save", {"finished_item": "Kit A", "warehouse": "Main Warehouse",
                                      "lines": [{"component": "Widget", "qty": "1"}]})
    post(eng, owner, "create_work_order", {"item": "Kit A", "quantity": "2"})
    post(eng, owner, "release_work_order", {"order": "WO-2026-00001"})
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    post(eng, owner, "complete_work_order", {"order": "WO-2026-00001", "good": "1", "date": AHEAD})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    assert on_hand(eng, owner)[0] == "12"
    card, _ = post(eng, owner, "cancel_work_order", {"order": "WO-2026-00001"})
    assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == [AHEAD], card
    assert any("WO-2026-00001" in f["text"] and "after today" in f["text"] for f in card["filled_in"]), card
    assert on_hand(eng, owner) == ("13", "529.99")
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_a_delivery_undone_on_a_later_day_no_longer_blocks_the_days_before_it(books):
    eng, owner = books
    lines = [{"item": "Widget", "quantity": "1", "rate": "40.00"}]
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines, "date": "2026-09-20"})
    post(eng, owner, "reverse_goods_received", {"delivery": last_delivery(eng)})
    post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                         "date": "2026-09-15"})
    assert on_hand(eng, owner) == ("12", "489.22")


def test_a_write_off_undone_on_a_later_day_still_blocks_the_days_before_it(books):
    eng, owner = books
    post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                         "date": "2026-09-20"})
    from sqlalchemy import text
    with eng.connect() as conn:
        number = conn.execute(text("select number from stock_voucher where kind = 'write_off'")).scalar_one()
    post(eng, owner, "cancel_stock_movement", {"document": number})
    got = refused(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                                  "date": "2026-09-15"})
    assert (got["code"], got["text"]) == ("backdated", "Stock of that item last moved in that warehouse on "
                                          "2026-10-01; a movement cannot be dated before it."), got


def stock_csv(eng, owner, day):
    """The rows of stock.csv of an export up to `day`: (warehouse, item) to (quantity, value)."""
    import csv
    import io
    import zipfile
    read = door.act(eng, "export_books", {"areas": ["stock"], "to_date": day}, owner)
    assert read["kind"] == "read", read
    with zipfile.ZipFile(db.data_root() / "exports" / read["data"]["path"]) as zf:
        rows = list(csv.DictReader(io.StringIO(zf.read("stock.csv").decode("utf-8"))))
    return {(r["warehouse"], r["item"]): (r["quantity"], r["value"]) for r in rows}


def entries_on(eng, day):
    """The Widget's quantity and value in Main Warehouse from its stock entries dated on or before `day`."""
    from decimal import Decimal
    from sqlalchemy import text
    with eng.connect() as conn:
        rows = conn.execute(text(
            "select e.direction, e.qty, e.value, e.reverses_entry_id from stock_ledger_entry e"
            " join item i on i.id = e.item_id join stock_warehouse w on w.id = e.warehouse_id"
            " where i.name = 'Widget' and w.name = 'Main Warehouse' and e.posting_date <= :day"), {"day": day}).all()
    qty, value = Decimal(0), Decimal(0)
    for direction, q, v, reverses in rows:
        sign = 1 if direction == "in" or (direction == "adj" and reverses is None) else -1
        qty += sign * Decimal(str(q))
        value += sign * Decimal(str(v))
    return f"{qty.normalize():f}", f"{value:.2f}"


def test_the_stock_export_of_a_day_before_an_undone_delivery_adds_up_that_day(books):
    eng, owner = books
    lines = [{"item": "Widget", "quantity": "1", "rate": "40.00"}]
    post(eng, owner, "record_goods_received", {"supplier": "Supco", "lines": lines, "date": "2026-09-20"})
    post(eng, owner, "reverse_goods_received", {"delivery": last_delivery(eng)})
    post(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken",
                                         "date": "2026-09-15"})
    day = "2026-09-25"
    assert entries_on(eng, day) == ("13", "529.22")
    assert inventory_on(eng, day) == "529.22"
    assert stock_csv(eng, owner, day)[("Main Warehouse", "Widget")] == entries_on(eng, day)
    assert stock_csv(eng, owner, TODAY)[("Main Warehouse", "Widget")] == on_hand(eng, owner) == ("12", "489.22")


@pytest.mark.parametrize("kind", ["count", "move"])
def test_books_that_hold_a_count_or_a_move_a_year_ahead_cancel_it_today(books, monkeypatch, kind):
    eng, owner = books
    post(eng, owner, "add_warehouse", {"name": "Shop"})
    monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
    if kind == "count":
        post(eng, owner, "record_stock_count", {"lines": [{"item": "Widget", "counted": "12"}], "date": AHEAD})
    else:
        post(eng, owner, "move_stock", {"source": "Main Warehouse", "target": "Shop", "date": AHEAD,
                                        "lines": [{"item": "Widget", "quantity": "1"}]})
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    assert on_hand(eng, owner)[0] == "12"
    from sqlalchemy import text
    with eng.connect() as conn:
        number = conn.execute(text("select number from stock_voucher where kind = :kind"), {"kind": kind}).scalar_one()
    card, _ = post(eng, owner, "cancel_stock_movement", {"document": number})
    assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == [AHEAD], card
    assert on_hand(eng, owner) == ("13", "529.99")
    sell_one(eng, owner)
    assert on_hand(eng, owner)[0] == "12"


def test_books_that_hold_an_opening_stock_after_today_cancel_it_today(monkeypatch):
    """Opening stock is dated when the books start; the clock of these books goes back a month after it."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-01")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        post(eng, owner, "set_up_company", {
            "name": "Future Day Test Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-11-01"})
        post(eng, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "stock"})
        post(eng, owner, "record_opening_stock", {"lines": [
            {"item": "Widget", "warehouse": "Main Warehouse", "quantity": "10", "rate": "40.00"}]})
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        from sqlalchemy import text
        with eng.connect() as conn:
            number = conn.execute(text("select number from stock_voucher where kind = 'opening'")).scalar_one()
        card, _ = post(eng, owner, "cancel_stock_movement", {"document": number})
        assert [f["value"] for f in card["filled_in"] if f["field"] == "date"] == ["2026-11-01"], card
        assert entries_on(eng, "2026-12-31") == ("0", "0.00")
        assert inventory_on(eng, "2026-12-31") == "0.00"
    finally:
        drop_everything(eng)
        eng.dispose()
