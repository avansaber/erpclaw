"""The list of shop rows is a short one."""
from tests.shop_link.scenarios import fetch
from tests.shop_link.test_shop_orders import plain_order, rows, shop, shop_off_in_demo_books  # noqa: F401


def test_the_list_shows_the_latest_fifty_rows(shop, tmp_path):
    older = plain_order(101) | {"date_created_gmt": "2026-11-14T11:59:00"}
    assert fetch(shop, tmp_path, [older, *(plain_order(number) for number in range(102, 152))])["staged"] == 51
    assert sorted(row["shop_id"] for row in rows(shop)) == [str(number) for number in range(102, 152)]
