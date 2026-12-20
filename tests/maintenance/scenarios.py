"""Approved maintenance writes on the demo books."""
from erpclaw_core import door


def ask(engine, action, **fields):
    return door.act(engine, action, fields, door.person(engine))


def propose(engine, action, **fields):
    card = ask(engine, action, **fields)
    assert card["kind"] == "card", card.get("text")
    return card


def approve(engine, card):
    return door.approve(engine, card["card_id"], card["digest"], door.person(engine))


def save(engine, action, *, replay=False, **fields):
    card = propose(engine, action, **fields)
    out = approve(engine, card)
    assert out["kind"] == "posted", out
    assert out["ledger"] == []
    if replay:
        again = approve(engine, card)
        assert again["kind"] == "posted", again
        assert (again["data"], again["text"]) == (out["data"], out["text"])
        assert again["ledger"] == []
    return out["data"]


def read(engine, action, **fields):
    out = ask(engine, action, **fields)
    assert out["kind"] == "read", out.get("text")
    return out["data"]


def refuse(engine, action, code, **fields):
    out = ask(engine, action, **fields)
    assert out["kind"] == "refusal" and out["code"] == code, out.get("text")
    return out["text"]


def equipment(engine, **fields):
    return save(engine, "add_equipment", **({"name": "Loading bay pump", "customer": "Hooli"} | fields))


def schedule(engine, number, **fields):
    return save(engine, "add_preventive_schedule", **(
        {"equipment": number, "title": "Inspect seals", "interval_days": 30, "next_due": "2026-11-01"} | fields))


def add_equipment(request, engine):
    return {"name": "Loading bay pump", "customer": "Hooli"}, "Save the loading bay pump for Hooli."


def change_equipment(request, engine):
    return {"equipment": equipment(engine)["number"], "active": False}, "Take the loading bay pump out of service."


def record_request(request, engine):
    return {"subject": "Pump leaks", "customer": "Hooli", "equipment": equipment(engine)["number"]}, (
        "Record that Hooli's pump leaks.")


def close_request(request, engine):
    fields, _ = record_request(request, engine)
    number = save(engine, "record_maintenance_request", **fields)["number"]
    return {"request": number, "status": "closed"}, "Close the request about the leaking pump."


def add_schedule(request, engine):
    return {"equipment": equipment(engine)["number"], "title": "Inspect seals",
            "interval_days": 30, "next_due": "2026-11-01"}, "Inspect the seals every 30 days, first due November 1."


def change_schedule(request, engine):
    number = schedule(engine, equipment(engine)["number"])["number"]
    return {"schedule": number, "interval_days": 60}, "Change the seal inspection to every 60 days."


PART = {"item": "Copper Wire", "quantity": "2", "warehouse": "Main Warehouse"}
LABOUR = {"account": "4200", "amount": "50.00"}


def visit_stock(engine, method="moving_average"):
    save(engine, "change_item", item="Copper Wire", name="Service Wire")
    save(engine, "add_item", name="Copper Wire", price="28.00", unit="each", kind="stock",
         valuation_method=method)
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    received = propose(engine, "record_goods_received", supplier="Elm Bearing Foundry",
                       warehouse="Main Warehouse", settlement="still_owed",
                       lines=[{"item": "Copper Wire", "quantity": "60", "rate": "18.00"}])
    posted = approve(engine, received)
    assert posted["kind"] == "posted", posted


def warranty_parts(engine):
    """Receive a part whose fractional issue rounds to zero in the ledger."""
    save(engine, "add_item", name="Seal cord", price="1.00", unit="foot", kind="stock",
         valuation_method="moving_average")
    save(engine, "add_supplier", name="Elm Bearing Foundry")
    post_visit(engine, "record_goods_received", supplier="Elm Bearing Foundry", warehouse="Main Warehouse",
               settlement="still_owed", lines=[{"item": "Seal cord", "quantity": "1", "rate": "0.01"}])
    return PART | {"item": "Seal cord", "quantity": "0.125"}


def visit_fields(number, **fields):
    return {"equipment": number, "date": "2026-10-26", "minutes": 90, "work_done": "Replaced the wiring"} | fields


def visit_card(engine, number, **fields):
    return propose(engine, "record_service_visit", **visit_fields(number, **fields))


def record_visit(engine, number, **fields):
    return save(engine, "record_service_visit", **visit_fields(number, **fields))["number"]


def post_visit(engine, action, *, replay=False, **fields):
    card = propose(engine, action, **fields)
    posted = approve(engine, card)
    assert posted["kind"] == "posted", posted
    if replay:
        again = approve(engine, card)
        assert (again["kind"], again["data"], again["text"]) == ("posted", posted["data"], posted["text"])
    return posted


def record_visit_scenario(request, engine):
    return visit_fields(equipment(engine)["number"]), "Record a 90 minute visit to replace the wiring today."


def bill_visit_scenario(request, engine):
    visit_stock(engine)
    number = record_visit(engine, equipment(engine)["number"], parts=[PART])
    return {"visit": number}, "Bill the parts used on the visit today."


def issue_visit_scenario(request, engine):
    fields, _ = bill_visit_scenario(request, engine)
    return fields, "Issue the parts used on the warranty visit today."


def cancel_visit_scenario(request, engine):
    fields, _ = issue_visit_scenario(request, engine)
    post_visit(engine, "issue_service_visit_parts", **fields)
    return fields, "Cancel the issued warranty visit today."


NO_MONEY_SCENARIOS = {
    "add_equipment": add_equipment,
    "change_equipment": change_equipment,
    "record_maintenance_request": record_request,
    "close_maintenance_request": close_request,
    "add_preventive_schedule": add_schedule,
    "change_preventive_schedule": change_schedule,
    "record_service_visit": record_visit_scenario,
}
MONEY_SCENARIOS = {
    "bill_service_visit": bill_visit_scenario,
    "issue_service_visit_parts": issue_visit_scenario,
    "cancel_service_visit": cancel_visit_scenario,
}
