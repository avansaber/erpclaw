"""Configure a counter and its tender accounts."""
import json
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, models
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customer_label, find_customer, normalise_name
from erpclaw_core.money import MoneyError, canonical, to_amount
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.previews import require_bank_or_clearing

from .. import tables as t


def money(ctx, value):
    return canonical(value, ctx.currency)


def nonnegative(ctx, value, field):
    try:
        return to_amount(value, ctx.currency)
    except MoneyError as exc:
        raise Refusal(f"{field.replace('_', ' ').capitalize()}: {exc}", "bad_amount", field=field) from None


def check_account(field, account):
    if field in ("cash_account", "card_account"):
        require_bank_or_clearing(account)
        return
    role = field.removesuffix("_account")
    if account["account_type"] != "pos_" + role or account["frozen"] or account["is_group"]:
        raise Refusal(f"Choose a live account with the {role.replace('_', ' ')} role.", "pos_account_role")


def query(ctx, table):
    return select(table).where(table.c.company_id == ctx.company_id)


def find_till(ctx, name, *, lock=False, required=True):
    statement = select(t.till).where(t.till.c.company_id == ctx.company_id, t.till.c.name_key == normalise_name(name))
    row = ctx.conn.execute(ledger.for_update(ctx, statement) if lock else statement).mappings().one_or_none()
    if required and row is None:
        raise Refusal(f"There is no till called {name}.", "pos_till_unknown")
    return row


def open_session(ctx, till, *, lock=False):
    statement = select(t.session).where(t.session.c.company_id == ctx.company_id, t.session.c.till_id == till["id"],
                                        t.session.c.closed_at.is_(None))
    return ctx.conn.execute(ledger.for_update(ctx, statement) if lock else statement).mappings().one_or_none()


def refuse_open(name):
    raise Refusal(f"Till {name} has an open session; close it first.", "pos_session_open")


def refuse_blank_tax(names, field):
    """A blank tax name is refused, never dropped, so that it is not read as no tax. A waiting card that holds one
    ends with this refusal when it is approved."""
    if any(not name.strip() for name in names or []):
        raise Refusal("A tax name is blank. Name the tax, or leave it out.", "invalid_field", field=field)


class TillFields(Input):
    name: str = Field(min_length=1, max_length=140)
    warehouse: str
    cash_account: str
    card_account: str | None = None
    walk_in_customer: str
    default_taxes: list[str] = Field(default_factory=list, max_length=5)
    cash_step: str | None = None
    rounding_gain_account: str | None = None
    rounding_loss_account: str | None = None
    over_short_account: str

    def takes_no_date(self, ctx):
        return True


def tax_names(ctx, said):
    """Each default tax by its full name, refused now as a sale using it would refuse it."""
    said = [name.strip() for name in said if name.strip()]
    if not said:
        return [], []
    found = call_service(ctx, "pos", "tax.compute", {
        "document": "invoice", "date": ctx.today.isoformat(), "currency": ctx.currency,
        "lines": [{"line": 1, "net": "1", "quantity": "1", "taxes": said}]})["lines"][0]["taxes"]
    return [row["tax"] for row in found], [row["tax_id"] for row in found]


def items_without_tax_words(ctx, default_taxes):
    """When the till has a default tax and an item has no tax of its own: how many, and the action that sets
    them. Nothing when the tax app is off, or the till has no default tax, or every item has a tax."""
    if not json.loads(default_taxes):
        return ""
    try:
        return call_service(ctx, "pos", "tax.items_without_tax", {})["words"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return ""


def till_plan(ctx, inp, change, lock=False):
    till = find_till(ctx, inp.name, lock=lock, required=change)
    if till and not change:
        raise Refusal(f"There is already a till called {inp.name}.", "pos_till_exists")
    if till and open_session(ctx, till):
        refuse_open(till["name"])
    step = None
    if inp.cash_step is not None:
        try:
            step = to_amount(inp.cash_step, ctx.currency)
        except MoneyError:
            pass
        if step not in {Decimal(x) for x in ("0.05", "0.10", "0.25", "0.50", "1.00")}:
            raise Refusal("The cash step is one of 0.05, 0.10, 0.25, 0.50 or 1.00.", "pos_bad_step")
        if not inp.rounding_gain_account or not inp.rounding_loss_account:
            raise Refusal("A cash step needs a rounding gain account and a rounding loss account.",
                          "pos_rounding_accounts")
    warehouses = call_service(ctx, "pos", "stock.list_warehouses", {})["warehouses"]
    warehouse = next((w for w in warehouses if normalise_name(w["name"]) == normalise_name(inp.warehouse)), None)
    if not warehouse:
        raise Refusal(f"There is no warehouse called {inp.warehouse}.", "warehouse_unknown")
    customer = find_customer(ctx, inp.walk_in_customer)
    taxes, tax_ids = tax_names(ctx, inp.default_taxes)
    values = dict(warehouse_id=warehouse["warehouse"], warehouse_name=warehouse["name"], customer_id=customer["id"],
                  cash_step=money(ctx, step) if step else None, default_taxes=json.dumps(taxes))
    rows = [("stock_warehouse", warehouse["warehouse"]), ("party", customer["id"]),
            *(("tax_rate", identifier) for identifier in tax_ids)]
    if till:
        rows.append(("pos_till", till["id"]))
    for field in t.ACCOUNTS:
        said = getattr(inp, field)
        account = find_account(ctx, said) if said is not None else None
        values[field] = account["id"] if account else None
        if not account:
            continue
        check_account(field, account)
        rows.append(("account", account["id"]))
    return till, values, rows


def display(ctx, till):
    ids = [till[field] for field in t.ACCOUNTS if till[field]]
    accounts = dict(ctx.conn.execute(select(models.account.c.id, models.account.c.number).where(
        models.account.c.company_id == ctx.company_id, models.account.c.id.in_(ids))).all())
    customer = ctx.conn.scalar(select(models.party.c.name).where(models.party.c.company_id == ctx.company_id,
                                                              models.party.c.id == till["customer_id"]))
    return {"name": till["name"], "warehouse": till["warehouse_name"], "walk_in_customer": customer,
            "cash_step": till["cash_step"], "default_taxes": json.loads(till["default_taxes"]),
            **{field: accounts.get(till[field]) for field in t.ACCOUNTS}, "open": bool(open_session(ctx, till))}


CARD_FIELDS = (("warehouse_id", "Warehouse"), ("customer_id", "Walk-in customer"),
               ("cash_account", "Cash account"), ("card_account", "Card account"), ("cash_step", "Cash step"),
               ("default_taxes", "Default taxes"), ("rounding_gain_account", "Rounding gain account"),
               ("rounding_loss_account", "Rounding loss account"), ("over_short_account", "Over and short account"))


def chosen(ctx, values):
    """A till's settings in a card's words: each record by its own number and name."""
    ids = [values[field] for field in t.ACCOUNTS if values[field]]
    accounts = {row.id: f"{row.number} {row.name}" for row in ctx.conn.execute(select(
        models.account.c.id, models.account.c.number, models.account.c.name).where(
        models.account.c.company_id == ctx.company_id, models.account.c.id.in_(ids)))}
    customer = ctx.conn.execute(select(models.party).where(
        models.party.c.company_id == ctx.company_id, models.party.c.id == values["customer_id"])).mappings().one()
    warehouses = call_service(ctx, "pos", "stock.list_warehouses", {})["warehouses"]
    warehouse = next((w["name"] for w in warehouses if w["warehouse"] == values["warehouse_id"]),
                     values["warehouse_name"])
    return {"warehouse_id": warehouse, "customer_id": customer_label(ctx, dict(customer)),
            "cash_step": values["cash_step"], "default_taxes": ", ".join(json.loads(values["default_taxes"])),
            **{field: accounts.get(values[field]) for field in t.ACCOUNTS}}


def setup_contract(change):
    name = "change_till" if change else "set_up_till"
    title = "Change a till" if change else "Set up a till"

    def preview(ctx, inp):
        refuse_blank_tax(inp.default_taxes, "default_taxes")
        till, values, _ = till_plan(ctx, inp, change)
        shown = Shown(ctx.currency)
        shown.title(title)
        shown.line("Name", till["name"] if till else inp.name)
        new = chosen(ctx, values)
        old = chosen(ctx, till) if till else None
        for field, label in CARD_FIELDS:
            if old and till[field] != values[field]:
                shown.line(label, f"was {old[field] or 'none'}, now {new[field] or 'none'}")
            elif new[field] or (old is None and field == "default_taxes"):
                shown.line(label, new[field] or "none")
        shown.book("Nothing is posted.")
        return Preview(shown.card(), state_token(values))

    def save(ctx, inp, key):
        ledger.lock_chain(ctx)
        till, values, _ = till_plan(ctx, inp, change, lock=True)
        if change:
            stmt = t.till.update().where(t.till.c.company_id == ctx.company_id, t.till.c.id == till["id"]).values(
                warehouse_id=values["warehouse_id"], warehouse_name=values["warehouse_name"],
                customer_id=values["customer_id"], default_taxes=values["default_taxes"], cash_step=values["cash_step"],
                cash_account=values["cash_account"], card_account=values["card_account"],
                rounding_gain_account=values["rounding_gain_account"], rounding_loss_account=values["rounding_loss_account"],
                over_short_account=values["over_short_account"])
        else:
            stmt = t.till.insert().values(company_id=ctx.company_id, id=new_id(), name=inp.name,
                                          name_key=normalise_name(inp.name), **values)
        made = ctx.conn.execute(stmt.returning(t.till)).mappings().one()
        audit(ctx, name, "pos_till", made["id"], detail={"name": inp.name})
        words = items_without_tax_words(ctx, values["default_taxes"])
        return Result(f"Saved till {inp.name}." + (f" {words}" if words else ""), display(ctx, made))

    return WriteContract(name, "pos", "write", title + ".", TillFields, preview=preview, commit=save,
                         read_set=lambda ctx, inp: till_plan(ctx, inp, change)[2],
                         find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=name),
                         no_date_reason={"en": "till settings apply as soon as they are saved."},
                         policy_class="ask", moves_money=False)


def list_tills(ctx, inp):
    warehouses = {}
    if is_enabled(ctx.conn, "stock"):
        linked = call_service(ctx, "pos", "stock.list_warehouses", {})["warehouses"]
        warehouses = {row["warehouse"]: row["name"] for row in linked}
    rows = []
    for till in ctx.conn.execute(query(ctx, t.till).order_by(t.till.c.name)).mappings():
        row = display(ctx, till)
        row["warehouse"] = warehouses.get(till["warehouse_id"], till["warehouse_name"])
        rows.append(row)
    return Result("\n".join(row["name"] for row in rows) or "There are no tills.", {"tills": rows})


CONTRACTS = [setup_contract(False), setup_contract(True),
             Contract("list_tills", "pos", "read", "List tills and their settings.", Input, run=list_tills)]
