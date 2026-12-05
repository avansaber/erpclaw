"""Scenarios for the match tolerances and the bill cover of the purchases plugin: setting the
tolerances writes the company row and posts nothing; covering a posted service bill attaches its lines
to the service order and posts nothing."""
SUPPLIER = "Harbor Power Supply"


def _run(engine, name: str, args: dict):
    """One approved card through the real path; the tests fail otherwise."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def set_match_tolerances(request, engine):
    return ({"quantity_percent": "50"},
            "Allow bills up to 50 percent above the order quantity.")


def cover_bill_with_order(request, engine):
    _run(engine, "add_supplier", {"name": SUPPLIER})
    _run(engine, "add_item", {"name": "Freight Forwarding", "price": "28.00", "unit": "each",
                             "kind": "service"})
    made = _run(engine, "create_purchase_order",
                {"supplier": SUPPLIER, "delivery_date": "2026-11-20",
                 "lines": [{"item": "Freight Forwarding", "quantity": "10", "rate": "28.00",
                            "account": "Electricity"}]})
    billed = _run(engine, "record_bill",
                  {"supplier": SUPPLIER, "date": "2026-10-16",
                   "lines": [{"account": "Electricity", "amount": "280.00"}]})
    return ({"bill": billed.data["number"], "order": made.data["number"],
             "lines": [{"bill_line": 1, "item": "Freight Forwarding", "quantity": "10",
                        "rate": "28.00"}]},
            f"Attach {billed.data['number']} line 1 as 10 Freight Forwarding at 28.00 "
            f"to {made.data['number']}.")


NO_MONEY_SCENARIOS = {"set_match_tolerances": set_match_tolerances,
                      "cover_bill_with_order": cover_bill_with_order}

NO_MONEY_UPDATES = {
    "cover_bill_with_order": {"purchase_bill_line": ("order_line_id", "item_id", "quantity", "rate"),
                              "purchase_order": ("status",)},
}
