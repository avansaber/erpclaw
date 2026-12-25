"""A credit note holds its own share of a sale also when the tax comes to 0.00.

Worked by hand: Copper Wire is 28.00 and Circuit Board is 45.00. Ten wires are 280.00, two boards 90.00, four
wires 112.00. A tax at 0% posts no line, but its sale is in the tax report, so a credit note must take it
out of the report again: the base of each tax is the sales less what was credited.
"""
from decimal import Decimal

from erpclaw_core import approvals
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_sales import stock_sales
from erpclaw_tax.report import owed_by_tax

TWENTY, ZERO = "Twenty", "Zero-rated"


def approve_write(engine, contract, **args):
    card = approvals.propose(engine, REGISTRY.contracts[contract], args)
    assert card.status == "card", card.text
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return card, out


def add_rates(engine):
    approve_write(engine, "add_tax_rate", name=TWENTY, kind="sale", rate="20")
    approve_write(engine, "add_tax_rate", name=ZERO, kind="sale", rate="0")


def invoice(engine, items):
    _, out = approve_write(engine, "create_invoice", customer="Hooli", items=items)
    return out.data["number"]


def credit(engine, number, **what):
    return approve_write(engine, "create_credit_note", invoice=number, **what)


def figures(engine):
    """Per tax name: (base, tax) of the report, all days."""
    with engine.connect() as conn:
        return {row.name: (row.base, row.collected) for row in owed_by_tax(company_ctx(conn))}


def card_lines(card):
    return [(label, value) for label, value in card.card["lines"]]


def test_a_mix_of_twenty_and_zero_goes_out_of_the_report_when_credited(engine):
    add_rates(engine)
    mix = invoice(engine, [{"item": "Copper Wire", "quantity": 10, "taxes": [TWENTY]},
                           {"item": "Circuit Board", "quantity": 2, "taxes": [ZERO]}])
    assert figures(engine)[ZERO] == (Decimal("90.00"), Decimal("0.00"))
    assert figures(engine)[TWENTY] == (Decimal("280.00"), Decimal("56.00"))
    card = approvals.propose(engine, REGISTRY.contracts["create_credit_note"], {"invoice": mix, "everything": True})
    lines = card_lines(card)
    assert ("Tax", f"{TWENTY} on 280.00 = 56.00") in lines
    assert ("Tax", f"{ZERO} on 90.00 = 0.00") in lines
    assert any(label == "Credit" and f"plus {ZERO} 0.00" in value for label, value in lines), lines
    approvals.approve(engine, card.approval_id, card.digest)
    assert figures(engine)[ZERO] == (Decimal("0.00"), Decimal("0.00"))
    assert figures(engine)[TWENTY] == (Decimal("0.00"), Decimal("0.00"))


def test_zero_only_invoice_goes_out_of_the_report_when_credited(engine):
    add_rates(engine)
    number = invoice(engine, [{"item": "Copper Wire", "quantity": 5, "taxes": [ZERO]}])
    assert figures(engine)[ZERO] == (Decimal("140.00"), Decimal("0.00"))
    card = approvals.propose(engine, REGISTRY.contracts["create_credit_note"], {"invoice": number, "everything": True})
    lines = card_lines(card)
    assert ("Tax", f"{ZERO} on 140.00 = 0.00") in lines
    assert ("Total credit", "140.00 USD") in lines
    assert not any(label == "Tax" and "No tax" in value for label, value in lines)
    approvals.approve(engine, card.approval_id, card.digest)
    assert figures(engine)[ZERO] == (Decimal("0.00"), Decimal("0.00"))


def test_part_undo_and_credit_again_at_zero(engine):
    add_rates(engine)
    number = invoice(engine, [{"item": "Copper Wire", "quantity": 4, "taxes": [ZERO]}])
    credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("84.00")
    _, second = credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("56.00")
    approve_write(engine, "reverse_credit_note", credit_note=second.data["number"])
    assert figures(engine)[ZERO][0] == Decimal("84.00")
    credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("56.00")
    credit(engine, number, everything=True)
    assert figures(engine)[ZERO] == (Decimal("0.00"), Decimal("0.00"))


def test_a_note_made_before_without_rows_is_not_taken_twice(engine, monkeypatch):
    add_rates(engine)
    number = invoice(engine, [{"item": "Copper Wire", "quantity": 4, "taxes": [ZERO]}])
    # a note made before notes stored their rows at 0.00: it holds none
    with monkeypatch.context() as old:
        old.setattr(stock_sales, "store_tax_lines", lambda *args, **kwargs: None, raising=False)
        credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("112.00")
    credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("84.00")
    credit(engine, number, everything=True)
    assert figures(engine)[ZERO][0] == Decimal("28.00")  # the old note's share stays in: old notes are left as they are


def test_undoing_a_note_made_before_and_crediting_again_reaches_zero(engine, monkeypatch):
    add_rates(engine)
    number = invoice(engine, [{"item": "Copper Wire", "quantity": 4, "taxes": [ZERO]}])
    with monkeypatch.context() as old:
        old.setattr(stock_sales, "store_tax_lines", lambda *args, **kwargs: None, raising=False)
        _, before = credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("84.00")
    approve_write(engine, "reverse_credit_note", credit_note=before.data["number"])
    assert figures(engine)[ZERO][0] == Decimal("84.00")  # one unit stands credited
    credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert figures(engine)[ZERO][0] == Decimal("56.00")
    credit(engine, number, everything=True)
    assert figures(engine)[ZERO] == (Decimal("0.00"), Decimal("0.00"))


def test_a_credit_at_zero_commits_while_the_tax_app_is_off(engine):
    add_rates(engine)
    number = invoice(engine, [{"item": "Copper Wire", "quantity": 4, "taxes": [ZERO]}])
    with engine.begin() as conn:
        disable_plugin(conn, "tax")
    _, out = credit(engine, number, items=[{"item": "Copper Wire", "quantity": 1}])
    assert out.data["number"]
