"""A refund the shop cannot give readably is set aside, asked again, and the owner is told."""
import asyncio
import json
from datetime import date
from urllib.parse import urlsplit

import pytest

from erpclaw_core import connector_call, door
from erpclaw_books_server import due_work
from tests.books_server.test_books_server_helpers import make_settings

from tests.shop_link.scenarios import DAY, ORDERS, act, approve
from tests.shop_link.test_shop_orders import by_id, counts, plain_order, rows, shop, shop_off_in_demo_books  # noqa: F401

# Stands for what a shop's answer may carry and no text of ours may repeat.
PRIVATE = "Buyer Person, 1 Private Street"


def refund_body(identifier):
    return 200, json.dumps({"id": identifier, "date_created_gmt": "2026-11-15T13:00:00", "amount": "10.26",
                            "line_items": [{"sku": "MUG", "quantity": -1}]}).encode()


class Shop:
    """A live shop stood in for at the transport: order pages in turn, and one answer per refund."""

    def __init__(self):
        self.pages = []
        self.refunds = {}
        self.asked = []
        self.wrong = None  # what every path answers when the shop's address is wrong

    def send(self, request):
        path = urlsplit(request.url).path
        if self.wrong:
            self.asked.append("orders" if path == ORDERS else int(path.rsplit("/", 1)[1]))
            return self.wrong
        if path == ORDERS:
            self.asked.append("orders")
            return 200, json.dumps(self.pages.pop(0) if self.pages else []).encode()
        identifier = int(path.rsplit("/", 1)[1])
        self.asked.append(identifier)
        answer = self.refunds.get(identifier) or refund_body(identifier)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def live(shop, monkeypatch):  # noqa: F811
    stand_in = Shop()
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR")
    monkeypatch.setattr(connector_call, "_key_value", lambda *args: "a:b")
    monkeypatch.setattr(connector_call, "_send_keyed", stand_in.send)
    return stand_in


def order(identifier=71, *refunds):
    return plain_order(identifier) | {"refunds": [{"id": number} for number in refunds]}


def run(shop):
    answer = act(shop, "fetch_shop_orders")
    assert answer["kind"] == "read", answer
    return answer


def listed(engine):
    return act(engine, "list_shop_orders")["text"]


def due(engine):
    return next(part for part in due_work.collect(engine)["services"] if part["service"] == "shop_link.due_work")


def tick(engine, monkeypatch, day, sent=None):
    """The daily run of the books server on one day of November."""
    async def notify(message, url):
        if sent is not None:
            sent.append(message)

    today = date(2026, 11, day)
    monkeypatch.setenv("ERPCLAW_TODAY", today.isoformat())
    asyncio.run(due_work.run_tick(engine, make_settings(due_hour=0), due_work.DueWorkState(), notify=notify,
                                  today=today))


def waiting_again(engine, identifier):
    row = by_id(engine)[identifier]
    return (row["state"], row["reason"], row["message"]) == ("staged", None, None)


def refund_rows(engine):
    return [(row["shop_id"], row["state"], row["shop_total"]) for row in rows(engine) if row["kind"] == "refund"]


def refunds_read(engine):
    return sorted(row["shop_id"] for row in rows(engine) if row["kind"] == "refund")


UNREADABLE = {
    "not-json": ((200, f"<html>{PRIVATE}</html>".encode()), "the shop's answer could not be read"),
    "server-error": ((500, f"<html>{PRIVATE}</html>".encode()), "the shop's answer could not be read"),
    "wrong-shape": ((200, json.dumps({"billing": PRIVATE}).encode()), "the shop's answer could not be read"),
    "bad-amount": ((200, json.dumps({"id": 81, "date_created_gmt": "2026-11-15T13:00:00", "amount": PRIVATE,
                                     "line_items": []}).encode()), "the shop's answer could not be read"),
    "html-404": ((404, f"<html>{PRIVATE}</html>".encode()), "the shop's answer could not be read"),
    "refused": ((400, json.dumps({"code": "other", "message": PRIVATE}).encode()), "the shop refused the request"),
}


@pytest.mark.parametrize("answer, why", UNREADABLE.values(), ids=UNREADABLE)
def test_one_unread_refund_does_not_stop_the_others_or_new_orders(shop, live, monkeypatch, answer, why):  # noqa: F811
    live.pages = [[order(71, 81, 82)], [order(72)]]
    live.refunds[81] = answer
    run(shop)
    set_aside = run(shop)
    assert set_aside["data"] == {"staged": 0}
    assert f"{why} for refund 81 of order 71" in set_aside["text"]
    assert run(shop)["data"] == {"staged": 1}
    assert run(shop)["data"] == {"staged": 1}
    assert live.asked == ["orders", 81, 82, "orders"]
    assert refunds_read(shop) == ["82"] and "72" in by_id(shop)

    # A later run asks for it again, and new orders are read between the tries.
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    live.pages = [[order(73)]]
    run(shop)
    assert run(shop)["data"] == {"staged": 1}
    run(shop)
    assert live.asked[4:] == [81, "orders", 81]
    said = [set_aside["text"], listed(shop), due(shop)["summary"]]
    assert not [text for text in said if PRIVATE in text or "Buyer" in text]


def test_the_owner_is_told_until_the_refund_is_read(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="71"))
    run(shop)
    line = (f"On {DAY} the shop's answer could not be read for refund 81 of order 71, which is still unread. "
            "If you record refund 81 by hand, close it with close_shop_row, kind refund.")
    assert line in listed(shop)
    assert due(shop) == {"service": "shop_link.due_work", "count": 1,
                         "summary": f"{line} 1 shop refund waits to be read."}
    assert due_work.page_line(due_work.collect(shop)).count("refund 81 of order 71") == 1

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    run(shop)  # new orders
    run(shop)  # the refund again, still unread: the date is that of the last try
    assert "On 2026-11-16" in listed(shop)
    del live.refunds[81]
    run(shop)
    assert run(shop)["data"] == {"staged": 1}
    assert "unread" not in listed(shop)
    assert due(shop)["count"] == 0


def test_the_last_refusal_is_the_one_shown(shop, live):  # noqa: F811
    live.pages = [[order(71, 81), order(72, 82)]]
    live.refunds[81] = (200, b"not json")
    live.refunds[82] = (400, b"{}")
    run(shop)
    run(shop)
    run(shop)
    assert ("the shop refused the request for refund 82 of order 72, which is still unread. "
            "1 more refund is unread. If you record refund 82 by hand, close it with close_shop_row, "
            "kind refund.") in listed(shop)
    assert due(shop)["count"] == 4  # two staged orders and two unread refunds


def test_a_refund_the_shop_no_longer_has_is_no_longer_told(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    run(shop)
    assert "refund 81" in listed(shop)
    live.refunds[81] = (404, b'{"code": "woocommerce_rest_shop_order_refund_invalid_id"}')
    run(shop)  # new orders
    assert "no longer at the shop" in run(shop)["text"]
    assert "unread" not in listed(shop)


WHOLE_SHOP = {
    "sign-in": ((401, b'{"code": "woocommerce_rest_cannot_view"}'), "key_refused"),
    "forbidden": ((403, b"<html>Forbidden</html>"), "provider_answer_bad"),
    "limited": ((429, b"{}"), "rate_limited"),
    "route-off": ((404, b'{"code": "rest_no_route"}'), "provider_refused"),
    "maintenance": ((503, b"<html>Back soon</html>"), "outside_unavailable"),
    "moved": ((301, b""), "outside_unavailable"),
    "no-connection": (OSError("unreachable"), "outside_unavailable"),
}


@pytest.mark.parametrize("answer, code", WHOLE_SHOP.values(), ids=WHOLE_SHOP)
def test_a_refusal_of_the_whole_shop_stops_the_run(shop, live, answer, code):  # noqa: F811
    live.pages = [[order(71, 81, 82)]]
    live.refunds[81] = answer
    run(shop)
    refused = act(shop, "fetch_shop_orders")
    assert (refused["kind"], refused["code"]) == ("refusal", code), refused
    assert "unread" not in listed(shop)
    del live.refunds[81]
    run(shop)
    assert live.asked == ["orders", 81, 81]


def test_an_order_with_an_unread_refund_does_not_post(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    stale = act(shop, "post_shop_orders")
    assert stale["kind"] == "card", stale
    run(shop)
    before = counts(shop)
    later = door.approve(shop, stale["card_id"], stale["digest"], door.person(shop))
    assert later["kind"] != "posted", later
    approve(shop, act(shop, "post_shop_orders"))
    held = by_id(shop)["71"]
    assert (held["state"], held["reason"], held["message"]) == (
        "held", "shop_refund_unread", "Refund 81 of this order has not been read, so the order is not posted. "
        "Fetch from the shop again, or record both by hand, close this row and close refund 81 by its number "
        "(close_shop_row, kind refund).")
    assert counts(shop) == before

    del live.refunds[81]
    run(shop)  # new orders
    run(shop)  # the refund again
    assert waiting_again(shop, "71")
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}


def test_an_unread_refund_leaves_other_orders_to_post(shop, live):  # noqa: F811
    live.pages = [[order(71, 81), order(72)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    run(shop)
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["72"], "held": ["71"]}


def test_a_set_aside_refund_counts_in_the_daily_calls(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(4):
        run(shop)
    refused = act(shop, "fetch_shop_orders")
    assert refused["code"] == "shop_fetch_budget_exceeded"
    assert len(live.asked) == 4


def test_the_daily_run_sets_it_aside_and_tells(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)], [order(72)]]
    live.refunds[81] = (200, b"not json")
    sent = []

    async def notify(message, url):
        sent.append(message)

    state = due_work.DueWorkState()
    for day in ("2026-11-15", "2026-11-16", "2026-11-17"):
        monkeypatch.setenv("ERPCLAW_TODAY", day)
        asyncio.run(due_work.run_tick(shop, make_settings(due_hour=0), state, notify=notify,
                                      today=date.fromisoformat(day)))
    assert live.asked == ["orders", 81, "orders"]
    assert "72" in by_id(shop)
    assert "refund 81 of order 71" in sent[-1]


def test_the_owner_closes_an_unread_refund_by_its_number(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    held = by_id(shop)["71"]["message"]
    assert held == ("Refund 81 of this order has not been read, so the order is not posted. Fetch from the shop "
                    "again, or record both by hand, close this row and close refund 81 by its number "
                    "(close_shop_row, kind refund).")
    approve(shop, act(shop, "close_shop_row", kind="order", shop_id="71"))
    before = counts(shop)
    card = act(shop, "close_shop_row", kind="refund", shop_id="81")
    assert card["kind"] == "card", card
    assert "not read from the shop" in str(card["rows"])
    approve(shop, card)
    assert refund_rows(shop) == [("81", "closed", None)]
    assert "unread" not in listed(shop)
    assert due(shop)["count"] == 0

    # The shop answers later and lists the refund again: it is not asked for and not staged.
    del live.refunds[81]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    live.pages = [[order(71, 81)], [order(71, 81)], [order(71, 81)]]
    for _ in range(3):
        run(shop)
    assert live.asked == ["orders", 81, "orders", "orders", "orders"]
    assert refund_rows(shop) == [("81", "closed", None)]
    assert act(shop, "post_shop_refunds")["code"] == "nothing_to_post"
    assert act(shop, "close_shop_row", kind="refund", shop_id="81")["kind"] == "refusal"
    assert counts(shop) == before


def test_an_order_stays_held_when_only_its_unread_refund_was_closed(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    run(shop)
    before = counts(shop)
    approve(shop, act(shop, "close_shop_row", kind="refund", shop_id="81"))
    approve(shop, act(shop, "post_shop_orders"))
    held = by_id(shop)["71"]
    assert (held["state"], held["reason"], held["message"]) == (
        "held", "shop_refund_unread", "Refund 81 of this order was closed by hand before it was read, so the order "
        "is not posted. Record this order by hand and close this row.")
    assert counts(shop) == before


def test_a_backlog_of_order_pages_goes_before_an_unread_refund(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)], [order(number) for number in range(100, 200)], [order(300)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(4):
        run(shop)
    assert live.asked == ["orders", 81, "orders", "orders"]


def test_the_daily_run_asks_for_an_unread_refund_again_after_a_week(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for day in range(15, 25):
        tick(shop, monkeypatch, day)
    assert live.asked == ["orders", 81] + ["orders"] * 6 + [81, "orders"]
    # The owner's own fetch does not wait the week.
    run(shop)
    assert live.asked[-1] == 81


def test_the_daily_run_reads_orders_on_most_days_with_many_unread_refunds(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81, 82, 83, 84)]]
    for number in (81, 82, 83, 84):
        live.refunds[number] = (200, b"not json")
    for day in range(15, 30):
        tick(shop, monkeypatch, day)
    assert live.asked[:5] == ["orders", 81, 82, 83, 84]
    assert live.asked[5:] == ["orders"] * 3 + [81] + ["orders"] * 2 + [82] + ["orders"] * 2 + [83]


def test_an_order_with_a_refund_not_tried_yet_does_not_post(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)]]
    run(shop)
    stale = act(shop, "post_shop_orders")
    run(shop)
    before = counts(shop)
    later = door.approve(shop, stale["card_id"], stale["digest"], door.person(shop))
    assert later["kind"] != "posted", later
    approve(shop, act(shop, "post_shop_orders"))
    held = by_id(shop)["71"]
    assert (held["state"], held["reason"], held["message"]) == (
        "held", "shop_refund_unread", "Refund 81 of this order is not read yet. Fetch from the shop again first. "
        "If the shop does not answer for it, record the order and the refund by hand, close this row and close "
        "refund 81 by its number (close_shop_row, kind refund).")
    assert counts(shop) == before
    run(shop)
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}


def test_a_wrong_shop_address_still_refuses_the_whole_run(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81)]]
    run(shop)
    live.wrong = (404, f"<html>{PRIVATE}</html>".encode())
    assert "refund 81 of order 71, which is still unread" in run(shop)["text"]
    for _ in range(2):
        refused = act(shop, "fetch_shop_orders")
        assert (refused["kind"], refused["code"]) == ("refusal", "provider_answer_bad"), refused
    assert live.asked == ["orders", 81, "orders", "orders"]
    assert "refund 81" in listed(shop)
    live.wrong = None
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    run(shop)  # new orders
    run(shop)  # the refund again
    assert refunds_read(shop) == ["81"]


GONE = (404, b'{"code": "woocommerce_rest_shop_order_refund_invalid_id"}')


def test_a_refund_listed_after_its_order_posted_is_read_and_posted(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)]]
    run(shop)
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}
    run(shop)  # the order again, now with its refund
    assert run(shop)["data"] == {"staged": 1}
    assert live.asked == ["orders", "orders", 81]
    before = counts(shop)
    assert approve(shop, act(shop, "post_shop_refunds"))["data"] == {"posted": ["81"], "held": []}
    assert counts(shop) != before
    assert refund_rows(shop) == [("81", "posted", "10.26")]
    assert due(shop)["count"] == 0


def test_the_notice_names_the_close_step_when_the_order_is_posted(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    run(shop)
    step = "If you record refund 81 by hand, close it with close_shop_row, kind refund."
    said = run(shop)["text"]
    assert said.endswith(step), said
    assert listed(shop).split("\n")[0].endswith(step)
    assert due(shop)["summary"].endswith(f"{step} 1 shop refund waits to be read.")
    before = counts(shop)
    approve(shop, act(shop, "close_shop_row", kind="refund", shop_id="81"))
    assert act(shop, "post_shop_refunds")["code"] == "nothing_to_post"
    assert due(shop)["count"] == 0 and counts(shop) == before


def test_new_unread_refunds_do_not_keep_an_older_one_from_being_asked_again(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(number, number + 10)] for number in range(71, 90)]
    for number in range(81, 100):
        live.refunds[number] = (200, b"not json")
    for day in (15, 16):
        tick(shop, monkeypatch, day)
    assert live.asked == ["orders", 81]
    del live.refunds[81]
    for day in range(17, 31):
        tick(shop, monkeypatch, day)
    assert live.asked.count(81) == 2
    assert "81" in refunds_read(shop)


@pytest.mark.parametrize("answer", [None, GONE], ids=["read", "gone"])
def test_a_retry_that_is_answered_leaves_days_for_orders(shop, live, monkeypatch, answer):  # noqa: F811
    numbers = (81, 82, 83, 84, 85)
    live.pages = [[order(71, *numbers)]]
    for number in numbers:
        live.refunds[number] = (200, b"not json")
    for day in range(15, 21):
        tick(shop, monkeypatch, day)
    assert live.asked == ["orders", *numbers]
    live.refunds = dict.fromkeys(numbers, answer)
    for day in range(21, 30):
        tick(shop, monkeypatch, day)
    assert live.asked[6:] == ["orders"] * 2 + [81] + ["orders"] * 2 + [82] + ["orders"] * 2 + [83]


def test_the_daily_line_says_that_refunds_wait_to_be_read(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)], [order(72, 82, 83)]]
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    run(shop)
    step = ("Run fetch_shop_orders. If the shop does not answer for refund {}, record it by hand and close it "
            "with close_shop_row, kind refund.")
    assert due(shop) == {"service": "shop_link.due_work", "count": 1,
                         "summary": f"{step.format(81)} 1 shop refund waits to be read."}
    run(shop)  # refund 81
    assert due(shop)["count"] == 0
    run(shop)  # order 72
    assert due(shop) == {"service": "shop_link.due_work", "count": 3,
                         "summary": f"{step.format(82)} 1 shop order waits to be posted. "
                                    "2 shop refunds wait to be read."}


@pytest.mark.parametrize("answer", [None, GONE], ids=["read", "gone"])
def test_an_order_held_for_a_refund_goes_back_to_waiting(shop, live, answer):  # noqa: F811
    live.pages = [[order(71, 81, 82)]]
    live.refunds = dict.fromkeys((81, 82), answer)
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    assert by_id(shop)["71"]["state"] == "held"
    run(shop)  # one of the two: the order is still held, for the other one
    held = by_id(shop)["71"]
    assert held["state"] == "held" and held["message"].startswith("Refund 82 of this order is not read yet.")
    run(shop)
    assert waiting_again(shop, "71")
    assert "of this order" not in listed(shop)
    assert due(shop) == {"service": "shop_link.due_work", "count": 1, "summary": "1 shop order waits to be posted."}
    assert approve(shop, act(shop, "post_shop_orders"))["data"] == {"posted": ["71"], "held": []}


def test_an_order_held_for_a_refund_says_what_holds_it_now(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    run(shop)  # the refund is set aside
    held = by_id(shop)["71"]
    assert held["state"] == "held" and held["message"].startswith("Refund 81 of this order has not been read")


DOWN = WHOLE_SHOP["maintenance"][0]

SIGN_IN = "The shop refused the sign-in. Check the shop's key in the ERPClaw app's settings."
RIGHTS = ("The shop did not allow the key to read it. Check in the shop that the key's user has the right to read "
          "orders and refunds.")
NO_ANSWER = "shop.example did not answer. Nothing was changed."
SAID_ON_A_RETRY = {
    "sign-in": SIGN_IN,
    "forbidden": RIGHTS,
    "limited": "The provider is limiting calls right now. Try again later.",
    "route-off": "The provider refused the request; nothing was changed.",
    "maintenance": NO_ANSWER,
    "moved": NO_ANSWER,
    "no-connection": NO_ANSWER,
}


@pytest.mark.parametrize("kind", WHOLE_SHOP)
def test_a_refused_retry_passes_the_turn_back_to_the_orders(shop, live, monkeypatch, kind):  # noqa: F811
    answer, code = WHOLE_SHOP[kind]
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(3):
        run(shop)
    live.refunds[81] = answer
    said = run(shop)
    assert said["data"] == {"staged": 0}
    assert said["text"] == f"Fetched 0 new shop rows. Refund 81 of order 71 was not read. {SAID_ON_A_RETRY[kind]}"
    assert "refund 81 of order 71, which is still unread" in listed(shop)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    run(shop)
    assert live.asked == ["orders", 81, "orders", 81, "orders"]


@pytest.mark.parametrize("kind", ["sign-in", "forbidden"])
def test_after_a_refused_sign_in_on_a_retry_the_next_read_of_orders_refuses(shop, live, monkeypatch, kind):  # noqa: F811
    answer, code = WHOLE_SHOP[kind]
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(3):
        run(shop)
    live.wrong = answer
    assert SAID_ON_A_RETRY[kind] in run(shop)["text"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    refused = act(shop, "fetch_shop_orders")
    assert (refused["kind"], refused["code"]) == ("refusal", code), refused
    assert live.asked[3:] == [81, "orders"]


def refused_daily_retry(shop, live, monkeypatch):
    """The daily run lists refund 81, cannot read it, and a week later is refused for that one refund."""
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    tick(shop, monkeypatch, 15)
    tick(shop, monkeypatch, 16)
    live.refunds[81] = DOWN
    for day in range(17, 24):
        tick(shop, monkeypatch, day)
    assert live.asked == ["orders", 81] + ["orders"] * 6 + [81]


def test_the_daily_run_keeps_the_date_of_a_refused_retry(shop, live, monkeypatch):  # noqa: F811
    refused_daily_retry(shop, live, monkeypatch)
    for day in range(24, 27):
        tick(shop, monkeypatch, day)
    assert live.asked[9:] == ["orders", "orders", 81]


def test_an_asked_fetch_reads_orders_after_a_refused_daily_retry(shop, live, monkeypatch):  # noqa: F811
    refused_daily_retry(shop, live, monkeypatch)
    run(shop)
    assert live.asked[9:] == ["orders"]


def test_a_shop_that_is_down_still_refuses_after_a_refused_retry(shop, live, monkeypatch):  # noqa: F811
    refused_daily_retry(shop, live, monkeypatch)
    live.wrong = DOWN
    refused = act(shop, "fetch_shop_orders")
    assert (refused["kind"], refused["code"]) == ("refusal", "outside_unavailable"), refused
    assert live.asked[9:] == ["orders"]


def test_a_refused_retry_leaves_the_next_retry_to_another_refund(shop, live, monkeypatch):  # noqa: F811
    live.pages = [[order(71, 81, 82)]]
    live.refunds = dict.fromkeys((81, 82), (200, b"not json"))
    for day in (15, 16, 17):
        tick(shop, monkeypatch, day)
    live.refunds[81] = DOWN
    for day in range(18, 27):
        tick(shop, monkeypatch, day)
    assert live.asked[3:] == ["orders"] * 5 + [81] + ["orders"] * 2 + [82]


def test_the_owner_closes_a_listed_refund_that_was_never_tried(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)]]
    live.refunds[81] = DOWN
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    run(shop)
    assert act(shop, "fetch_shop_orders")["code"] == "outside_unavailable"
    assert "If the shop does not answer for refund 81, record it by hand and close it" in due(shop)["summary"]
    before = counts(shop)
    card = act(shop, "close_shop_row", kind="refund", shop_id="81")
    assert card["kind"] == "card", card
    assert "not read from the shop" in str(card["rows"])
    approve(shop, card)
    assert refund_rows(shop) == [("81", "closed", None)]
    assert due(shop)["count"] == 0 and counts(shop) == before
    run(shop)
    assert live.asked == ["orders", "orders", 81, "orders"]


@pytest.mark.parametrize("tries", [1, 2], ids=["not-tried", "unread"])
def test_closing_the_refund_first_changes_what_the_held_order_says(shop, live, tries):  # noqa: F811
    live.pages = [[order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    for _ in range(tries):
        run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    assert "close refund 81 by its number" in by_id(shop)["71"]["message"]
    approve(shop, act(shop, "close_shop_row", kind="refund", shop_id="81"))
    assert by_id(shop)["71"]["message"] == (
        "Refund 81 of this order was closed by hand before it was read, so the order is not posted. Record this "
        "order by hand and close this row.")


def test_the_daily_line_ends_well_on_the_page(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(71, 81)]]
    live.refunds[81] = (200, b"not json")
    run(shop)
    approve(shop, act(shop, "post_shop_orders"))
    run(shop)
    assert due_work.page_line(due_work.collect(shop)).endswith(" 1 shop refund waits to be read today.")
    run(shop)  # refund 81 is set aside
    line = due_work.page_line(due_work.collect(shop))
    assert line.endswith("close it with close_shop_row, kind refund. 1 shop refund waits to be read today."), line
