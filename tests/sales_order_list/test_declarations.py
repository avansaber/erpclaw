"""The module's declarations: the tool's area and place, the due-work kind with no batch, and the contract's
amount names. Each fact is read from the declarations, never from a literal list."""
from __future__ import annotations

from erpclaw_sales.order_list import BACK_ORDERED_LINES, CONTRACTS, DECLARES, LIST_CONTRACT, SERVICES


def test_tool_area_from_the_declarations():
    (contract,) = [c for c in CONTRACTS if c.name == "list_sales_orders"]
    assert contract is LIST_CONTRACT
    place = DECLARES["tool_areas"][contract.name]
    assert (place.area, place.place) == ("quotes_orders", 100)
    assert contract.effect == "read"
    assert contract.run is not None


def test_contract_amount_names():
    assert LIST_CONTRACT.amounts == ("total", "ordered", "delivered", "invoiced", "due")


def test_due_work_kind_has_no_batch():
    (kind,) = [k for k in DECLARES["due_work"] if k.service == BACK_ORDERED_LINES.name]
    assert kind.batches == []
    assert BACK_ORDERED_LINES in SERVICES
    assert BACK_ORDERED_LINES.effect == "read"


def test_input_defaults():
    fields = LIST_CONTRACT.input_model.model_fields
    assert fields["status"].default == "open"
    assert fields["back_ordered"].default is False
    assert fields["customer"].default is None
