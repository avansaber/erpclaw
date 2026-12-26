"""The till action says that a gift voucher is not a discount, and what to do instead."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins

SENTENCE = "A gift voucher is not a discount"


def test_the_sale_action_and_its_discount_fields_say_a_voucher_is_not_a_discount():
    load_plugins()
    contract = REGISTRY.contracts["record_counter_sale"]
    assert SENTENCE in contract.description
    assert "ask how the sale is paid" in contract.description
    properties = contract.tool_schema()["function"]["parameters"]["properties"]
    for field in ("discount_percent", "discount_amount"):
        assert SENTENCE in properties[field]["description"]
