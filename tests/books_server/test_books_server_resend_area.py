"""resend_message is placed in the invoices area, so no index line is called "core".

"core" would read like the always-loaded set (areas.CORE); resend_message
resends a document's email, so it belongs with the invoices tools.
"""
from __future__ import annotations

from erpclaw_books_server import areas
from erpclaw_core.door import NOT_OFFERED
from erpclaw_core.plugins import REGISTRY, load_plugins


def test_no_index_line_is_called_core():
    load_plugins()
    names = [name for name in REGISTRY.contracts if name not in NOT_OFFERED]
    grouped = areas.group(names)
    assert "core" not in grouped
    assert "core" not in areas.known_areas()
    lines = [areas.index_line(area, tools) for area, tools in grouped.items()]
    assert not [line for line in lines
                if line == "core" or line.startswith(("core (", "core:"))]


def test_resend_message_loads_with_invoices():
    load_plugins()
    assert areas.area_of("resend_message") == "invoices"
    invoices = [tools for key, _purpose, tools in areas.AREAS if key == "invoices"][0]
    assert "resend_message" in invoices
    # list_messages, then the four undo tools of the sales documents, in their tool places
    assert list(invoices[-5:]) == ["list_messages", "reverse_credit_note", "reverse_discount", "reverse_write_off",
                             "reverse_refund"]
    assert areas.group(["resend_message"]) == {"invoices": ["resend_message"]}
