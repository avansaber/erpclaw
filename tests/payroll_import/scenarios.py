"""Card scenarios for the payroll import: approve a map, import a run, reverse it."""
from functools import partial

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_payroll_import import tables as pt
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import enabled_plugins

ROWS = [("GROSS", "6110"), ("ER_TAX", "6120"), ("NET", "2120"), ("FED_WH", "2130"), ("STATE_WH", "2140")]
ADDS = [{"number": "6110", "name": "Salaries and Wages", "parent": "6000"},
        {"number": "6120", "name": "Payroll Taxes", "parent": "6000"},
        {"number": "2120", "name": "Accrued Payroll", "parent": "2000"},
        {"number": "2130", "name": "Federal Withholding Payable", "parent": "2000"},
        {"number": "2140", "name": "State Withholding Payable", "parent": "2000"}]
TYPED = [{"code": "GROSS", "debit": "5000.00"}, {"code": "ER_TAX", "debit": "382.51"},
         {"code": "NET", "credit": "3911.37"}, {"code": "FED_WH", "credit": "1121.13"},
         {"code": "STATE_WH", "credit": "350.01"}]


def _save(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], owner)
    assert result["kind"] == "posted", result
    return result["data"]


def _ready(engine):
    with engine.connect() as conn:
        if "payroll_import" not in enabled_plugins(conn):
            _save(engine, "switch_on_plugin", plugin="payroll_import")
        company = company_ctx(conn).company_id
        mapped = conn.execute(select(pt.pay_map.c.id).where(
            pt.pay_map.c.company_id == company)).first()
    if mapped is None:
        _save(engine, "set_payroll_map", provider="Acme Payroll",
              rows=[{"code": code, "account": account, "net_pay": code == "NET"}
                    for code, account in ROWS],
              add_accounts=ADDS)


def _import_fields(**over):
    fields = {"provider": "Acme Payroll", "run_id": "R-0101", "pay_date": "2026-10-15",
              "period_start": "2026-10-01", "period_end": "2026-10-15", "lines": TYPED}
    fields.update(over)
    return fields


def set_payroll_map(request, engine):
    _ready(engine)
    rows = [{"code": code, "account": account, "net_pay": code == "NET"} for code, account in ROWS]
    return ({"provider": "Acme Payroll",
             "rows": [*rows, {"code": "BENEFITS", "account": "6190"}],
             "add_accounts": [{"number": "6190", "name": "Other Payroll Costs", "parent": "6000"}]},
            "Approve a new Acme Payroll map, adding the account it needs.")


def import_pay_run(request, engine):
    _ready(engine)
    return _import_fields(), "Import pay run R-0101 from typed lines at the provider's amounts."


def reverse_pay_run(request, engine):
    _ready(engine)
    made = _save(engine, "import_pay_run", **_import_fields())
    return {"run": made["number"]}, "Reverse pay run R-0101."


def _paid(engine) -> dict:
    """An imported run and a journal entry that paid its net pay, as the link takes them."""
    _ready(engine)
    run = _save(engine, "import_pay_run", **_import_fields())["number"]
    entry = _save(engine, "record_journal", date="2026-10-15", lines=[
        {"account": "2120", "debit": "3911.37", "credit": None},
        {"account": "1100", "debit": None, "credit": "3911.37"}])["number"]
    return {"run": run, "entry": entry}


def link_pay_run_payment(request, engine):
    fields = {**_paid(engine), "account": "2120", "amount": "3911.37"}
    return fields, "Link the bank payment of 3,911.37 to pay run R-0101."


def unlink_pay_run_payment(request, engine):
    fields = _paid(engine)
    _save(engine, "link_pay_run_payment", **fields, account="2120", amount="3911.37")
    return fields, "Take back the link of the payment to pay run R-0101."


NO_MONEY_SCENARIOS = {"set_payroll_map": set_payroll_map, "link_pay_run_payment": link_pay_run_payment,
                      "unlink_pay_run_payment": unlink_pay_run_payment}
MONEY_SCENARIOS = {"import_pay_run": import_pay_run, "reverse_pay_run": reverse_pay_run}
KIT_SCENARIOS = {action: partial(scenario, None)
                 for action, scenario in (NO_MONEY_SCENARIOS | MONEY_SCENARIOS).items()}
