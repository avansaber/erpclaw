"""Two field descriptions of the sales plugin.

`record_payment.invoice` tells the model never to look up an invoice
number to fill it, and to set `oldest_first` when the owner said oldest
(Qwen 9B looked the number up itself instead). The invoice line's
`rate` shows a plain decimal example, because the old words ("at 120 each")
made the small model send words the door refuses. No decimal field's
description may show such an example again.
"""
from __future__ import annotations

import re
import typing
from decimal import Decimal

from pydantic import BaseModel

from erpclaw_core.plugins import REGISTRY, load_plugins

F9_INVOICE = ("Invoice number, only if the owner named one. Never look one up to fill this. When the "
              "owner said oldest, set oldest_first and leave this out.")
F12_RATE = ("Only when the owner said a price: that price for one of the line's unit, as decimal text, "
            "e.g. 120.00. Else leave it out; the item's own price is used.")


def _offered_parameters(action):
    """The JSON schema the model sees for one action: what `door.tools` serves."""
    load_plugins()
    return REGISTRY.contracts[action].tool_schema()["function"]["parameters"]


def test_record_payment_invoice_description_is_the_f9_text():
    schema = _offered_parameters("record_payment")
    assert schema["properties"]["invoice"]["description"] == F9_INVOICE


def test_create_invoice_line_rate_description_is_the_f12_text():
    schema = _offered_parameters("create_invoice")
    line = schema["properties"]["items"]["items"]["properties"]
    assert line["rate"]["description"] == F12_RATE


def _fields(node, path=""):
    """Every named field of an offered schema: (dotted path, name, node)."""
    if not isinstance(node, dict):
        return
    for name, sub in (node.get("properties") or {}).items():
        here = name if not path else path + "." + name
        yield here, name, sub
        yield from _fields(sub, here)
    items = node.get("items")
    if isinstance(items, dict):
        yield from _fields(items, path + "[]")
    for key in ("anyOf", "oneOf", "allOf"):
        for branch in node.get(key) or []:
            yield from _fields(branch, path)


def _annotation_has_decimal(annotation) -> bool:
    """Whether the door reads the field as an exact decimal (a Decimal
    anywhere in its annotation, however the offered schema renders it)."""
    if annotation is Decimal:
        return True
    return any(arg is Decimal or _annotation_has_decimal(arg)
               for arg in typing.get_args(annotation))


def _nested_models(annotation):
    """The input models nested in an annotation (a line of a list field)."""
    found = []
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        found.append(annotation)
    for arg in typing.get_args(annotation):
        found.extend(_nested_models(arg))
    return found


def _decimal_names(model, seen=None) -> set:
    """The field names the door reads as decimals, lines included."""
    seen = seen or set()
    if model in seen:
        return set()
    seen.add(model)
    names = set()
    for field_name, field in model.model_fields.items():
        if _annotation_has_decimal(field.annotation):
            names.add(field_name)
        for sub in _nested_models(field.annotation):
            names |= _decimal_names(sub, seen)
    return names


def test_no_decimal_field_description_holds_the_word_each():
    """Every offered schema: a decimal field's description never shows the
    word "each" (a non-decimal field such as `add_item.unit` may)."""
    load_plugins()
    offenders = []
    for name, contract in sorted(REGISTRY.contracts.items()):
        offered = contract.tool_schema()["function"]["parameters"]
        decimals = _decimal_names(contract.input_model)
        for path, field, node in _fields(offered, name):
            description = node.get("description") or ""
            if field in decimals and re.search(r"\beach\b", description, re.IGNORECASE):
                offenders.append(path)
    assert offenders == []
