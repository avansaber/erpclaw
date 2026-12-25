"""A tax name that fits more than one tax asks "Which one, or both?" and offers "all of them"."""
from __future__ import annotations

import pytest

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_tax import compute


def _approve(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (contract, out.status, out.text)


def _compute(engine, taxes):
    with engine.connect() as conn:
        return compute.compute_fn(company_ctx(conn), compute.ComputeIn.model_validate({
            "document": "invoice", "date": "2026-06-01",
            "lines": [{"line": 1, "net": "100.00", "quantity": "1", "taxes": taxes}]}))


def test_two_taxes_that_fit_ask_which_one_or_both(engine):
    _approve(engine, "add_tax_rate", name="Ohio State Sales Tax", kind="sale", rate="5.75")
    _approve(engine, "add_tax_rate", name="Ohio County Sales Tax", kind="sale", rate="1.25")
    with pytest.raises(Refusal) as hit:
        _compute(engine, ["sales tax"])
    assert hit.value.code == "tax_ambiguous"
    assert hit.value.message == ("More than one tax matches 'sales tax': Ohio County Sales Tax, "
                                 "Ohio State Sales Tax. Which one, or both?")
    assert hit.value.data["choices"] == [{"label": "Ohio County Sales Tax", "ref": "Ohio County Sales Tax"},
                                 {"label": "Ohio State Sales Tax", "ref": "Ohio State Sales Tax"},
                                 {"label": "all of them"}]


def test_three_taxes_that_fit_ask_which_one_or_all_of_them(engine):
    _approve(engine, "add_tax_rate", name="Ohio State Sales Tax", kind="sale", rate="5.75")
    _approve(engine, "add_tax_rate", name="Ohio County Sales Tax", kind="sale", rate="1.25")
    _approve(engine, "add_tax_rate", name="Ohio Transit Sales Tax", kind="sale", rate="0.50")
    with pytest.raises(Refusal) as hit:
        _compute(engine, ["sales tax"])
    assert hit.value.message == ("More than one tax matches 'sales tax': Ohio County Sales Tax, "
                                 "Ohio State Sales Tax, Ohio Transit Sales Tax. Which one, or all of them?")
    assert hit.value.data["choices"][-1] == {"label": "all of them"}
    assert len(hit.value.data["choices"]) == 4
