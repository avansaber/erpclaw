"""Approved CRM records used by the contract checks."""
from erpclaw_core import door


def _save(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], owner)
    assert result["kind"] == "posted", result
    return result["data"]["number"] if "number" in result["data"] else None


def _ready(engine):
    owner = door.person(engine)
    apps = door.act(engine, "list_plugins", {}, owner)["data"]["rows"]
    if any(app["name"] == "crm" and app["status"] == "off" for app in apps):
        _save(engine, "switch_on_plugin", plugin="crm")


def add_lead(request, engine):
    _ready(engine)
    return ({"name": "Priya Shah", "company": "Cedar Clinic"}, "Add a lead for Priya Shah at Cedar Clinic.")


def close_lead(request, engine):
    _ready(engine)
    lead = _save(engine, "add_lead", name="Oak Clinic")
    return ({"lead": lead, "note": "No answer"}, f"Close lead {lead} and record that there was no answer.")


def convert_lead(request, engine):
    _ready(engine)
    lead = _save(engine, "add_lead", name="Bright Dental", city="Leeds")
    return ({"lead": lead}, f"Convert lead {lead} to a customer.")


def add_contact(request, engine):
    _ready(engine)
    return ({"name": "Priya Shah", "customer": "Hooli"}, "Add Priya Shah as a contact for Hooli.")


def add_opportunity(request, engine):
    _ready(engine)
    return ({"title": "Fit out", "customer": "Hooli", "expected_amount": "1000.00"},
            "Add a fit out opportunity for Hooli worth 1,000.00.")


def _opportunity(engine):
    fields, _ = add_opportunity(None, engine)
    return _save(engine, "add_opportunity", **fields)


def change_opportunity_stage(request, engine):
    opportunity = _opportunity(engine)
    return ({"opportunity": opportunity, "stage": "qualified"}, f"Qualify opportunity {opportunity}.")


def record_activity(request, engine):
    _ready(engine)
    contact = _save(engine, "add_contact", name="Priya Shah", customer="Hooli")
    return ({"subject": "Discuss renewal", "kind": "call", "contact": contact},
            f"Record a renewal call with contact {contact}.")


def complete_activity(request, engine):
    fields, _ = record_activity(None, engine)
    activity = _save(engine, "record_activity", **fields)
    return ({"activity": activity}, f"Complete activity {activity}.")


def make_estimate_for_opportunity(request, engine):
    opportunity = _opportunity(engine)
    return ({"opportunity": opportunity, "items": [{"item": "Copper Wire", "quantity": "3"}]},
            f"Make an estimate for three Copper Wire for opportunity {opportunity}.")


NO_MONEY_SCENARIOS = {
    "add_lead": add_lead,
    "close_lead": close_lead,
    "convert_lead": convert_lead,
    "add_contact": add_contact,
    "add_opportunity": add_opportunity,
    "change_opportunity_stage": change_opportunity_stage,
    "record_activity": record_activity,
    "complete_activity": complete_activity,
    "make_estimate_for_opportunity": make_estimate_for_opportunity,
}

NO_MONEY_UPDATES = {
    "add_opportunity": {"crm_opportunity": None},
    "change_opportunity_stage": {"crm_opportunity": ("stage", "expected_amount", "expected_closing_date")},
    "make_estimate_for_opportunity": {"crm_opportunity": ("latest_estimate_id", "latest_estimate_number"),
                                      "sales_estimate": None, "sales_estimate_line": None},
}
