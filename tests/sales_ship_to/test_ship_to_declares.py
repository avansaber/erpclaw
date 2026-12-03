"""The action as the declarations carry it: its place, its contract, and its
field words and limits. Areas and tools are read from the declarations,
never kept as a literal list."""
from __future__ import annotations

from functools import partial

import pytest
from pydantic import ValidationError

from erpclaw_core import plugins
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.outcomes import committed_result

from erpclaw_sales.addresses import (BILLING_COLUMNS, commit_billing_address, preview_billing_address,
                                     read_set_billing_address)
from erpclaw_sales.ship_to import CONTRACTS, DECLARES, SHIP_TO_CONTRACT, SetShipToAddress


def _original(fn):
    """The contract callback as the module wired it, without the registry's wrapper."""
    return getattr(fn, "_approval_scope_original", fn)


def test_declared_place_between_billing_address_and_statement():
    assert DECLARES == {"tool_areas": {"set_ship_to_address": ToolPlace(area="customers_items", place=45)}}
    plugins.load_plugins()
    places = {tool: place for p in plugins.REGISTRY.plugins.values()
              for tool, place in p.manifest.tool_areas.items() if place.area == "customers_items"}
    assert places["set_ship_to_address"] == ToolPlace(area="customers_items", place=45)
    assert places["set_billing_address"].place < 45 < places["get_customer_statement"].place
    assert {"sales_order", "sales_delivery"} <= plugins.attachment_types()


def test_contract_moves_no_money_with_its_reason():
    assert CONTRACTS == [SHIP_TO_CONTRACT]
    assert (SHIP_TO_CONTRACT.name, SHIP_TO_CONTRACT.effect) == ("set_ship_to_address", "write")
    assert SHIP_TO_CONTRACT.moves_money is False
    assert SHIP_TO_CONTRACT.no_date_reason == {"en": "Setting a shipping address posts nothing."}
    assert SHIP_TO_CONTRACT.amounts == ()


def test_contract_reuses_the_billing_functions_with_the_shipping_kind():
    wired = {"preview": preview_billing_address, "commit": commit_billing_address,
             "read_set": read_set_billing_address}
    for name, billing_fn in wired.items():
        found = _original(getattr(SHIP_TO_CONTRACT, name))
        assert isinstance(found, partial), name
        assert found.func is billing_fn, name
        assert found.keywords == {"kind": "shipping"}, name


def test_replay_reads_the_committed_outcome_of_its_own_cards():
    found = _original(SHIP_TO_CONTRACT.find_by_operation_key)
    assert isinstance(found, partial)
    assert found.func is committed_result
    assert found.keywords == {"contract": SHIP_TO_CONTRACT.name}


def test_fields_name_shipping_with_the_billing_limits():
    fields = SetShipToAddress.model_fields
    assert fields["customer"].description == "Customer name exactly as the owner said it."
    assert tuple(name for name in fields if name != "customer") == BILLING_COLUMNS
    assert fields["address_line1"].description == "The first line of the shipping address."
    assert fields["address_line2"].description == "The second line of the shipping address."
    assert fields["city"].description == "The city of the shipping address."
    assert fields["postcode"].description == "The postcode of the shipping address."
    assert fields["country"].description == "The 2-letter country code of the shipping address, e.g. US."
    for name, limit in (("address_line1", 200), ("address_line2", 200), ("city", 100),
                        ("postcode", 20)):
        with pytest.raises(ValidationError):
            SetShipToAddress(customer="Hooli", **{name: "x" * (limit + 1)})
        SetShipToAddress(customer="Hooli", **{name: "x" * limit})

