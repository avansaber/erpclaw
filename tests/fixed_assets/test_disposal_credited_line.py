"""A disposal counts what is left of an invoice income line after every standing credit and discount."""
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as sales
from test_asset_register import books, us_books
from test_disposal import register
from test_disposal_credit_note import (balances, by_account, card, income_lines, ledger_of, money, moved, press_for_sale,
                                       seven, sell, sell_for, two_lines, undo)
from test_disposal_holds import DAY, press

GIVEN = "fa_proceeds_given_back"
HELD = "held_by_disposal"
ACCOUNTS = ("4100", "4130", "4120", "4220", "1200")


def counting(book, asset, invoice, line):
    """The disposal card that counts the line, its rows by label."""
    out = book.card("dispose_asset", asset=asset, disposal_date=DAY, kind="sell", proceeds_document=invoice,
                    proceeds_line=line)
    return out, {row["label"]: row["value"] for row in out["rows"]}


def dispose(book, asset, invoice, line):
    out, rows = counting(book, asset, invoice, line)
    saved = book.approve(out)
    assert saved["kind"] == "posted", saved
    return saved, rows


def credit(book, invoice, quantity="2", item="Old press part"):
    book.play("create_credit_note", invoice=invoice, items=[{"item": item, "quantity": quantity}])


def nothing_left(book, asset, invoice, line):
    out = book.act("dispose_asset", asset=asset, disposal_date=DAY, kind="sell", proceeds_document=invoice,
                   proceeds_line=line)
    assert (out["kind"], out.get("code")) == ("refusal", GIVEN), out
    assert f"Line {line} of {invoice}" in out["text"], out
    return out["text"]


def test_a_part_credit_is_not_counted(books, press):
    invoice, line = seven(books)
    credit(books, invoice)
    saved, rows = dispose(books, press, invoice, line)
    assert rows["Proceeds credit"] == f"{invoice} line {line}, account 4100 Sales, 3,500.00 USD", rows
    assert rows["Given back"] == "1,000.00 USD by credit notes and discounts", rows
    assert rows["Counted"] == rows["Proceeds"] == "2,500.00 USD", rows
    assert rows["Loss"] == "1,100.00 USD", rows
    assert (saved["data"]["proceeds"], saved["data"]["gain_loss"]) == ("2500.00", "-1100.00"), saved
    assert "2,500.00 USD" in saved["text"] and "1,000.00 USD was given back" in saved["text"], saved["text"]
    assert balances(books.engine, *ACCOUNTS) == money("1000.00", "-1000.00", "0", "-1100.00", "-2500.00")


def test_a_line_with_nothing_given_back_shows_no_new_rows(books, press):
    invoice, line = seven(books)
    saved, rows = dispose(books, press, invoice, line)
    assert "Given back" not in rows and "Counted" not in rows, rows
    assert saved["data"]["proceeds"] == "3500.00", saved
    assert balances(books.engine, *ACCOUNTS) == money("0", "0", "0", "-100.00", "-3500.00")


def test_a_line_credited_in_full_is_not_counted(books, press):
    invoice, line = seven(books)
    books.play("create_credit_note", invoice=invoice, everything=True)
    text = nothing_left(books, press, invoice, line)
    assert "all of its 3,500.00 USD is taken off this line by credit notes and discounts." in text, text
    assert "Scrap the asset" in text and "cannot tell" not in text and "Another line" not in text, text
    assert balances(books.engine, *ACCOUNTS) == money("3500.00", "-3500.00", "0", "0", "0")


@pytest.mark.parametrize("fields,off", [({"percent": 10}, "350.00"), ({"amount": "25.00"}, "25.00")],
                         ids=["percent", "amount"])
def test_a_later_discount_is_not_counted(books, press, fields, off):
    invoice, line = seven(books)
    books.play("apply_invoice_discount", invoice=invoice, **fields)
    saved, rows = dispose(books, press, invoice, line)
    left = Decimal("3500.00") - Decimal(off)
    assert Decimal(saved["data"]["proceeds"]) == left, saved
    assert rows["Given back"] == f"{off} USD by credit notes and discounts", rows
    assert "Cannot be told apart" not in rows, rows  # one income line, so the discount is all its own
    off = Decimal(off)
    assert balances(books.engine, *ACCOUNTS) == (off, Decimal(0), -off, -Decimal("100.00") - off, -left)


def test_a_credit_note_and_a_discount_both_come_off(books, press):
    invoice, line = seven(books)
    credit(books, invoice)
    books.play("apply_invoice_discount", invoice=invoice, amount="100.00")
    saved, rows = dispose(books, press, invoice, line)
    assert (saved["data"]["proceeds"], rows["Given back"]) == (
        "2400.00", "1,100.00 USD by credit notes and discounts"), saved
    assert balances(books.engine, *ACCOUNTS) == money("1100.00", "-1000.00", "-100.00", "-1200.00", "-2400.00")


def test_an_undone_credit_is_counted_again(books, press):
    invoice, line = seven(books)
    credit(books, invoice)
    books.play("apply_invoice_discount", invoice=invoice, amount="100.00")
    number = income_note(books.engine)
    books.play("reverse_credit_note", credit_note=number)
    books.play("reverse_discount", invoice=invoice)
    saved, rows = dispose(books, press, invoice, line)
    assert saved["data"]["proceeds"] == "3500.00" and "Given back" not in rows, rows


def income_note(engine):
    with engine.connect() as conn:
        return conn.scalar(select(sales.credit_note.c.number))


def test_a_credit_undone_while_the_disposal_stands_leaves_plain_income(books, press):
    invoice, line = seven(books)
    credit(books, invoice)
    books.play("apply_invoice_discount", invoice=invoice, amount="100.00")
    dispose(books, press, invoice, line)
    books.play("reverse_credit_note", credit_note=income_note(books.engine))
    # the disposal keeps what it counted, 2400.00, and the credited 1000.00 is income again
    assert balances(books.engine, *ACCOUNTS) == money("1100.00", "0", "-100.00", "-1200.00", "-3400.00")
    books.play("reverse_discount", invoice=invoice)
    assert balances(books.engine, *ACCOUNTS) == money("1100.00", "0", "0", "-1200.00", "-3500.00")


def test_a_card_made_before_a_credit_does_not_count_it(books, press):
    invoice, line = seven(books)
    waiting = card(books, "dispose_asset", asset=press, disposal_date=DAY, kind="sell", proceeds_document=invoice,
                   proceeds_line=line)
    credit(books, invoice)
    out = books.approve(waiting)
    assert out["kind"] != "posted", out
    assert balances(books.engine, "4100", "4220") == money("3500.00", "0")


# ---------- the other order: dispose first, then give the credit ----------

CREDITS = {
    "credit note": ("create_credit_note", {"items": [{"item": "Old press part", "quantity": "2"}]}, "1000.00",
                    ("1000.00", "-1000.00", "0", "-1100.00", "-2500.00")),
    "discount percent": ("apply_invoice_discount", {"percent": 10}, "350.00",
                         ("350.00", "0", "-350.00", "-450.00", "-3150.00")),
    "discount amount": ("apply_invoice_discount", {"amount": "25.00"}, "25.00",
                        ("25.00", "0", "-25.00", "-125.00", "-3475.00")),
}


@pytest.mark.parametrize("kind", CREDITS)
def test_reverse_give_the_credit_and_count_the_same_line(books, press, kind):
    tool, fields, off, after = CREDITS[kind]
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    out = books.act(tool, invoice=invoice, **fields)
    assert (out["kind"], out.get("code")) == ("refusal", HELD), out
    assert f"Reverse the disposal of {press} first" in out["text"], out
    assert f"dispose of {press} again and count the same invoice line" in out["text"], out
    assert "account" not in out["text"] and "amount" not in out["text"], out
    undo(books, press)
    books.play(tool, invoice=invoice, **fields)
    saved, _ = dispose(books, press, invoice, line)
    assert Decimal(saved["data"]["proceeds"]) == Decimal("3500.00") - Decimal(off), saved
    assert balances(books.engine, *ACCOUNTS) == money(*after)
    # the books still hold the invoice for the new disposal, also from a cancel once the credit is undone
    assert books.act(tool, invoice=invoice, **fields).get("code") == HELD
    if tool == "create_credit_note":
        books.play("reverse_credit_note", credit_note=income_note(books.engine))
    else:
        books.play("reverse_discount", invoice=invoice)
    out = books.act("cancel_invoice", invoice=invoice)
    assert out.get("code") == HELD and press in out["text"], out


def test_the_service_names_the_counted_line(books, press):
    invoice, line = seven(books)
    sell(books, press, invoice, line)
    with books.engine.connect() as conn:
        posting_id = conn.scalar(select(m.posting.c.id).where(m.posting.c.voucher_type == "sales_invoice"))
        service = REGISTRY.services["fixed_assets.disposals_of_posting"]
        found = service.fn(company_ctx(conn), service.input_model(posting_id=posting_id))
    assert found["lines"] == [{"asset": press, "line": line}], found


# ---------- several income lines ----------

def test_a_credit_of_another_income_line_leaves_the_counted_one_whole(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    counted, _ = lines
    credit(books, invoice, "1", "Freight")
    saved, rows = dispose(books, press, invoice, counted.line_no)
    assert saved["data"]["proceeds"] == "3500.00" and "Given back" not in rows, rows
    assert balances(books.engine, *ACCOUNTS) == money("100.00", "-100.00", "0", "-100.00", "-3500.00")


@pytest.mark.parametrize("item,left", [("Freight", "3500.00"), ("Old press", "100.00")])
def test_a_credit_on_one_income_line_of_two_items_comes_off_it(books, press, item, left):
    invoice, lines = two_lines(books, tagged=False, second_price="100.00")
    line, = lines
    credit(books, invoice, "1", item)
    saved, _ = dispose(books, press, invoice, line.line_no)
    assert saved["data"]["proceeds"] == left, saved
    off = Decimal("3600.00") - Decimal(left)
    assert balances(books.engine, "4100", "4130", "1200") == (off, -off, -Decimal(left))


def test_a_discount_on_several_income_lines_comes_off_the_counted_one(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="500.00")
    counted, _ = lines
    books.play("apply_invoice_discount", invoice=invoice, percent=10)
    saved, rows = dispose(books, press, invoice, counted.line_no)
    assert saved["data"]["proceeds"] == "3100.00", saved
    assert rows["Cannot be told apart"] == ("The books cannot tell which line 400.00 USD of what was given back "
                                            "belongs to, so it is taken off this one."), rows
    assert balances(books.engine, *ACCOUNTS) == money("900.00", "0", "-400.00", "-500.00", "-3600.00")


@pytest.mark.parametrize("order,first,second", [((0, 1), "3100.00", "500.00"), ((1, 0), "100.00", "3500.00")],
                         ids=["press line first", "freight line first"])
def test_two_assets_on_one_invoice_take_a_discount_off_once(books, press, order, first, second):
    other, _ = register(books)
    invoice, lines = two_lines(books, tagged=True, second_price="500.00")
    books.play("apply_invoice_discount", invoice=invoice, percent=10)
    saved, _ = dispose(books, press, invoice, lines[order[0]].line_no)
    assert saved["data"]["proceeds"] == first, saved
    saved, _ = dispose(books, other, invoice, lines[order[1]].line_no)
    assert saved["data"]["proceeds"] == second, saved
    # 4000.00 invoiced less 400.00 off: all of it counted once, and each asset cost 3600.00
    assert balances(books.engine, *ACCOUNTS) == money("400.00", "0", "-400.00", "-3600.00", "-3600.00")
    undo(books, press)
    saved, _ = dispose(books, press, invoice, lines[order[0]].line_no)
    assert saved["data"]["proceeds"] == first, saved
    assert balances(books.engine, *ACCOUNTS) == money("400.00", "0", "-400.00", "-3600.00", "-3600.00")


def test_a_discount_larger_than_the_line_leaves_nothing_to_count(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    _, freight = lines
    books.play("apply_invoice_discount", invoice=invoice, percent=10)
    text = nothing_left(books, press, invoice, freight.line_no)
    # 360.00 was given back on the invoice; only the 100.00 of this line is taken off it
    assert "all of its 100.00 USD is taken off this line by credit notes and discounts." in text, text
    assert "cannot tell which line 100.00 USD of that belongs to" in text, text
    assert "gave back" not in text and "was given back" not in text, text
    press_line = lines[0].line_no
    assert f"Another line of this invoice can still be counted: line {press_line}." in text, text
    saved, _ = dispose(books, press, invoice, press_line)
    assert saved["data"]["proceeds"] == "3140.00", saved


def test_no_other_line_is_offered_when_none_has_anything_left(books, press):
    invoice, lines = two_lines(books, tagged=True, second_price="100.00")
    books.play("apply_invoice_discount", invoice=invoice, amount="3550.00")
    for line in lines:
        text = nothing_left(books, press, invoice, line.line_no)
        assert "cannot tell which line" in text and "Another line" not in text, text


def test_two_assets_each_count_what_is_left_of_their_own_line(books, press):
    other, _ = register(books)
    invoice, lines = two_lines(books, tagged=True, second_price="500.00")
    books.play("create_credit_note", invoice=invoice, items=[{"item": "Freight", "quantity": "0.5"}])
    saved, _ = dispose(books, press, invoice, lines[0].line_no)
    assert saved["data"]["proceeds"] == "3500.00", saved
    saved, _ = dispose(books, other, invoice, lines[1].line_no)
    assert saved["data"]["proceeds"] == "250.00", saved
    assert balances(books.engine, *ACCOUNTS) == money("250.00", "-250.00", "0", "-3450.00", "-3750.00")


# ---------- tax ----------

@pytest.mark.parametrize("included,price", [(True, "120.00"), (False, "100.00")], ids=["inside the price", "on top"])
def test_a_credit_comes_off_before_tax(books, press, included, price):
    if not any(app["name"] == "tax" and app["status"] == "on" for app in books.read("list_plugins")["rows"]):
        books.play("switch_on_plugin", plugin="tax")
    books.play("add_tax_rate", name="VAT", kind="sale", rate="20", price_included=included)
    books.play("add_customer", name="Buyer")
    books.play("add_item", name="Old press part", price=price, kind="service", unit="each")
    invoice = books.play("create_invoice", customer="Buyer",
                         items=[{"item": "Old press part", "quantity": "5", "taxes": ["VAT"]}])["data"]["number"]
    line, = income_lines(books.engine, invoice)
    assert Decimal(line.functional_credit) == 500
    credit(books, invoice)
    saved, rows = dispose(books, press, invoice, line.line_no)
    assert (saved["data"]["proceeds"], rows["Given back"]) == (
        "300.00", "200.00 USD by credit notes and discounts"), saved
    # a taxed credit note comes back off sales itself
    assert balances(books.engine, "4100", "4130", "4220", "1200") == money("0", "0", "-3300.00", "-360.00")


# ---------- the till and the shop ----------

def test_a_till_return_is_not_counted(engine):
    from tests.pos.scenarios import Counter

    c = Counter(engine).start(with_goods=True)
    sale = c.approve(c.sale(lines=[dict(item="Mug", quantity="3")]))["data"]
    c.play("return_counter_sale", sale=sale["number"], tender="cash", items=[dict(item="Mug", quantity="1")])
    asset = press_for_sale(engine)
    before = ledger_of(engine)
    data, line, _ = sell_for(engine, asset, sale["invoice"])
    assert (line, data["proceeds"]) == (Decimal("30.00"), "20.00"), data
    # three mugs at 10.00 less one returned is 20.00, against a cost of 1200.00 with nothing depreciated: a loss of
    # 1180.00. Returns (4130), accumulated depreciation (1390) and the cash drawer (1010) do not move.
    assert moved(engine, before) == by_account(a4100="-20.00", a1430="1200.00", a4230="-1180.00")


def test_a_shop_refund_is_not_counted(engine, monkeypatch, tmp_path):
    from erpclaw_core.plugins import is_enabled
    from erpclaw_shop_link import tables as shop_tables
    from tests.shop_link import scenarios as shop

    with engine.connect() as conn:
        enabled = is_enabled(conn, "shop_link")
    if enabled:
        shop.approve(engine, shop.act(engine, "switch_off_plugin", plugin="shop_link"))
    monkeypatch.setenv("ERPCLAW_TODAY", shop.DAY)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    shop.switch(engine)
    shop.configure(engine)
    order, = shop.recorded()
    order.update(total="20.52", shipping_total="0.00", shipping_lines=[], coupon_lines=[], discount_total="0.00",
                 refunds=[{"id": 81}])
    order["line_items"][0]["total"] = "19.00"
    shop.fetch(engine, tmp_path, [order])
    shop.fetch_refund(engine, tmp_path, 81)
    shop.approve(engine, shop.act(engine, "post_shop_orders"))
    shop.approve(engine, shop.act(engine, "post_shop_refunds", shop_id="81"))
    with engine.connect() as conn:
        invoice = conn.scalar(select(shop_tables.order.c.invoice))
    asset = press_for_sale(engine)
    before = ledger_of(engine)
    data, line, _ = sell_for(engine, asset, invoice)
    assert (line, data["proceeds"]) == (Decimal("19.00"), "9.50"), data
    # 19.00 sold less 9.50 refunded is 9.50, against a cost of 1200.00 with nothing depreciated: a loss of 1190.50.
    # Returns (4130), accumulated depreciation (1390) and the shop clearing account (1250) do not move.
    assert moved(engine, before) == by_account(a4100="-9.50", a1430="1200.00", a4230="-1190.50")


# ---------- an app that is not there ----------

def test_a_host_without_the_sales_read_counts_the_line_as_before(books, press, monkeypatch):
    invoice, line = seven(books)
    credit(books, invoice)
    monkeypatch.delitem(REGISTRY.services, "sales.income_left", raising=False)
    saved, rows = dispose(books, press, invoice, line)
    assert saved["data"]["proceeds"] == "3500.00" and "Given back" not in rows, rows
