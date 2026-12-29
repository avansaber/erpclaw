"""The words of the `unit` field and of the count on each sale tool that takes a unit, as the model sees them: the unit
is never required, a call with no unit stores the same input as before, and no tool text says "convert"."""
from __future__ import annotations

import json

import pytest

from erpclaw_core.plugins import REGISTRY, load_plugins

UNIT = ("The unit that the quantity and the price are in, as the owner said it, e.g. case. Leave it out only when "
        "the owner named no unit.")
UNIT_COUNT = ("The unit that the quantity is in, as the owner said it, e.g. case. Leave it out only when the owner "
              "named no unit.")
UNIT_PRICE = ("The unit that the rate is for, as the owner said it, e.g. case. Leave it out only when the owner named "
              "no unit.")
QUANTITY = "How many, exactly as the owner said, in the unit of the line."
QUANTITY_BACK = "How many come back, exactly as the owner said, in the unit of the line."
RATE = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, e.g. 120.00. Else "
        "leave it out; the item's own price is used.")
RATE_ORDER = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, e.g. 120.00. "
              "Else leave it out; the customer's price list or the item's own price is used.")
RATE_SCHEDULE = ("The price the owner said for one of the line's unit, in the schedule currency. Leave out when the "
                 "owner named no price: the engine fills in the list price.")

LINE = {"item": "Plum Jam", "quantity": "2"}

# each tool: its unit words, its quantity words, its rate words (None: no rate on the line), a call with no unit, and
# the input that call stored before the unit came
TOOLS = {
    "create_invoice": (UNIT, QUANTITY, RATE, {"customer": "Birch Cafe", "items": [LINE]},
                       {"customer": "Birch Cafe", "items": [{"item": "Plum Jam", "quantity": "2", "rate": None,
                                                             "warehouse": None, "dimensions": None}],
                        "order": None, "discount_percent": None, "discount_amount": None, "submit": True,
                        "email": False, "no_tax": False, "currency": None, "rate": None, "date": None,
                        "due_date": None}),
    "create_sales_order": (UNIT, QUANTITY, RATE_ORDER, {"customer": "Birch Cafe", "items": [LINE]},
                           {"customer": "Birch Cafe", "items": [{"item": "Plum Jam", "quantity": "2"}],
                            "delivery_date": None, "discount_percent": None, "discount_amount": None}),
    "change_sales_order": (UNIT_COUNT, QUANTITY, None, {"order": "SO-0001", "items": [LINE]},
                           {"order": "SO-0001", "items": [{"item": "Plum Jam", "quantity": "2"}],
                            "delivery_date": None, "discount_percent": None, "discount_amount": None,
                            "clear_discount": False}),
    "create_credit_note": (UNIT_COUNT, QUANTITY_BACK, None, {"invoice": "INV-0001", "items": [LINE]},
                           {"invoice": "INV-0001", "items": [{"item": "Plum Jam", "quantity": "2", "line": None}],
                            "everything": False, "date": None}),
    "deliver_order": (UNIT_COUNT, QUANTITY, None, {"order": "SO-0001", "items": [LINE]},
                      {"order": "SO-0001", "pick": None, "items": [{"item": "Plum Jam", "quantity": "2",
                                                                     "warehouse": None}], "date": None}),
    "record_sales_return": (UNIT_COUNT, QUANTITY_BACK, None, {"delivery": "DN-0001", "items": [LINE]},
                            {"delivery": "DN-0001", "items": [{"item": "Plum Jam", "quantity": "2"}],
                             "everything": False, "date": None}),
    "create_recurring_invoice": (UNIT, QUANTITY, RATE_SCHEDULE,
                                 {"customer": "Birch Cafe", "unit": "month", "items": [LINE]},
                                 {"customer": "Birch Cafe", "items": [{"item": "Plum Jam", "quantity": "2",
                                                                       "rate": None, "taxes": None}],
                                  "from_invoice": None, "currency": None, "discount_percent": None,
                                  "discount_amount": None, "unit": "month", "interval": 1, "start_date": None,
                                  "end_date": None, "max_count": None, "month_end": False, "submit": True,
                                  "email": False, "attach_files": False}),
    "change_recurring_invoice": (UNIT, QUANTITY, RATE_SCHEDULE, {"recurring": "RI-0001", "items": [LINE]},
                                 {"recurring": "RI-0001", "items": [{"item": "Plum Jam", "quantity": "2",
                                                                     "rate": None, "taxes": None}],
                                  "discount_percent": None, "discount_amount": None, "no_discount": False,
                                  "end_date": None, "max_count": None, "clear_end": False, "submit": None,
                                  "email": None, "attach_files": None}),
}


def _contract(action):
    load_plugins()
    return REGISTRY.contracts[action]


@pytest.mark.parametrize("action", sorted(TOOLS))
def test_each_sale_tool_offers_the_unit_of_a_line_with_its_words(action):
    unit, quantity, rate, call, stored = TOOLS[action]
    schema = _contract(action).tool_schema()["function"]
    line = schema["parameters"]["properties"]["items"]["items"]
    assert line["properties"]["unit"]["description"] == unit
    assert "unit" not in line.get("required", [])
    assert line["properties"]["quantity"]["description"] == quantity
    if rate is None:
        assert "rate" not in line["properties"]
    else:
        assert line["properties"]["rate"]["description"] == rate
    assert "convert" not in json.dumps(schema).lower()
    # a call with no unit stores what it stored before; a call with one keeps the unit for the recheck
    model = _contract(action).input_model
    assert model.model_validate(call).model_dump(mode="json") == stored
    said = {**call, "items": [{**LINE, "unit": "case"}]}
    assert model.model_validate(said).model_dump(mode="json")["items"][0]["unit"] == "case"


def test_set_item_price_offers_the_unit_of_its_rate_with_its_words():
    schema = _contract("set_item_price").tool_schema()["function"]
    fields = schema["parameters"]["properties"]
    assert fields["unit"]["description"] == UNIT_PRICE
    assert "unit" not in schema["parameters"].get("required", [])
    assert fields["rate"]["description"] == "The rate as exact decimal text, e.g. 25.00."
    assert "convert" not in json.dumps(schema).lower()
    model = _contract("set_item_price").input_model
    call = {"price_list": "Trade", "item": "Plum Jam", "rate": "3.00"}
    assert model.model_validate(call).model_dump(mode="json") == call
    assert model.model_validate({**call, "unit": "case"}).model_dump(mode="json")["unit"] == "case"
