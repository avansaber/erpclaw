"""The supplier credit tool as the declarations place it: in the purchases area, after the bill tools, needing the
reverse right, with its amount for approval, and its posting protected with its own words. Everything is read from
the loaded declarations, not from a written list of tools."""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_purchases import credits

NAME = credits.NAME


def _manifest():
    load_plugins()
    return REGISTRY.plugins[REGISTRY.contract_plugin[NAME]].manifest


def test_the_tool_sits_in_the_purchases_area_after_the_bill_tools():
    manifest = _manifest()
    place = manifest.tool_areas[NAME]
    assert place.area == "purchases"
    assert areas.area_of(NAME) == "purchases"
    (row,) = [row for row in areas.AREAS if row[0] == place.area]
    assert NAME in row[2]
    own = [tool for tool in row[2] if tool in manifest.tool_areas and tool != NAME]
    assert own and all(manifest.tool_areas[tool].place < place.place for tool in own)
    assert all(row[2].index(tool) < row[2].index(NAME) for tool in own)


def test_the_right_the_amount_and_the_posting_type():
    manifest = _manifest()
    assert manifest.rights[NAME] == "reverse"
    assert NAME in manifest.approval_amounts
    posting = manifest.posting_types[credits.VOUCHER]
    assert (posting.moves, posting.label, posting.undo, posting.undo_action) == (
        "protected", "a supplier credit", "record a new bill for the amount", None)
    contract = REGISTRY.contracts[NAME]
    assert contract.effect == "write" and contract.moves_money
    assert contract.amounts == ("total", "applied", "outstanding")
    assert "PCN" in manifest.series and credits.VOUCHER in manifest.voucher_types
