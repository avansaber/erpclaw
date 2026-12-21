"""A shop that refuses the whole read is told, one unreadable order does not stop the others, and a long reason
for holding a row is cut to what the books keep."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from erpclaw_core import approval_scope, approvals, connector_call, door, models as m, outside, outside_runs
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

from tests.shop_link.scenarios import act, approve
from tests.shop_link.test_shop_orders import by_id, counts, rows, shop, shop_off_in_demo_books  # noqa: F401
from tests.shop_link.test_shop_unread_refunds import PRIVATE, due, listed, live, order, run, tick  # noqa: F401

FORBIDDEN_JSON = (403, b'{"code": "woocommerce_rest_cannot_view"}')
REFUSED_KEY = (401, b'{"code": "woocommerce_rest_cannot_view"}')
KEY_STEP = "Check the shop's key in the ERPClaw app's settings, then run fetch_shop_orders."
RIGHTS_STEP = "Check the key's rights in the shop, then run fetch_shop_orders."


def restart(engine):
    """A books server that starts again holds nothing in memory: the connections are dropped, and every daily
    run of these tests gets a new timer state."""
    engine.dispose()


# ---------- the whole read is refused ----------

@pytest.mark.parametrize("answer, said, step", [
    (REFUSED_KEY, "The shop shop.example has refused the sign-in since 2026-11-15", KEY_STEP),
    (FORBIDDEN_JSON, "The shop shop.example has not allowed the key to read since 2026-11-15", RIGHTS_STEP),
    ((403, f"<html>{PRIVATE}</html>".encode()),
     "The shop shop.example has not allowed the key to read since 2026-11-15", RIGHTS_STEP),
], ids=["401", "403", "403-page"])
def test_a_refused_key_is_told_in_the_daily_line_until_the_next_good_read(shop, live, monkeypatch, answer, said,  # noqa: F811
                                                                          step):
    live.wrong = answer
    sent = []
    tick(shop, monkeypatch, 15, sent)
    line = due(shop)
    assert line["count"] == 1 and said in line["summary"] and step in line["summary"], line
    assert said in sent[0] and "1 shop cannot be read today." in sent[0], sent
    assert PRIVATE not in line["summary"]
    restart(shop)
    tick(shop, monkeypatch, 16, sent)
    assert said in sent[1], sent  # since the first day of it, after a restart too
    live.wrong = None
    live.pages = [[order(71)]]
    restart(shop)
    tick(shop, monkeypatch, 17, sent)
    assert "shop.example" not in sent[2] and "cannot be read" not in sent[2], sent
    assert due(shop) == {"service": "shop_link.due_work", "count": 1, "summary": "1 shop order waits to be posted."}


def test_an_asked_read_that_answers_takes_the_line_away(shop, live, monkeypatch):  # noqa: F811
    live.wrong = REFUSED_KEY
    tick(shop, monkeypatch, 15)
    refused = act(shop, "fetch_shop_orders")
    assert (refused["kind"], refused["code"]) == ("refusal", "key_refused"), refused
    assert due(shop)["count"] == 1
    live.wrong = None
    run(shop)
    assert due(shop)["count"] == 0


SLOW = {
    "limited": ((429, b"{}"), "The shop shop.example has limited the calls since 2026-11-15"),
    "down": ((503, b"<html>Back soon</html>"), "The shop shop.example has not answered since 2026-11-15"),
    "no-connection": (OSError("unreachable"), "The shop shop.example has not answered since 2026-11-15"),
    "route-off": ((404, b'{"code": "rest_no_route"}'),
                  "The shop shop.example has given no usable answer since 2026-11-15"),
}


@pytest.mark.parametrize("answer, said", SLOW.values(), ids=SLOW)
def test_a_limit_or_an_unreachable_shop_is_told_after_three_daily_runs(shop, live, monkeypatch, answer, said):  # noqa: F811
    live.wrong = answer
    for day in (15, 16):
        tick(shop, monkeypatch, day)
        restart(shop)
        tick(shop, monkeypatch, day)  # a second run of one day reads nothing and is not counted
        assert due(shop)["count"] == 0
    sent = []
    tick(shop, monkeypatch, 17, sent)
    assert due(shop)["count"] == 1 and said in sent[0], sent
    assert len(live.asked) == 3
    live.wrong = None
    tick(shop, monkeypatch, 18)
    assert due(shop)["count"] == 0
    # A new outage starts its own three runs.
    live.wrong = answer
    for day in (19, 20):
        tick(shop, monkeypatch, day)
        assert due(shop)["count"] == 0


def test_a_told_refusal_stays_told_when_the_shop_then_does_not_answer(shop, live, monkeypatch):  # noqa: F811
    live.wrong = REFUSED_KEY
    tick(shop, monkeypatch, 15)
    live.wrong = (503, b"down")
    tick(shop, monkeypatch, 16)
    assert "refused the sign-in since 2026-11-15" in due(shop)["summary"]
    live.wrong = FORBIDDEN_JSON
    tick(shop, monkeypatch, 17)
    assert "has not allowed the key to read since 2026-11-17" in due(shop)["summary"]


def test_a_refused_daily_read_of_a_refund_is_told_and_the_refund_keeps_waiting(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = FORBIDDEN_JSON
    tick(shop, monkeypatch, 15)
    tick(shop, monkeypatch, 16)
    said = due(shop)
    assert RIGHTS_STEP in said["summary"] and "close it" not in said["summary"], said
    assert said["count"] == 3  # the order, the refund still to read and the shop
    del live.refunds[81]
    run(shop)
    assert [row["shop_id"] for row in rows(shop) if row["kind"] == "refund"] == ["81"]
    assert "cannot be read" not in due(shop)["summary"]


# ---------- one order that cannot be read ----------

def answered(payload):
    return 200, json.dumps(payload).encode()


def broken(identifier=72, *refunds, **changes):
    """An order whose total is no amount, with what may be private where the amount belongs."""
    return order(identifier, *refunds) | ({"total": PRIVATE} if not changes else changes)


def posted_orders(engine):
    """Post every order that can post, one card at a time, and name them."""
    done = []
    while (card := act(engine, "post_shop_orders"))["kind"] == "card":
        done += approve(engine, card)["data"]["posted"]
    return done


UNREAD_LINE = ("On 2026-11-15 the shop's answer could not be read for order 72, which is still unread. If you record "
               "order 72 and any refunds of it by hand, close it with close_shop_row, kind order.")


def without(payload, field):
    return {key: value for key, value in payload.items() if key != field}


def with_line(identifier=72, **changes):
    payload = order(identifier)
    payload["line_items"][0].update(changes)
    return payload


BROKEN = {
    "bad-amount": broken(),
    "no-lines": without(order(72), "line_items"),
    "bad-date": order(72) | {"date_created_gmt": PRIVATE},
    "bad-modified": order(72) | {"date_modified_gmt": PRIVATE},
    "bad-refunds": order(72) | {"refunds": [{"number": PRIVATE}]},
    "number-sku": with_line(sku=123),
    "number-label": order(72) | {"tax_lines": [{"rate_id": 8, "label": 5}]},
    "surrogate-sku": with_line(sku="MUG\ud800"),
    "nul-sku": with_line(sku="MUG\x00"),
}


@pytest.mark.parametrize("bad", BROKEN.values(), ids=BROKEN)
def test_one_unreadable_order_leaves_the_others_of_its_page_and_is_told(shop, live, bad):  # noqa: F811
    live.pages = [[order(71), bad, order(73)]]
    first = run(shop)
    assert first["data"] == {"staged": 2} and "order 72" in first["text"], first
    assert UNREAD_LINE in listed(shop)
    summary = due(shop)["summary"]
    assert UNREAD_LINE in summary and summary.endswith("1 shop order waits to be read."), summary
    assert "2 shop orders wait to be posted." in summary and "held" not in summary
    assert due(shop)["count"] == 3
    row = by_id(shop)["72"]
    assert (row["state"], row["shop_total"], row["books_total"]) == ("held", None, None), row
    assert PRIVATE not in listed(shop) + summary + first["text"]
    assert posted_orders(shop) == ["71", "73"]
    assert by_id(shop)["72"]["reason"] == "shop_order_unread"


def test_the_daily_run_sets_aside_an_order_with_a_number_for_text(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71), with_line(sku=123)]]
    sent = []
    tick(shop, monkeypatch, 15, sent)
    assert sent and "for order 72, which is still unread" in sent[0], sent
    assert (by_id(shop)["71"]["state"], by_id(shop)["72"]["reason"]) == ("staged", "shop_order_unread")


@pytest.mark.parametrize("size, others", [(3, [order(72) | {"date_modified_gmt": PRIVATE}]), (100, [order(72)])],
                         ids=["with-an-undated-order", "full-page"])
def test_a_zone_in_one_change_time_does_not_stop_the_page(shop, live, size, others):  # noqa: F811
    zoned = order(71) | {"date_modified_gmt": "2026-11-15T12:00:00Z"}
    live.pages = [[zoned, *others, *(order(number) for number in range(100, 98 + size))]]
    unread = 1 if size == 3 else 0
    assert run(shop)["data"] == {"staged": size - unread}
    assert f"{size - unread} shop orders wait to be posted." in due(shop)["summary"]


@pytest.mark.parametrize("sku", [123, "MUG\ud800"], ids=["number", "surrogate"])
def test_a_refund_with_a_sku_that_is_no_text_is_set_aside(shop, live, sku):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = answered({"id": 81, "date_created_gmt": "2026-11-15T13:00:00", "amount": "10.26",
                                 "line_items": [{"sku": sku, "quantity": -1}]})
    run(shop)
    assert "could not be read for refund 81 of order 71" in run(shop)["text"]


def test_a_line_with_no_sku_is_read_and_held_for_its_item(shop, live):  # noqa: F811
    live.pages = [[with_line(sku=None)]]
    assert run(shop)["data"] == {"staged": 1}
    assert posted_orders(shop) == []
    assert by_id(shop)["72"]["reason"] == "shop_unknown_item"


def test_an_order_held_for_its_total_drops_the_books_total_when_it_turns_unreadable(shop, live):  # noqa: F811
    live.pages = [[order(72) | {"total": "20.53"}], [broken(72)]]
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    assert by_id(shop)["72"]["books_total"] == "20.52"
    run(shop)
    row = by_id(shop)["72"]
    assert (row["reason"], row["books_total"]) == ("shop_order_unread", None), row
    assert act(shop, "post_shop_orders")["code"] == "nothing_to_post"


def test_a_posted_order_that_turns_unreadable_is_not_asked_to_be_recorded_again(shop, live):  # noqa: F811
    live.pages = [[order(72)], [broken(72)]]
    run(shop)
    posted_orders(shop)
    said = run(shop)["text"]
    for text in (said, listed(shop).split("\n")[0], due(shop)["summary"]):
        assert ("order 72, which is still unread. It is already posted in these books; only its last change was not "
                "read. Closing it with close_shop_row, kind order, stops the asking. What was posted stays.") in text
        assert "record order 72" not in text, text


def test_an_unreadable_order_is_asked_again_and_posted_once(shop, live):  # noqa: F811
    live.pages = [[broken(72)], [order(73)]]
    live.refunds[72] = answered(broken(72))
    run(shop)
    before = counts(shop)
    assert act(shop, "post_shop_orders")["kind"] in ("card", "refusal")
    again = run(shop)  # the owner asks: the unread order takes its turn
    assert live.asked == ["orders", 72] and again["data"] == {"staged": 0}, again
    assert run(shop)["data"] == {"staged": 1}  # later orders come
    restart(shop)
    live.refunds[72] = answered(order(72, 82))
    read = run(shop)
    assert read["data"] == {"staged": 1}, read
    assert live.asked == ["orders", 72, "orders", 72]
    assert "unread" not in listed(shop)
    assert (by_id(shop)["72"]["state"], by_id(shop)["72"]["shop_total"]) == ("staged", "20.52")
    assert counts(shop) == before
    assert by_id(shop)["72"]["message"] is None


def test_a_refund_of_an_order_read_later_is_read(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[broken(71)]]
    live.refunds[71] = answered(order(71, 81))
    run(shop)
    run(shop)
    assert run(shop)["data"] == {"staged": 1}
    assert live.asked == ["orders", 71, 81]
    assert posted_orders(shop) == ["71"]
    assert approve(shop, act(shop, "post_shop_refunds"))["data"] == {"posted": ["81"], "held": []}


def test_the_daily_run_asks_for_an_unread_order_again_after_a_week(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[broken(72)]]
    live.refunds[72] = answered(broken(72))
    for day in range(15, 24):
        tick(shop, monkeypatch, day)
        restart(shop)
    assert live.asked == ["orders"] * 7 + [72, "orders"]
    live.refunds[72] = answered(order(72))
    for day in range(24, 31):
        tick(shop, monkeypatch, day)
    assert live.asked.count(72) == 2
    assert posted_orders(shop) == ["72"]
    assert "unread" not in listed(shop)


def test_a_page_of_orders_with_an_unreadable_one_goes_on_to_the_next_page(shop, live, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(connector_call, "_send_keyed", lambda request: asked.append(request.url) or live.send(request))
    live.pages = [[broken(100), *(order(number) for number in range(101, 200))], [order(300)]]
    assert run(shop)["data"] == {"staged": 99}
    assert run(shop)["data"] == {"staged": 1}
    assert "100" in parse_qs(urlsplit(asked[1]).query)["exclude"][0].split(",")


def test_an_order_without_a_number_still_refuses_the_page_and_is_told(shop, live, monkeypatch):  # noqa: F811
    bad = without(order(72), "id")
    for day in (15, 16, 17):
        live.pages = [[order(71), bad]]
        tick(shop, monkeypatch, day)
    assert rows(shop) == []
    assert "has given no usable answer since 2026-11-15" in due(shop)["summary"]


def test_the_owner_closes_an_unread_order_by_its_number(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[broken(72, 82)]]
    live.refunds[72] = answered(broken(72, 82))
    live.refunds[82] = (200, json.dumps({"id": 82, "date_created_gmt": "2026-11-15T13:00:00", "amount": "10.26",
                                         "line_items": [{"sku": "MUG", "quantity": -1}]}).encode())
    run(shop)
    before = counts(shop)
    card = act(shop, "close_shop_row", kind="order", shop_id="72")
    assert card["kind"] == "card" and "not read from the shop" in str(card["rows"]), card
    approve(shop, card)
    assert (by_id(shop)["72"]["state"], by_id(shop)["72"]["shop_total"]) == ("closed", None)
    assert "which is still unread" not in listed(shop)
    live.pages = [[broken(72, 82)], [order(72, 82)]]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    for _ in range(4):
        run(shop)
    assert 72 not in live.asked  # closed: not asked for again
    assert by_id(shop)["72"]["state"] == "closed"
    assert act(shop, "post_shop_orders")["code"] == "nothing_to_post"
    assert act(shop, "close_shop_row", kind="order", shop_id="72")["kind"] == "refusal"
    # Its refund was listed: it is read, and held for the owner to record by hand.
    approve(shop, act(shop, "post_shop_refunds"))
    assert by_id(shop)["82"]["reason"] == "shop_order_closed"
    assert counts(shop) == before


def test_an_order_that_turns_unreadable_does_not_post_as_first_read(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(72)], [broken(72)], [order(72)]]
    run(shop)
    stale = act(shop, "post_shop_orders")
    run(shop)
    before = counts(shop)
    later = door.approve(shop, stale["card_id"], stale["digest"], door.person(shop))
    assert later["kind"] != "posted", later
    assert posted_orders(shop) == []
    assert counts(shop) == before
    assert by_id(shop)["72"]["reason"] == "shop_order_unread"
    live.refunds[72] = answered(order(72))
    run(shop)  # the order again, as it was
    assert posted_orders(shop) == ["72"]


def test_a_posted_order_that_turns_unreadable_is_told_and_never_posts_twice(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(72)], [broken(72)]]
    run(shop)
    assert posted_orders(shop) == ["72"]
    before = counts(shop)
    run(shop)
    assert "order 72, which is still unread" in due(shop)["summary"]
    assert by_id(shop)["72"]["state"] == "posted"
    live.refunds[72] = answered(order(72, 82))
    run(shop)
    assert "which is still unread" not in listed(shop) and by_id(shop)["72"]["state"] == "posted"
    assert act(shop, "post_shop_orders")["code"] == "nothing_to_post"
    assert counts(shop) == before
    run(shop)  # its new refund
    assert by_id(shop)["82"]["state"] == "staged"


def test_the_owner_closes_an_unread_posted_order(shop, live):  # noqa: F811
    live.pages = [[order(72)], [broken(72)]]
    run(shop)
    posted_orders(shop)
    run(shop)
    before = counts(shop)
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="72"))
    assert by_id(shop)["72"]["state"] == "posted"
    assert "which is still unread" not in listed(shop)
    assert due(shop)["count"] == 0 and counts(shop) == before


def test_an_unread_order_the_shop_no_longer_has_stays_held(shop, live):  # noqa: F811
    live.pages = [[broken(72)]]
    live.refunds[72] = (404, b'{"code": "woocommerce_rest_shop_order_invalid_id"}')
    run(shop)
    assert "Order 72 is no longer at the shop." in run(shop)["text"]
    assert "which is still unread" not in listed(shop)
    assert due(shop) == {"service": "shop_link.due_work", "count": 1, "summary": "1 shop order is held."}
    assert posted_orders(shop) == []
    assert "no longer has order 72" in by_id(shop)["72"]["message"]
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="72"))
    assert due(shop)["count"] == 0


def test_a_refused_retry_of_an_unread_order_keeps_it_and_names_the_rights(shop, live):  # noqa: F811
    live.pages = [[broken(72)]]
    live.refunds[72] = FORBIDDEN_JSON
    run(shop)
    said = run(shop)
    assert said["text"].startswith("Fetched 0 new shop rows. Order 72 was not read."), said
    assert "right to read orders and refunds" in said["text"]
    assert "Check the key's rights in the shop." in due(shop)["summary"]
    assert "close it" not in due(shop)["summary"]
    live.refunds[72] = answered(order(72))
    run(shop)
    run(shop)
    assert posted_orders(shop) == ["72"]


# ---------- the key's rights after a refused retry ----------

@pytest.mark.parametrize("answer", [FORBIDDEN_JSON, (403, b"<html>Forbidden</html>")], ids=["json", "page"])
def test_after_a_forbidden_retry_the_owner_is_sent_to_the_keys_rights(shop, live, monkeypatch, answer):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(3):
        run(shop)
    live.refunds[81] = answer
    said = run(shop)["text"]
    assert said.endswith("Check in the shop that the key's user has the right to read orders and refunds."), said
    restart(shop)
    for text in (listed(shop).split("\n")[0], due(shop)["summary"]):
        assert "refund 81 of order 71, which is still unread" in text, text
        assert "Check the key's rights in the shop." in text and "close it" not in text, text
    # An answer for the refund brings the usual words back.
    live.refunds[81] = (200, b"not json")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    run(shop)  # new orders
    run(shop)  # the refund again
    assert "close it with close_shop_row" in due(shop)["summary"]
    assert "rights" not in due(shop)["summary"]


# ---------- a reason longer than the books keep ----------

@pytest.mark.parametrize("assets", [2, 9, 60])
def test_a_long_reason_for_a_held_refund_is_cut_and_keeps_the_way_out(shop, live, monkeypatch, assets):  # noqa: F811
    from erpclaw_sales import service, tables as sales

    live.pages = [[order(71, 81)]]
    run(shop)
    run(shop)
    assert posted_orders(shop) == ["71"]
    names = [f"FA-2026-{number:05d}" for number in range(1, assets + 1)]
    real = service._income_lines

    def counted(ctx, posting_id):
        line = next(iter(real(ctx, posting_id)))
        return {"proceeds": names, "lines": [{"line": line, "asset": name} for name in names]}

    monkeypatch.setattr(service, "_counted", counted)
    with shop.connect() as conn:
        invoice = conn.scalar(select(sales.invoice.c.number).where(sales.invoice.c.outside_order_id == "shop:71"))
    before = counts(shop)
    card = act(shop, "post_shop_refunds")
    assert card["kind"] == "card", card
    assert approve(shop, card)["data"] == {"posted": [], "held": ["81"]}
    message = by_id(shop)["81"]["message"]
    assert len(message) <= 500, len(message)
    assert message.startswith(f"{invoice} has income counted for the sale of assets FA-2026-00001, "), message
    assert "Reverse the disposals of " in message, message
    assert message.endswith("which then count only what is left. Scrap if nothing is left."), message
    if assets == 2:
        assert message.count("FA-2026-00002") == 3, message  # short enough: as Sales says it
    assert counts(shop) == before
    again = act(shop, "post_shop_refunds")
    assert again["code"] == "nothing_to_post", again


# ---------- two companies ----------

def read_for(engine, company_id, kind):
    """One read of one company's shop, as the daily run ("tick") or a person ("asked") makes it."""
    contract = REGISTRY.contracts["fetch_shop_orders"]
    with engine.begin() as conn:
        ctx = company_ctx(conn, company_id=company_id, company_name=conn.scalar(
            select(m.company.c.name).where(m.company.c.id == company_id)))
        with approval_scope._running_as("shop_link", company_id=ctx.company_id):
            with outside_runs.budget("shop_link", kind, 1, 60), outside.for_books(conn):
                return contract.run(ctx, contract.input_model.model_validate({}))


def due_for(engine, company_id):
    service = REGISTRY.services["shop_link.due_work"]
    with engine.connect() as conn:
        ctx = company_ctx(conn, company_name=conn.scalar(select(m.company.c.name).where(
            m.company.c.id == company_id)))
        out = service.fn(ctx, service.input_model.model_validate({}))
    return out if isinstance(out, dict) else out.model_dump()


def second_company(engine):
    """A second company in these books with its own shop setup. Returns the first and the second company's id."""
    with engine.connect() as conn:
        first = conn.scalar(select(m.company.c.id))
    other = create_company(engine, "Harbor Co")
    owner = door.person(engine)

    def save(action, **fields):
        card = approvals.propose(engine, REGISTRY.contracts[action], fields, principal=owner, company_id=other)
        done = approvals.approve(engine, card.approval_id, card.digest)
        assert done.status == "committed", done.text

    save("add_customer", name="Online Shop Customers")
    save("add_account", number="1250", name="Shop clearing", parent="1000")
    save("change_account", account="1250", role="provider_clearing")
    save("add_account", number="4300", name="Shipping income", parent="4000")
    save("set_up_shop", kind="woocommerce", customer="Online Shop Customers", clearing_account="1250",
         shipping_account="4300", tax_map={}, first_order_date="2026-11-15")
    return first, other


@pytest.mark.postgres_only(reason="needs a second company in the same books; SQLite books hold one company")
def test_each_company_is_told_its_own_refusal_and_unread_order(shop, live, monkeypatch):  # noqa: F811
    first, other = second_company(shop)
    live.wrong = REFUSED_KEY
    read_for(shop, other, "tick")
    restart(shop)
    assert "refused the sign-in" in due_for(shop, other)["summary"]
    assert due_for(shop, first)["count"] == 0
    live.wrong = None
    live.pages = [[broken(72)]]
    read_for(shop, first, "tick")
    assert "order 72, which is still unread" in due_for(shop, first)["summary"]
    said = due_for(shop, other)["summary"]
    assert "refused the sign-in" in said and "order 72" not in said, said
    # The second company's good read takes away its own line and leaves the first company's order.
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    live.pages = [[order(73)]]
    read_for(shop, other, "tick")
    assert due_for(shop, other)["count"] == 1 and "refused" not in due_for(shop, other)["summary"]
    assert "order 72, which is still unread" in due_for(shop, first)["summary"]
    assert due_for(shop, first)["count"] == 1


# ---------- a retry inside an outage, and the key ----------

def unread_refund_in_the_daily_run(shop, live, monkeypatch):
    """The daily run lists refund 81 and cannot read it on the 16th, so it asks again on the 23rd."""
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for day in range(15, 21):
        tick(shop, monkeypatch, day)
    assert live.asked == ["orders", 81] + ["orders"] * 4


def test_a_refused_daily_retry_is_one_of_the_three_runs(shop, live, monkeypatch):  # noqa: F811
    unread_refund_in_the_daily_run(shop, live, monkeypatch)
    live.wrong = (503, b"down")
    for day in (21, 22):
        tick(shop, monkeypatch, day)
        restart(shop)
        assert "cannot be read" not in due(shop)["summary"]
    tick(shop, monkeypatch, 23)
    assert live.asked[-1] == 81
    assert "The shop shop.example has not answered since 2026-11-21" in due(shop)["summary"]


def test_a_refused_key_on_a_daily_retry_is_told_that_day(shop, live, monkeypatch):  # noqa: F811
    unread_refund_in_the_daily_run(shop, live, monkeypatch)
    for day in (21, 22):
        tick(shop, monkeypatch, day)
    live.refunds[81] = REFUSED_KEY
    tick(shop, monkeypatch, 23)
    assert "The shop shop.example has refused the sign-in since 2026-11-23" in due(shop)["summary"]


@pytest.mark.parametrize("answer, told", [
    (answered({"billing": PRIVATE}), False),
    ((400, b'{"code": "other"}'), False),
    ((200, b"not json"), True),
], ids=["wrong-shape", "refused-with-json", "not-json"])
def test_a_retry_that_the_shop_answers_takes_the_key_line_away(shop, live, monkeypatch, answer, told):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(3):
        run(shop)
    live.wrong = REFUSED_KEY
    tick(shop, monkeypatch, 16)
    assert "refused the sign-in" in due(shop)["summary"]
    live.wrong = None
    live.refunds[81] = answer
    run(shop)
    assert live.asked[-1] == 81
    assert ("refused the sign-in since" in due(shop)["summary"]) is told, due(shop)


def test_the_daily_run_tells_that_no_key_is_set(shop, live, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connector_call, "_key_value", lambda *args: None)
    sent = []
    tick(shop, monkeypatch, 15, sent)
    said = ("The shop shop.example has had no key to be asked with since 2026-11-15, so nothing is read from it. Add "
            "the shop's key in the ERPClaw app's settings, then run fetch_shop_orders.")
    assert said in due(shop)["summary"] and due(shop)["count"] == 1, due(shop)
    assert sent and said in sent[0], sent
    restart(shop)
    # A key is set and the shop is down: that is the first run of an outage.
    monkeypatch.setattr(connector_call, "_key_value", lambda *args: "a:b")
    live.wrong = (503, b"down")
    tick(shop, monkeypatch, 16)
    assert due(shop)["count"] == 0, due(shop)
    live.wrong = None
    tick(shop, monkeypatch, 17)
    assert due(shop)["count"] == 0


def test_a_later_refusal_of_another_kind_drops_the_words_about_the_key(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(3):
        run(shop)
    live.refunds[81] = REFUSED_KEY
    run(shop)
    assert "At the last try the shop refused the sign-in." in listed(shop)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    run(shop)  # new orders
    live.refunds[81] = (503, b"down")
    run(shop)  # the refund again
    assert live.asked[-1] == 81
    text = listed(shop).split("\n")[0]
    assert "At the last try" not in text and "close it with close_shop_row" in text, text
