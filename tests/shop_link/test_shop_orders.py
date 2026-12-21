"""Online shop cards on the demo books, using replies from the shop host."""
import asyncio
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

import service_plugins
from erpclaw_core import connector_call, door, models as m, outside
from erpclaw_core.catalogue import catalogue
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import Plugin
from tests.support.outside_replay import write_reply

from tests.shop_link.scenarios import (
    DAY, HOST, ORDERS, SETUP, act, approve, configure, fetch, fetch_refund, recorded, switch,
)


@pytest.fixture(autouse=True)
def shop_off_in_demo_books(engine):
    from erpclaw_core.plugins import is_enabled

    with engine.connect() as conn:
        enabled = is_enabled(conn, "shop_link")
    if enabled:
        approve(engine, act(engine, "switch_off_plugin", plugin="shop_link"))


@pytest.fixture
def shop(engine, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    switch(engine)
    configure(engine)
    return engine


def rows(engine):
    result = act(engine, "list_shop_orders")
    assert result["kind"] == "read", result
    return result["data"]["rows"]


def counts(engine):
    from erpclaw_sales import tables as sales
    from erpclaw_stock import tables as stock

    with engine.connect() as conn:
        return tuple(conn.scalar(select(func.count()).select_from(table)) for table in
                     (sales.invoice, sales.payment, sales.credit_note, sales.refund, stock.entry, m.posting))


def test_order_posts_at_the_shops_amounts(shop, tmp_path):
    """1. The buyer's discounted goods and shipping settle one invoice in clearing."""
    from erpclaw_sales import tables as sales
    from erpclaw_stock import tables as stock

    before = counts(shop)
    fetch(shop, tmp_path, recorded())
    approve(shop, act(shop, "post_shop_orders"))
    with shop.connect() as conn:
        invoice = conn.execute(select(sales.invoice).where(
            sales.invoice.c.outside_order_id == "shop:71")).mappings().one()
        assert invoice["total"] == Decimal("23.76")
        assert invoice["outstanding"] == 0
        assert conn.scalar(select(stock.entry.c.qty_after).where(
            stock.entry.c.voucher_id == invoice["id"])) == Decimal("18")
        assert conn.scalar(select(m.ledger_entry.c.debit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(
            m.account.c.number == "1250")) == Decimal("23.76")
    assert tuple(a - b for a, b in zip(counts(shop), before))[:5] == (1, 1, 0, 0, 1)


def test_a_repeat_order_never_posts_twice(shop, tmp_path, monkeypatch):
    """2. Retrying the fetch, the approval and a fresh card preserves all books rows."""
    fetch(shop, tmp_path, recorded())
    card = act(shop, "post_shop_orders")
    posted = approve(shop, card)
    assert posted["data"]["posted"] == ["71"], rows(shop)
    before = counts(shop)
    assert fetch(shop, tmp_path, recorded(), n=2)["staged"] == 0
    assert approve(shop, card)["data"] == posted["data"]
    assert act(shop, "post_shop_orders")["code"] == "nothing_to_post"
    assert len(rows(shop)) == 1
    from tests.make_invoice import maker_plugin
    service_plugins.install(monkeypatch, shop, maker_plugin.maker(with_check=False))
    with shop.connect() as conn:
        customer = conn.scalar(select(m.party.c.id).where(m.party.c.name == SETUP["customer"]))
        mug = conn.scalar(select(m.item.c.id).where(m.item.c.code == "MUG"))
    duplicate = act(shop, maker_plugin.CARD, invoices=[{"customer_id": customer, "outside_order_id": "shop:71",
                                                       "lines": [{"item_id": mug, "quantity": "1"}]}])
    assert duplicate["code"] == "outside_order_used"
    assert counts(shop) == before


def test_a_total_one_cent_off_is_held(shop, tmp_path):
    """3. A cent holds the whole order and closing it survives another fetch."""
    from tests.support.books import changed, picture

    before = counts(shop)
    books = picture(shop)
    orders = recorded()
    # Two mugs lose one dollar on their line before the two-dollar order coupon.
    orders[0]["line_items"][0]["subtotal"] = "20.00"
    orders[0]["discount_total"] = "3.00"
    orders[0]["total"] = "23.77"
    fetch(shop, tmp_path, orders)
    assert set(changed(books, picture(shop))) == {"shop_fetch_day", "shop_staged_order"}
    pending = act(shop, "post_shop_orders", shop_id="71")
    approve(shop, act(shop, "post_shop_orders"))
    row, = rows(shop)
    assert (row["state"], row["reason"], row["shop_total"], row["books_total"]) == (
        "held", "shop_total_differs", "23.77", "23.76")
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="71"))
    later = door.approve(shop, pending["card_id"], pending["digest"], door.person(shop))
    assert later["kind"] != "posted"
    fetch(shop, tmp_path, orders, n=2)
    assert act(shop, "post_shop_orders")["code"] == "nothing_to_post"
    assert rows(shop)[0]["state"] == "closed"
    assert counts(shop) == before

    from alembic import command
    from erpclaw_core.migrate import config
    with shop.begin() as conn, pytest.raises(RuntimeError, match="contains shop data"), conn.begin_nested():
        command.downgrade(config(conn), "shop_link@base")
    assert rows(shop)[0]["state"] == "closed"


def test_unknown_sku_and_oversell_are_held(shop, tmp_path):
    """4. Item and stock refusals hold each affected order and explain the setup choices."""
    for fields, code, words in [({"tax_map": {"Tax": "Missing"}}, "shop_tax_unknown",
                                  "Missing is not a tax in these books."),
                                 ({"clearing_account": "4300"}, "shop_account_kind",
                                  "4300 cannot be the clearing account.")]:
        answer = act(shop, "set_up_shop", **(SETUP | fields))
        assert (answer["code"], answer["text"]) == (code, words)
    unknown, = recorded()
    short, = recorded()
    unknown["line_items"][0]["sku"] = "UNKNOWN"
    short["id"] = 72
    short["line_items"][0]["quantity"] = 25
    fetch(shop, tmp_path, [unknown, short])
    from erpclaw_books_server.due_work import collect
    def due():
        return next(s["summary"] for s in collect(shop)["services"] if s["service"] == "shop_link.due_work")
    assert due() == "2 shop orders wait to be posted."
    before = counts(shop)
    approve(shop, act(shop, "post_shop_orders"))
    assert due() == "2 shop orders are held."
    assert {r["reason"] for r in rows(shop)} == {"shop_unknown_item", "insufficient_stock"}
    short = next(r for r in rows(shop) if r["shop_id"] == "72")
    assert short["message"] == "Mug: 20 on hand in Main Warehouse; the invoice needs 25."
    assert counts(shop) == before


def test_another_host_is_refused(engine, monkeypatch):
    """7. Basic authentication cannot send to a different host."""
    probe = Plugin(manifest=service_plugins.manifest("shop_guard", person_host=True,
                   key_names=["shop_link_key"]), kind="connector", artifact_digest="0" * 64)
    service_plugins.install(monkeypatch, engine, probe)
    with engine.begin() as conn:
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "shop_guard").values(person_host=HOST))
        monkeypatch.setattr(connector_call, "_send_keyed", lambda req: pytest.fail("unexpected send"))
        with outside.for_books(conn), pytest.raises(Refusal) as caught:
            connector_call.call("shop_guard", "shop_link_key", "GET", "https://elsewhere.example" + ORDERS,
                                auth="basic")
    assert caught.value.code == "host_not_allowed"


def test_the_fetch_writes_state_only(engine, monkeypatch, tmp_path):
    """8. A poll may stage state. Books and approvals remain intact."""
    from tests.due_work import due_work_standin as probe
    from tests.support.books import picture

    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(probe.write_replies(tmp_path, probe.pages_of(1))))
    with probe.state_table(engine):
        service_plugins.install(monkeypatch, engine, probe.fetchprobe_plugin())
        before = picture(engine)
        with engine.connect() as conn:
            cards = conn.scalar(select(func.count()).select_from(m.approval))
        assert act(engine, "fetch_probe")["kind"] == "read"
        assert probe.staged_rows(engine)
        assert picture(engine) == before
        with engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(m.approval)) == cards


def test_the_day_budget(engine, monkeypatch, tmp_path):
    """9. Scheduled and requested reads share the daily allowance."""
    from tests.books_server.test_books_server_helpers import make_settings
    from erpclaw_books_server import due_work

    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    switch(engine)

    def tick():
        asyncio.run(due_work.run_tick(engine, make_settings(due_hour=0), due_work.DueWorkState(),
                                      notify=None, today=date.fromisoformat(DAY)))

    tick()
    configure(engine, use_taxes=False)
    unpaid = recorded()
    unpaid[0]["date_paid_gmt"] = None
    write_reply(tmp_path, HOST, "GET", ORDERS, unpaid)
    tick()
    tick()
    assert len(rows(engine)) == 1
    approve(engine, act(engine, "post_shop_orders"))
    assert rows(engine)[0]["message"] == "The shop has not confirmed payment for this order."
    for n in (2, 3, 4):
        assert fetch(engine, tmp_path, recorded(), n=n)["staged"] == 0
    row, = rows(engine)
    assert row["state"] == "staged" and row["shop_id"] == "71"
    refused = act(engine, "fetch_shop_orders")
    assert refused["code"] == "shop_fetch_budget_exceeded"
    assert "00:00" in refused["text"]


def test_the_planned_entry_stands_with_the_app_off(engine, monkeypatch):
    """10. Switching on discloses the key recipient and delivers the catalogue entry."""
    from importlib.metadata import distribution

    package = distribution("erpclaw-shop-link")
    entry, = (ep for ep in package.entry_points if ep.group == "erpclaw.plugins")
    assert (entry.name, entry.value) == ("shop_link", "erpclaw_shop_link:PLUGIN")

    def planned():
        with engine.connect() as conn:
            return any(entry.id == "planned.connector.shopify" for entry in catalogue(conn))

    assert planned()
    card = act(engine, "switch_on_plugin", plugin="shop_link", host=HOST)
    assert card["kind"] == "card", card
    assert f"{HOST}, the host you named. The app's key is sent there." in str(card["rows"])
    approve(engine, card)
    with engine.connect() as conn:
        assert conn.scalar(select(m.plugin_install.c.person_host).where(m.plugin_install.c.name == "shop_link")) == HOST
    assert not planned()

    from alembic import command
    from sqlalchemy import inspect
    from erpclaw_core.migrate import applied_revisions, config, upgrade_plugin
    with engine.connect() as conn:
        txn = conn.begin()
        heads = applied_revisions(conn)
        command.downgrade(config(conn), "shop_link@base")
        assert applied_revisions(conn) == heads - {"shop_link_0001_staging"}
        assert not inspect(conn).has_table("shop_setting")
        upgrade_plugin(conn, "shop_link")
        assert applied_revisions(conn) == heads
        txn.rollback()

    from tests.connector_keys.keys_support import clean_books_env, key_entry, keys_document, pipe_document
    from erpclaw_books_server import app as server
    from erpclaw_core import connector_keys
    import base64
    import secrets

    clean_books_env(monkeypatch)
    monkeypatch.setattr(server.db, "make_engine", lambda *args, **kwargs: engine)
    value = secrets.token_hex(16) + ":" + secrets.token_hex(16)
    fd = pipe_document(keys_document(key_entry("shop_link", "shop_link_key", value)))
    monkeypatch.setattr(connector_keys, "_KEYS", {})
    server.prepare(for_start=True, connector_keys_fd=fd)
    assert connector_keys.given("shop_link") == {"shop_link_key"}
    def transport(request):
        assert request.url == "https://" + HOST + ORDERS
        if dict(request.headers).get("Authorization") != "Basic " + base64.b64encode(value.encode()).decode():
            pytest.fail("The launcher credential did not reach the named host in the Basic header.")
        return 200, b"[]"
    monkeypatch.setattr(connector_call, "_send_keyed", transport)
    with engine.connect() as conn, outside.for_books(conn):
        with pytest.raises(Refusal) as refused:
            connector_call.call("shop_link", "shop_link_key", "GET", "https://another.example" + ORDERS, auth="basic")
        assert refused.value.code == "host_not_allowed"
        assert connector_call.call("shop_link", "shop_link_key", "GET", "https://" + HOST + ORDERS, auth="basic").data == []



def test_a_refund_once(shop, tmp_path):
    """6. A returned mug credits the sale and refunds its standing clearing payment once."""
    order, = recorded()
    order.update(total="20.52", shipping_total="0.00", shipping_lines=[], coupon_lines=[], discount_total="0.00",
                 refunds=[{"id": 81}, {"id": 82}])
    order["line_items"][0]["total"] = "19.00"
    fetch(shop, tmp_path, [order])
    fetch_refund(shop, tmp_path, 81)
    fetch_refund(shop, tmp_path, 82)
    approve(shop, act(shop, "post_shop_refunds", shop_id="81"))
    assert next(r for r in rows(shop) if r["shop_id"] == "81")["reason"] == "shop_order_not_posted"
    approve(shop, act(shop, "post_shop_orders"))
    approve(shop, act(shop, "post_shop_refunds", shop_id="82"))
    assert next(r for r in rows(shop) if r["shop_id"] == "82")["reason"] == "shop_refund_no_goods"
    before = counts(shop)
    card = act(shop, "post_shop_refunds", shop_id="81")
    assert "10.26" in str(card["rows"])
    approve(shop, card)
    after = counts(shop)
    # Sales takes part of a payment back by reversing it and recording what stays paid as a new one.
    added = tuple(a - b for a, b in zip(after, before))
    assert (added[1], added[2], added[4]) == (1, 1, 1)
    clearing = act(shop, "list_transactions", account="1250")["data"]
    assert clearing["closing"] == "10.26"
    assert [r["credit"] for r in clearing["rows"] if r["credit"] != "0.00"] == ["20.52"]
    assert fetch(shop, tmp_path, [order], n=2)["staged"] == 0
    approve(shop, card)
    assert act(shop, "post_shop_refunds", shop_id="81")["code"] == "nothing_to_post"
    assert counts(shop) == after


def plain_order(identifier=71, quantity=2, subtotal="19.00", net="19.00", total="20.52"):
    """One line of mugs, taxed, with no shipping and no coupon."""
    order, = recorded()
    order.update(id=identifier, total=total, shipping_total="0.00", shipping_lines=[], coupon_lines=[],
                 discount_total=format(Decimal(subtotal) - Decimal(net), "f"))
    order["line_items"][0].update(quantity=quantity, subtotal=subtotal, total=net)
    return order


def by_id(engine):
    return {row["shop_id"]: row for row in rows(engine)}


def cost_booked(engine):
    """The cost of goods each posting of an invoice booked, in the order posted."""
    with engine.connect() as conn:
        debits = conn.scalars(select(m.ledger_entry.c.debit)
                              .join(m.account, m.account.c.id == m.ledger_entry.c.account_id)
                              .join(m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)
                              .where(m.account.c.number == "5100", m.posting.c.voucher_type == "sales_invoice"))
        return sorted(debit for debit in debits if debit)


def test_each_order_card_shows_the_cost_it_posts(engine, monkeypatch, tmp_path):
    """Two orders across two cost layers: each card carries the cost its own posting books."""
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path))
    switch(engine)
    configure(engine, opening="2")
    approve(engine, act(engine, "add_supplier", name="Mug Works"))
    approve(engine, act(engine, "record_goods_received", supplier="Mug Works", settlement="still_owed", date=DAY,
                        lines=[{"item": "Mug", "quantity": "20", "rate": "5.00"}]))
    fetch(engine, tmp_path, [plain_order(71), plain_order(72)])
    first = act(engine, "post_shop_orders")
    assert "Debit 5100 Cost of Goods Sold 8.00" in str(first["books"])
    assert "Cost of Goods Sold 10.00" not in str(first["books"])
    assert approve(engine, first)["data"] == {"posted": ["71"], "held": []}
    assert by_id(engine)["72"]["state"] == "staged"
    second = act(engine, "post_shop_orders")
    assert "Debit 5100 Cost of Goods Sold 10.00" in str(second["books"])
    assert approve(engine, second)["data"] == {"posted": ["72"], "held": []}
    assert cost_booked(engine) == [Decimal("8.00"), Decimal("10.00")]


def test_orders_short_only_together_post_one_and_hold_the_other(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order(71, 15, "142.50", "142.50", "153.90"),
                           plain_order(72, 15, "142.50", "142.50", "153.90")])
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}
    before = counts(shop)
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": [], "held": ["72"]}
    held = by_id(shop)["72"]
    assert (held["state"], held["reason"]) == ("held", "insufficient_stock")
    assert held["message"] == "Mug: 5 on hand in Main Warehouse; the invoice needs 15."
    assert counts(shop) == before
    again = act(shop, "post_shop_orders")
    assert again["code"] == "nothing_to_post" and "72" in again["text"]


def test_lines_unlike_the_card_are_not_posted(shop, tmp_path, monkeypatch):
    from erpclaw_shop_link.contracts import post_orders

    fetch(shop, tmp_path, recorded())
    card = act(shop, "post_shop_orders")
    real = post_orders.service

    def moved(ctx, name, fields):
        answer = real(ctx, name, fields)
        if name == "sales.make_invoice":
            answer["lines"] = [dict(line, account_number="9999") for line in answer["lines"]]
        return answer

    monkeypatch.setattr(post_orders, "service", moved)
    before = counts(shop)
    answer = door.approve(shop, card["card_id"], card["digest"], door.person(shop))
    assert (answer["kind"], answer["code"]) == ("refusal", "conflict"), answer
    assert counts(shop) == before
    assert rows(shop)[0]["state"] == "staged"


def test_a_line_whose_price_needs_rounding_posts_at_the_shops_total(shop, tmp_path):
    """Three mugs for 24.97 after a line discount: 8.3233 each comes back to the line's amount."""
    from erpclaw_sales import tables as sales

    fetch(shop, tmp_path, [plain_order(71, 3, "29.97", "24.97", "26.97")])
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}
    with shop.connect() as conn:
        assert conn.scalar(select(sales.invoice.c.total).where(
            sales.invoice.c.outside_order_id == "shop:71")) == Decimal("26.97")
        assert conn.scalar(select(sales.invoice_line.c.rate).join(
            sales.invoice, sales.invoice.c.id == sales.invoice_line.c.invoice_id).where(
            sales.invoice.c.outside_order_id == "shop:71")) == Decimal("8.3233")


def test_a_line_with_no_exact_unit_price_is_held(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order(71, 300, "100.00", "100.00", "108.00"), plain_order(72)])
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["72"], "held": ["71"]}
    held = by_id(shop)["71"]
    assert (held["state"], held["reason"], held["message"]) == (
        "held", "shop_rate_not_exact",
        "300 of MUG for 100.00 has no unit price with 4 decimals. Record this order by hand.")


def test_an_order_cancelled_or_edited_at_the_shop_does_not_post_as_first_read(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order(71), plain_order(72)])
    stale = act(shop, "post_shop_orders")
    cancelled = plain_order(71) | {"status": "cancelled"}
    fetch(shop, tmp_path, [cancelled, plain_order(72, 1, "9.50", "9.50", "10.26")], n=2)
    before = counts(shop)
    answer = door.approve(shop, stale["card_id"], stale["digest"], door.person(shop))
    assert answer["kind"] != "posted", answer
    assert counts(shop) == before
    assert by_id(shop)["72"]["shop_total"] == "10.26"
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["72"], "held": ["71"]}
    held = by_id(shop)["71"]
    assert (held["reason"], held["message"]) == ("shop_order_cancelled", "The shop shows this order as cancelled.")


def refund_answered_404(shop, tmp_path, body):
    """Stage an order with one refund, then fetch with the host answering 404 for that refund."""
    fetch(shop, tmp_path, [plain_order() | {"refunds": [{"id": 81}]}])
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR")
        patch.setattr(connector_call, "_key_value", lambda *args: "a:b")
        patch.setattr(connector_call, "_send_keyed", lambda request: (404, body))
        return act(shop, "fetch_shop_orders")


@pytest.mark.parametrize("code", ["woocommerce_rest_invalid_order_refund_id",
                                  "woocommerce_rest_shop_order_refund_invalid_id"])
def test_a_refund_gone_from_the_shop_does_not_stop_the_fetch(shop, tmp_path, code):
    gone = refund_answered_404(shop, tmp_path, b'{"code": "%s"}' % code.encode())
    assert gone["text"] == "Fetched 0 new shop rows. Refund 81 of order 71 is no longer at the shop."
    assert fetch(shop, tmp_path, [plain_order(72)], n=2)["staged"] == 1


def test_a_route_that_is_off_keeps_the_refund_waiting(shop, tmp_path):
    refused = refund_answered_404(shop, tmp_path, b'{"code": "rest_no_route", "message": "No route was found."}')
    assert (refused["kind"], refused["code"]) == ("refusal", "provider_refused"), refused
    fetch_refund(shop, tmp_path, 81)
    assert [row["shop_id"] for row in rows(shop) if row["kind"] == "refund"] == ["81"]


def test_a_404_page_sets_the_refund_aside_and_keeps_it_waiting(shop, tmp_path):
    aside = refund_answered_404(shop, tmp_path, b"<html><body>Not Found</body></html>")
    assert aside["kind"] == "read" and "refund 81 of order 71, which is still unread" in aside["text"], aside
    assert fetch(shop, tmp_path, [], n=2)["staged"] == 0
    fetch_refund(shop, tmp_path, 81)
    assert [row["shop_id"] for row in rows(shop) if row["kind"] == "refund"] == ["81"]


def test_a_later_first_order_date_keeps_the_waiting_refunds(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order() | {"refunds": [{"id": 81}]}])
    card = act(shop, "set_up_shop", **(SETUP | {"first_order_date": "2026-12-01"}))
    assert ("Refunds already waiting are still read. New refunds of orders before the first order date "
            "are not fetched. Record them yourself.") in str(card["rows"])
    approve(shop, card)
    fetch_refund(shop, tmp_path, 81)
    assert [row["shop_id"] for row in rows(shop) if row["kind"] == "refund"] == ["81"]


def test_another_shop_host_drops_the_waiting_refunds(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order() | {"refunds": [{"id": 81}]}])
    approve(shop, act(shop, "switch_off_plugin", plugin="shop_link"))
    approve(shop, act(shop, "switch_on_plugin", plugin="shop_link", host="other.example"))
    approve(shop, act(shop, "set_up_shop", **SETUP))
    # The next request is for the new shop's orders: the old shop's refund number is not asked there.
    write_reply(tmp_path, "other.example", "GET", ORDERS, [])
    fetched = act(shop, "fetch_shop_orders")
    assert (fetched["kind"], fetched["data"]) == ("read", {"staged": 0}), fetched


def test_a_refund_of_an_order_with_shipping_is_held(shop, tmp_path):
    order, = recorded()
    order["refunds"] = [{"id": 81}]
    fetch(shop, tmp_path, [order])
    fetch_refund(shop, tmp_path, 81)
    approve(shop, act(shop, "post_shop_orders"))
    before = counts(shop)
    approve(shop, act(shop, "post_shop_refunds"))
    held = by_id(shop)["81"]
    assert (held["state"], held["reason"], held["message"]) == (
        "held", "shop_refund_shipping", "This order has shipping. Record this refund by hand.")
    assert counts(shop) == before
    card = act(shop, "set_up_shop", **SETUP)
    assert "This app does not post a refund of an order with shipping. Record it yourself." in str(card["rows"])


def test_a_refund_after_the_clearing_account_changed_is_held(shop, tmp_path):
    """The money stays on the account the order was paid into until the settings name it again."""
    fetch(shop, tmp_path, [plain_order() | {"refunds": [{"id": 81}]}])
    fetch_refund(shop, tmp_path, 81)
    approve(shop, act(shop, "post_shop_orders"))
    approve(shop, act(shop, "add_account", number="1260", name="Other clearing", parent="1000"))
    approve(shop, act(shop, "change_account", account="1260", role="provider_clearing"))
    approve(shop, act(shop, "set_up_shop", **(SETUP | {"clearing_account": "1260"})))
    before = counts(shop)
    approve(shop, act(shop, "post_shop_refunds"))
    held = by_id(shop)["81"]
    assert (held["reason"], held["message"]) == (
        "shop_clearing_changed", "This order was paid into another clearing account. "
        "Choose that account in the shop setup, or record this refund by hand.")
    assert counts(shop) == before
    approve(shop, act(shop, "set_up_shop", **SETUP))
    assert approve(shop, act(shop, "post_shop_refunds"))["data"] == {"posted": ["81"], "held": []}


def test_the_clearing_account_of_online_payments_is_refused(shop):
    approve(shop, act(shop, "set_up_payments"))
    answer = act(shop, "set_up_shop", **(SETUP | {"clearing_account": "1195"}))
    assert (answer["kind"], answer["code"]) == ("refusal", "account_in_use"), answer
    assert "1195" in answer["text"]


def test_setup_runs_again_with_the_clearing_account_in_the_account_map(shop):
    from erpclaw_core import integration
    from erpclaw_core.common import company_ctx
    from erpclaw_core.ledger import account_by_number

    with shop.begin() as conn:
        ctx = company_ctx(conn, company_name=conn.scalar(select(m.company.c.name)))
        integration.map_account(ctx, "QuickBooks", account_by_number(ctx, "1250")["id"], "QB-1250")
    approve(shop, act(shop, "set_up_shop", **SETUP))


def test_setup_runs_again_with_a_bank_rule_on_the_clearing_account(shop):
    approve(shop, act(shop, "add_bank_rule", name="Shop payouts", text="payout", direction="in",
                      entry_kind="transfer", account="1250"))
    approve(shop, act(shop, "set_up_shop", **SETUP))


def test_a_refund_of_an_order_closed_by_hand_says_so(shop, tmp_path):
    fetch(shop, tmp_path, [plain_order() | {"refunds": [{"id": 81}]}])
    fetch_refund(shop, tmp_path, 81)
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="71"))
    approve(shop, act(shop, "post_shop_refunds"))
    held = next(row for row in rows(shop) if row["kind"] == "refund")
    assert (held["reason"], held["message"]) == (
        "shop_order_closed", "The shop order was closed by hand. Record this refund by hand.")


def test_an_evening_order_keeps_the_day_in_the_books_time_zone(shop, tmp_path, monkeypatch):
    from erpclaw_shop_link import woocommerce

    with shop.begin() as conn:
        conn.execute(m.company.update().values(time_zone="America/New_York"))
    asked = []
    real = woocommerce.read

    def spy(ctx, host, path, params=None, **options):
        asked.append(params)
        return real(ctx, host, path, params, **options)

    monkeypatch.setattr(woocommerce, "read", spy)
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-01-02")
    evening = plain_order() | {"date_created_gmt": "2027-01-01T00:30:00", "date_paid_gmt": "2027-01-01T00:31:00",
                               "date_modified_gmt": "2027-01-01T00:31:00"}
    fetch(shop, tmp_path, [evening])
    assert rows(shop)[0]["day"] == "2026-12-31"
    assert asked[0]["after"] == "2026-11-15T04:59:59"


def test_no_payout_is_offered(shop):
    """The app brings in orders and refunds. It has no payout tool and says who records payouts."""
    assert act(shop, "post_shop_payouts")["kind"] == "nothing_fits"
    from erpclaw_shop_link import PLUGIN

    said = [PLUGIN.adds, PLUGIN.sends, *(area.words for area in PLUGIN.manifest.areas),
            *(contract.description for contract in PLUGIN.contracts)]
    assert not [words for words in said if "payout" in words.lower() or "fee" in words.lower()]
    card = act(shop, "set_up_shop", **SETUP)
    assert "This app does not post the shop's payouts or fees. Record them yourself." in str(card["rows"])
