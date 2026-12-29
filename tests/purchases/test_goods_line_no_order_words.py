"""A goods line on no open order names the step to take: the delivery first, or the number of an open delivery."""
from __future__ import annotations

from erpclaw_core import door
from test_goods_bill_takeover import _books, _receive

SUPPLIER = "Larkfield Supplies Ltd"
LINE = {"item": "Reed Basket", "quantity": "2"}
HEAD = "Reed Basket is on no open order of Larkfield Supplies Ltd. If the goods were ordered, name the order."


def _refused(engine, owner) -> dict:
    out = door.act(engine, "record_bill", {"supplier": SUPPLIER, "lines": [LINE], "date": "2026-10-21"}, owner)
    assert out["kind"] == "refusal" and out["code"] == "goods_line_no_order", out
    return out


def test_with_no_delivery_the_refusal_says_to_record_the_delivery_first(engine):
    owner = door.person(engine)
    _books(engine, SUPPLIER, ["Reed Basket"])
    out = _refused(engine, owner)
    assert out["text"] == (f"{HEAD} If they came without an order, record the delivery first with "
                           "record_goods_received, then send goods_received with its number.")
    assert out["next_action"] == "record_goods_received"


def test_with_two_open_deliveries_the_refusal_names_their_numbers(engine):
    owner = door.person(engine)
    _books(engine, SUPPLIER, ["Reed Basket"])
    _, first = _receive(engine, owner, SUPPLIER, [{"item": "Reed Basket", "quantity": "4", "rate": "13.50"}],
                        "2026-10-12")
    _, second = _receive(engine, owner, SUPPLIER, [{"item": "Reed Basket", "quantity": "7", "rate": "13.50"}],
                         "2026-10-13")
    out = _refused(engine, owner)
    assert out["text"] == (f"{HEAD} If they came without an order, send goods_received with the number of the "
                           f"delivery: {first} or {second}.")
    assert out["next_action"] is None


def test_with_one_open_delivery_the_words_are_the_ones_that_name_it(engine):
    owner = door.person(engine)
    _books(engine, SUPPLIER, ["Reed Basket"])
    _, number = _receive(engine, owner, SUPPLIER, [{"item": "Reed Basket", "quantity": "9", "rate": "13.50"}],
                         "2026-10-12")
    out = _refused(engine, owner)
    assert out["text"] == (f"Reed Basket is on no open order of {SUPPLIER}. {number} brought goods, and 121.50 is "
                           f"still owed on it. Send goods_received {number}.")
