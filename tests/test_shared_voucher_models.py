"""The `voucher_numbers` service models, held once in core.

Every app's `voucher_numbers` service answers the same shape; the five models core holds have the same names,
fields and defaults as each app's own copy, so an app moves onto them with no change to its answer.
"""
from __future__ import annotations

import importlib

import pytest

from erpclaw_core import voucher_numbers as shared

MODELS = ("VoucherPair", "VoucherNumbersIn", "VoucherNumber", "VoucherPosting", "VoucherNumbersOut")
APPS = ("erpclaw_expenses", "erpclaw_journal", "erpclaw_payments", "erpclaw_purchases", "erpclaw_sales",
        "erpclaw_stock", "erpclaw_tax", "erpclaw_transactions", "erpclaw_transfer")


def _shape(model) -> list[tuple[str, str, bool, object]]:
    """Each field's name, type text, whether it is required and its default (or default factory's value)."""
    out = []
    for name, info in model.model_fields.items():
        default = info.default_factory() if info.default_factory is not None else info.default
        out.append((name, str(info.annotation), info.is_required(), repr(default)))
    return out


def _model_name(annotation_text: str) -> str:
    """A type text with each model reached through a module path cut to its class name."""
    for name in MODELS:
        annotation_text = annotation_text.replace(f"{name}'", name)
    return "".join(part.rsplit(".", 1)[-1] if "." in part else part
                   for part in annotation_text.replace("[", " [ ").replace("]", " ] ").replace(",", " , ")
                   .replace("|", " | ").split())


@pytest.mark.parametrize("app", APPS)
def test_the_shared_models_match_every_app_copy(app):
    """Test 12: each shared model has the app copy's field names, types, required marks and defaults; an
    input with pairs and a number, and an output with numbers and a posting, come back as they went in."""
    local = importlib.import_module(f"{app}.numbers")
    for name in MODELS:
        ours, theirs = getattr(shared, name), getattr(local, name)
        assert [field for field, *_ in _shape(ours)] == [field for field, *_ in _shape(theirs)], (app, name)
        assert [(f, _model_name(t), r, d) for f, t, r, d in _shape(ours)] == \
               [(f, _model_name(t), r, d) for f, t, r, d in _shape(theirs)], (app, name)

    asked = {"pairs": [{"voucher_type": "journal", "voucher_id": "j-1"},
                       {"voucher_type": "sales_invoice", "voucher_id": "s-1"}], "number": "JE-2026-00001"}
    assert shared.VoucherNumbersIn.model_validate(asked).model_dump() == asked
    assert local.VoucherNumbersIn.model_validate(asked).model_dump() == asked
    assert shared.VoucherNumbersIn().model_dump() == {"pairs": [], "number": None}
    answer = {"numbers": [{"voucher_type": "journal", "voucher_id": "j-1", "number": "JE-2026-00001"}],
              "posting": {"voucher_type": "journal", "voucher_id": "j-1"}}
    assert shared.VoucherNumbersOut.model_validate(answer).model_dump() == answer
    assert shared.VoucherNumbersOut.model_validate(answer).model_dump() == \
        local.VoucherNumbersOut.model_validate(answer).model_dump()
    assert shared.VoucherNumbersOut().model_dump() == {"numbers": [], "posting": None}
