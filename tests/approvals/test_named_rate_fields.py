"""Every write whose request can name an exchange rate is under the one rule for a named rate.

The test walks every write action of the loaded apps. A field of its request whose name holds "rate" is either
listed in `named_rate.FIELDS`, or below with the reason it is no exchange rate. A new write with a rate field and
no entry fails here, so it cannot forget the rule.
"""
from __future__ import annotations

from erpclaw_core import named_rate
from erpclaw_core.contracts import policy_class
from erpclaw_core.plugins import REGISTRY, load_plugins

NOT_AN_EXCHANGE_RATE = {
    ("add_tax_rate", "rate"): "a tax rate in percent",
    ("change_tax_rate", "rate"): "a tax rate in percent",
    ("set_item_price", "rate"): "an item's price",
    ("add_asset", "yearly_rate"): "a depreciation rate in percent",
    ("change_asset", "yearly_rate"): "a depreciation rate in percent",
    ("add_asset_category", "yearly_rate"): "a depreciation rate in percent",
    ("change_asset_category", "yearly_rate"): "a depreciation rate in percent",
    ("add_project", "bill_rate"): "a price for an hour",
    ("add_project", "cost_rate"): "a cost for an hour",
    ("change_project", "bill_rate"): "a price for an hour",
    ("change_project", "cost_rate"): "a cost for an hour",
    ("record_time", "bill_rate"): "a price for an hour",
    ("record_time", "cost_rate"): "a cost for an hour",
    ("add_work_center", "hour_rate"): "a cost for an hour",
    ("change_work_center", "hour_rate"): "a cost for an hour",
    # storing a rate is no entry at a rate: its card always asks (tested below)
    ("set_exchange_rate", "rate"): "the stored rate itself",
}


def _rate_fields() -> set[tuple[str, str]]:
    load_plugins()
    return {(name, field) for name, contract in REGISTRY.contracts.items() if contract.effect == "write"
            for field in contract.input_model.model_fields if "rate" in field}


def test_every_rate_field_of_a_write_is_under_the_rule_or_named_with_its_reason():
    found = _rate_fields()
    listed = set(named_rate.FIELDS.items())
    unknown = found - listed - set(NOT_AN_EXCHANGE_RATE)
    assert not unknown, f"a write takes a rate that is not under the named rate rule: {sorted(unknown)}"
    assert listed <= found, sorted(listed - found)
    assert set(NOT_AN_EXCHANGE_RATE) <= found, sorted(set(NOT_AN_EXCHANGE_RATE) - found)


def test_each_draft_submit_is_a_write_and_storing_a_rate_always_asks():
    load_plugins()
    for name in named_rate.DRAFT_SUBMITS:
        assert REGISTRY.contracts[name].effect == "write"
    assert policy_class(REGISTRY.contracts["set_exchange_rate"]) == "ask"


def test_each_app_notes_its_rates_under_the_keys_the_rule_reads():
    from erpclaw_currency import revaluation
    from erpclaw_purchases import bills
    from erpclaw_sales import service

    for module in (service, bills, revaluation):
        assert (module.NAMED_RATES, module.AT_STORED_RATES) == (named_rate.KEY, named_rate.STORED), module.__name__
