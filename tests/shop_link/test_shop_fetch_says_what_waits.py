"""A fetch says what it left: refunds that wait to be read, a full page of orders behind which more may wait, and
how many fetches are left today."""
from datetime import date, timedelta

from sqlalchemy import update

from erpclaw_shop_link.tables import fetch_day
from tests.shop_link.test_shop_orders import DAY, shop, shop_off_in_demo_books  # noqa: F401
from tests.shop_link.test_shop_unread_refunds import live, order, run  # noqa: F401


def test_a_fetch_names_the_refund_that_waits_and_the_fetches_left(shop, live):  # noqa: F811
    live.pages = [[order(71, 81)]]
    assert run(shop)["text"] == ("Fetched 1 new shop rows. 1 refund waits to be read. "
                                 "Fetch again to read; 3 fetches are left today.")


def test_a_full_page_says_that_more_orders_may_wait_and_never_how_many(shop, live):  # noqa: F811
    live.pages = [[order(number, *([81] if number == 100 else [])) for number in range(100, 200)]]
    text = run(shop)["text"]
    assert text == ("Fetched 100 new shop rows. 1 refund waits to be read, and more orders may wait. "
                    "Fetch again to read; 3 fetches are left today."), text


def test_a_fetch_with_nothing_waiting_says_no_more(shop, live):  # noqa: F811
    live.pages = [[order(71)]]
    assert run(shop)["text"] == "Fetched 1 new shop rows."


def test_the_last_fetch_of_the_day_names_the_time_of_the_next_one(shop, live):  # noqa: F811
    live.pages = [[order(71)], [order(72, 82)]]
    run(shop)
    with shop.begin() as conn:
        conn.execute(update(fetch_day).values(requests=3))
    text = run(shop)["text"]
    tomorrow = date.fromisoformat(DAY) + timedelta(days=1)
    assert text == ("Fetched 1 new shop rows. 1 refund waits to be read. "
                    f"The shop can be fetched again at 00:00 on {tomorrow}."), text
