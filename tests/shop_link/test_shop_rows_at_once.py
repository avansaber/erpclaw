"""A fetch and an approval that reach the same order at the same moment."""
import json

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_shop_link import tables as t

from tests.shop_link.scenarios import act
from tests.shop_link.test_shop_orders import by_id, shop, shop_off_in_demo_books  # noqa: F401
from tests.shop_link.test_shop_silent_failures import broken
from tests.shop_link.test_shop_unread_refunds import listed, live, order, run  # noqa: F401
from tests.test_approvals_concurrency import a_session_waits, hold, no_deadlock  # noqa: F401
from tests.test_approvals_concurrency import run as in_thread

pytestmark = pytest.mark.postgres_only(reason="needs row locks and two connections")


def kept(engine, shop_id):
    with engine.connect() as conn:
        return json.loads(conn.scalar(select(t.order.c.details).where(t.order.c.shop_id == shop_id)))


@pytest.mark.parametrize("card, fields, state", [
    ("post_shop_orders", {}, "posted"),
    ("close_shop_row", {"kind": "order", "shop_id": "72"}, "closed"),
], ids=["post", "close"])
def test_an_order_posted_or_closed_while_it_is_set_aside_stays_so(shop, live, hold, card, fields,  # noqa: F811
                                                                  state):
    live.pages = [[order(72)], [broken(72)]]
    run(shop)
    shown = act(shop, card, **fields)
    assert shown["kind"] == "card", shown
    person = door.person(shop)
    held, box = hold(), {}
    approving = in_thread(lambda: door.approve(shop, shown["card_id"], shown["digest"], person), box, "approve")
    assert held.locked.wait(30)
    fetching = in_thread(lambda: act(shop, "fetch_shop_orders"), box, "fetch")
    assert a_session_waits(shop)  # the fetch waits for the row that the approval holds
    held.go.set()
    approving.join(30), fetching.join(30)
    no_deadlock(*box.values())
    assert (box["approve"]["kind"], box["fetch"]["kind"]) == ("posted", "read"), box
    row = by_id(shop)["72"]
    assert (row["state"], row["reason"], row["message"], row["shop_total"]) == (state, None, None, "20.52"), row
    # A posted order keeps that its last change was not read. A closed one is not asked for again.
    assert kept(shop, "72").get("unread") == ("unreadable" if state == "posted" else None)
    assert ("which is still unread" in listed(shop)) == (state == "posted")


def test_the_fetch_locks_order_rows_in_the_order_of_an_approval(shop, live):  # noqa: F811
    """An approval locks its order rows by id. A fetch that takes them in the order of its page can hold the second
    one while it waits for the first."""
    live.pages = [[order(71), order(72)]]
    run(shop)
    with shop.connect() as conn:
        first, second = conn.execute(select(t.order.c.id, t.order.c.shop_id).order_by(t.order.c.id)).all()
    live.pages = [[order(int(row.shop_id)) | {"total": "99.00"} for row in (second, first)]]
    box = {}
    with shop.connect() as other:
        other.execute(select(t.order.c.id).where(t.order.c.id == first.id).with_for_update()).all()
        fetching = in_thread(lambda: act(shop, "fetch_shop_orders"), box, "fetch")
        assert a_session_waits(shop)
        other.execute(select(t.order.c.id).where(t.order.c.id == second.id).with_for_update()).all()
        other.commit()
    fetching.join(30)
    no_deadlock(*box.values())
    assert box["fetch"]["kind"] == "read", box
    assert {row["shop_total"] for row in by_id(shop).values()} == {"99.00"}
