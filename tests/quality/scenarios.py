"""The five inspection writes with no postings."""
from erpclaw_core import door, uploads
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import is_enabled

ITEM = "Copper Wire"
SUPPLIER = "Elm Bearing Foundry"
CHECK = {"check": "Surface", "specification": "Smooth"}
FILE = "certificate.pdf"


def _play(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return out["data"]


def _enable(engine):
    with engine.connect() as conn:
        enabled = is_enabled(conn, "quality")
    if not enabled:
        _play(engine, "switch_on_plugin", plugin="quality")


def save_inspection_template(request, engine):
    _enable(engine)
    return {"item": ITEM, "name": "Wire checks", "lines": [CHECK]}, "Save Wire checks for Copper Wire."


def record_inspection(request, engine):
    _enable(engine)
    _play(engine, "add_warehouse", name="Main Warehouse", default=True)
    _play(engine, "add_item", name="Inspection Wire", kind="stock", price="2.00", lot_tracked=True,
          valuation_method="fifo")
    _play(engine, "add_supplier", name=SUPPLIER)
    _play(engine, "record_goods_received", supplier=SUPPLIER, settlement="still_owed", warehouse="Main Warehouse",
          lines=[{"item": "Inspection Wire", "quantity": "1", "rate": "2.00", "lot": "WIRE-1"}])
    return ({"item": "Inspection Wire", "lot": "WIRE-1", "warehouse": "Main Warehouse",
             "lines": [{**CHECK, "result": "pass"}]}, "Record the surface check for lot WIRE-1.")


def _inspection(request, engine):
    args, _ = record_inspection(request, engine)
    return _play(engine, "record_inspection", **args)["number"]


def record_verdict(request, engine):
    number = _inspection(request, engine)
    return {"inspection": number, "verdict": "accept"}, "Accept the inspection."


def attach_certificate(request, engine):
    number = _inspection(request, engine)
    owner = door.person(engine)
    with engine.begin() as conn:
        uploads.hold(company_ctx(conn), owner["name"], FILE, b"%PDF-1.4\n%%EOF\n")
    return {"inspection": number, "files": [FILE]}, "Attach certificate.pdf to the inspection."


def remove_certificate(request, engine):
    args, _ = attach_certificate(request, engine)
    _play(engine, "attach_certificate", **args)
    return {"inspection": args["inspection"], "file": FILE}, "Remove certificate.pdf from the inspection."


NO_MONEY_SCENARIOS = {
    "save_inspection_template": save_inspection_template,
    "record_inspection": record_inspection,
    "record_verdict": record_verdict,
    "attach_certificate": attach_certificate,
    "remove_certificate": remove_certificate,
}


def raise_non_conformance(request, engine):
    number = _inspection(request, engine)
    return ({"inspection": number, "subject": "Damaged coating", "details": "Scratches on the surface."},
            "Record the damaged coating on the inspection.")


def _complaint(request, engine):
    fields, _ = raise_non_conformance(request, engine)
    return _play(engine, "raise_non_conformance", **fields)["number"]


def plan_action(request, engine):
    number = _complaint(request, engine)
    return ({"non_conformance": number, "kind": "corrective",
             "resolutions": [{"problem": "Find the source of the scratches", "who": "Pat", "due_date": "2026-11-02"}]},
            "Plan a corrective action for Pat.")


def complete_resolution(request, engine):
    fields, _ = plan_action(request, engine)
    action = _play(engine, "plan_action", **fields)["number"]
    return {"action_number": action, "position": 1, "resolution": "Replaced the worn guide."}, "Complete the first resolution."


def resolve_non_conformance(request, engine):
    number = _complaint(request, engine)
    return {"non_conformance": number}, "Resolve the non-conformance."


def cancel_non_conformance(request, engine):
    number = _complaint(request, engine)
    return {"non_conformance": number}, "Cancel the non-conformance."


NO_MONEY_SCENARIOS.update({
    "raise_non_conformance": raise_non_conformance,
    "plan_action": plan_action,
    "complete_resolution": complete_resolution,
    "resolve_non_conformance": resolve_non_conformance,
    "cancel_non_conformance": cancel_non_conformance,
})
