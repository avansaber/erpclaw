"""The cancel contract and its declarations, as the sales manifest carries them.

The contract names its amount and writes the money table; the manifest places the tool, names its approval
amount and gives it the reverse right, so an approver needs that right. The card states the order total as the
approval amount, and its read set binds the order.
"""
from __future__ import annotations

from erpclaw_core import principals as pr
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_sales import order_cancel as oc

from cancel_books import CANCEL, books, cancel_card, ctx_of, take_order  # noqa: F401


def test_contract_shape():
    contract = oc.CANCEL_SALES_ORDER
    assert (contract.name, contract.plugin, contract.effect) == (CANCEL, "sales", "write")
    assert contract.input_model is oc.CancelSalesOrder
    assert contract.amounts == ("total",)
    assert contract.moves_money is False
    assert oc.CONTRACTS == [contract]


def test_the_manifest_carries_the_declarations():
    load_plugins()
    assert REGISTRY.contract_plugin[CANCEL] == "sales"
    assert REGISTRY.contracts[CANCEL] is oc.CANCEL_SALES_ORDER
    manifest = REGISTRY.plugins["sales"].manifest
    assert manifest.contracts[CANCEL] == "write"
    assert manifest.tool_areas[CANCEL] == ToolPlace(area="quotes_orders", place=120)
    assert CANCEL in manifest.approval_amounts
    assert manifest.rights[CANCEL] == "reverse"


def test_an_approver_needs_the_reverse_right():
    assert pr.rights_to_approve(CANCEL) == ("approve", "post", "reverse")


def test_the_card_states_the_order_total_as_its_approval_amount(books, monkeypatch):
    eng, owner, company = books
    take_order(eng, owner, monkeypatch, "Hooli", "Copper Wire", "3", "2026-11-25")
    card = cancel_card(eng, company, "SO-2026-00001")
    assert card.status == "card", card
    assert card.card["needs"] == {"amount": "84.00"}


def test_the_read_set_binds_the_order(books, monkeypatch):
    eng, owner, company = books
    take_order(eng, owner, monkeypatch, "Acme Corporation", "Motor Housing Unit", "1", "2026-11-25")
    with eng.connect() as conn:
        rows = oc.read_set_cancel_order(ctx_of(conn, company), oc.CancelSalesOrder(order="SO-2026-00001"))
    assert [kind for kind, _key in rows] == ["company", "party", "sales_order"], rows
