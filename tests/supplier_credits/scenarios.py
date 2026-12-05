"""Scenarios for the supplier credit of the purchases plugin: a credit on a covered order line posts the payable
debit against the line's expense account and lowers the bill's item."""

SUPPLIER = "Harbor Credit Supply"


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def record_supplier_credit(request, engine):
    _run(engine, "add_supplier", {"name": SUPPLIER})
    order = _run(engine, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": "Copper Wire", "quantity": "2", "rate": "28.00", "account": "Electricity"}]})
    bill = _run(engine, "record_bill", {
        "supplier": SUPPLIER, "lines": [{"item": "Copper Wire", "quantity": "2", "order": order.data["number"]}]})
    number = bill.data["number"]
    return ({"bill": number, "lines": [{"item": "Copper Wire", "quantity": "1"}], "reason": "one coil damaged"},
            f"{SUPPLIER} credited 1 Copper Wire on {number}, one coil damaged.")


MONEY_SCENARIOS = {"record_supplier_credit": record_supplier_credit}
