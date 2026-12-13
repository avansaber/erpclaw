"""A money scenario for spreading freight over a goods receipt."""
from erpclaw_core.common import company_ctx


def _run(engine, name: str, args: dict):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[name], args)
    assert card.status == "card", (name, card.status, card.text)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", (name, out.status, out.text)
    return out


def _stocked(engine):
    from decimal import Decimal

    from erpclaw_core import masters
    from erpclaw_stock import service as stock

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        item = masters.create_item(ctx, "Widget", Decimal("12.00"), "each")
        stock.make_stock_item(ctx, item, "fifo", None)
        masters.create_party(ctx, "supplier", "Elm Bearing Foundry")


def add_landed_cost(request, engine):
    _stocked(engine)
    _run(engine, "add_account", {"name": "Freight In", "parent": "6000", "number": "6010"})
    made = _run(engine, "record_goods_received", {
        "supplier": "Elm Bearing Foundry",
        "lines": [{"item": "Widget", "quantity": "10", "rate": "12.00"}],
        "settlement": "still_owed", "warehouse": "Main Warehouse"})
    receipt = made.data["number"]
    bill = _run(engine, "record_bill", {
        "supplier": "Elm Bearing Foundry", "lines": [{"account": "6010", "amount": "60.00"}]})
    number = bill.data["number"]
    return ({"receipts": [receipt], "charge": "60.00", "bill": number},
            f"Spread 60.00 of freight over {receipt}.")


def reverse_landed_cost(request, engine):
    args, _ = add_landed_cost(request, engine)
    landed = _run(engine, "add_landed_cost", args)
    number = landed.data["number"]
    return {"landed_cost": number}, f"Reverse the landed cost {number}."


MONEY_SCENARIOS = {"add_landed_cost": add_landed_cost, "reverse_landed_cost": reverse_landed_cost}
