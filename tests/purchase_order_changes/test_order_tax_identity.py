"""An order line's tax stays the tax it was: a rename keeps it, and no other tax ever stands in for it.

The demo books with five purchase taxes. Every write goes through the card path: propose, then approve.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.plugins import REGISTRY

from test_change_keeps_tax import (DESK, HOUR, VISIT, Company, _as_made_before, _billed, _line, company,
                                   day)  # noqa: F401 (the fixtures)

FILLED = "lines.0.taxes"


def _filled(card) -> dict[str, str]:
    return {p["field"]: p["value"] for p in card.card.get("filled_in", [])}


def _taxes_shown(card) -> list[str]:
    return [value for label, value in card.card["lines"] if label == "Tax"]


def _warnings(card) -> list[str]:
    return card.card.get("warnings", [])


def _posted_bills(company) -> int:
    with company.engine.connect() as conn:
        return len(conn.execute(select(m.posting.c.id).where(m.posting.c.voucher_type == "supplier_bill")).all())


def _taxed_order(company) -> str:
    return company.order(_line(HOUR, "2", "50.00", "VAT10"))


def test_a_renamed_tax_stays_on_the_order_and_its_bill(company):
    number = _taxed_order(company)
    company.play("change_tax_rate", tax="VAT10", name="Input VAT 10")

    company.change(number, lines=[{"line": 1, "quantity": "3"}])
    assert company.figures(number) == ("150.00", "15.00", "165.00")

    total, card = company.bill(_billed(HOUR, "3", number))
    assert total == "165.00"
    assert _filled(card)[FILLED] == "Input VAT 10"
    assert _taxes_shown(card) == ["Input VAT 10 on 150.00 = 15.00"]


@pytest.mark.parametrize("kept, other, rate", [("VAT10", "VAT12", "12"), ("GST5", "GST7", "7"),
                                               ("VAT", "VAT Reduced", "5")])
def test_a_switched_off_tax_is_never_replaced_by_one_with_a_near_name(company, kept, other, rate):
    if kept != "VAT10":
        company.play("add_tax_rate", name=kept, kind="purchase", rate="5" if kept == "GST5" else "10")
    company.play("add_tax_rate", name=other, kind="purchase", rate=rate)
    number = company.order(_line(HOUR, "2", "50.00", kept))
    before = company.figures(number)
    company.play("change_tax_rate", tax=kept, active=False)

    changed = company.refusal("change_purchase_order", order=number, lines=[{"line": 1, "quantity": "3"}])
    billed = company.refusal("record_bill", supplier="Copperline Metals", lines=[_billed(HOUR, "2", number)])

    said = (f"{number} line 1 has the tax {kept}, which is switched off or not valid on 15 Nov 2026. "
            "Name the taxes for that line, or [] for none.")
    assert (changed.message, billed.message) == (said, said)
    assert billed.data["field"] == "lines.0.taxes"
    assert company.figures(number) == before

    company.change(number, lines=[{"line": 1, "quantity": "3", "taxes": []}])
    assert company.figures(number) == ("150.00", "0.00", "150.00")


def test_a_new_tax_with_the_old_name_does_not_take_over(company):
    number = _taxed_order(company)
    company.play("change_tax_rate", tax="VAT10", name="Old VAT")
    company.play("change_account", account="Tax payable — VAT10", name="Tax payable — Old VAT")
    company.play("add_tax_rate", name="VAT10", kind="purchase", rate="20")

    company.change(number, lines=[{"line": 1, "quantity": "3"}])
    assert company.figures(number) == ("150.00", "15.00", "165.00")

    total, card = company.bill(_billed(HOUR, "3", number))
    assert total == "165.00"
    assert _filled(card)[FILLED] == "Old VAT"


def test_a_bill_with_a_tax_from_the_order_asks_within_the_posting_limit(company):
    number = _taxed_order(company)
    company.play("set_policy_limit", amount="500.00")

    card = company.card("record_bill", supplier="Copperline Metals", lines=[_billed(HOUR, "2", number)])

    assert _filled(card)[FILLED] == "VAT10"
    assert _posted_bills(company) == 0
    company.approve(card)
    assert _posted_bills(company) == 1


def test_a_bill_whose_order_tax_cannot_be_found_warns_and_asks(company):
    number = _taxed_order(company)
    _as_made_before(company, number, forget_the_card=True)
    company.play("set_policy_limit", amount="500.00")

    total, card = company.bill(_billed(HOUR, "2", number))

    assert total == "100.00"
    assert _warnings(card) == [f"{number} has tax on it, but the books do not say which tax line 1 has, so no "
                               "tax is added. Name the taxes for this line, or [] for none."]


def test_a_tax_renamed_on_an_order_made_before_is_not_guessed(company):
    number = _taxed_order(company)
    _as_made_before(company, number)
    company.play("change_tax_rate", tax="VAT10", name="Input VAT 10")
    company.play("add_tax_rate", name="VAT12", kind="purchase", rate="10")

    total, card = company.bill(_billed(HOUR, "2", number))

    assert total == "100.00"
    assert "the books do not say which tax line 1 has" in _warnings(card)[0]


def test_a_fixed_tax_named_on_a_goods_line_counts_its_units(company):
    number = company.order(_line(VISIT, "4", "25.00"))

    total, card = company.bill(_billed(VISIT, "4", number, taxes=["LEVY2"]))

    assert total == "108.00"
    assert _taxes_shown(card) == ["LEVY2 on 100.00 = 8.00"]


def test_a_zero_percent_tax_stays_on_its_line(company):
    number = company.order(_line(DESK, "2", "10.00", "ZERO0"))
    company.play("change_tax_rate", tax="ZERO0", name="Exempt 0")

    rows = company.change(number, lines=[{"line": 1, "taxes": ["STATE5"]}])

    assert rows["Line 1 tax"] == ["Exempt 0 → STATE5"]
    assert company.figures(number) == ("20.00", "1.00", "21.00")
