"""Category defaults and the chart accounts used for asset costs and depreciation."""
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field
from sqlalchemy import select

from erpclaw_core import accounts, models as m
from erpclaw_core.common import Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import PLAIN, to_decimal
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.textkey import text_key

from ..schedule import editable, planned_months, void_planned, voided_words
from ..tables import asset, category

APP = "fixed_assets"
ROLES = {"cost_account": "fixed_asset", "accumulated_account": "accumulated_depreciation",
         "depreciation_account": "depreciation"}
LABELS = {"cost_account": "Cost account", "accumulated_account": "Accumulated depreciation",
          "depreciation_account": "Depreciation expense", "gain_loss_account": "Gain or loss account"}
Method = Literal["straight_line", "declining_balance"]
Name = Annotated[str, Field(min_length=1, max_length=60)]
Account = Annotated[str, Field(min_length=1, max_length=200)]


def whole_life(value):
    if type(value) is not int or not 1 <= value <= 600:
        raise Refusal("The life is a whole number of months from 1 to 600.", "fa_bad_life", field="life_months")
    return value


Life = Annotated[int, BeforeValidator(whole_life)]


class NewAccount(Input):
    role: Literal["fixed_asset", "accumulated_depreciation", "depreciation"]
    number: str = Field(min_length=1, max_length=20)
    name: Account
    parent: Account


class CategoryInput(Input):
    def takes_no_date(self, ctx):
        return True


class AddCategory(CategoryInput):
    name: Name
    cost_account: Account
    accumulated_account: Account
    depreciation_account: Account
    gain_loss_account: Account | None = None
    method: Method = "straight_line"
    life_months: Life
    yearly_rate: str | None = None
    new_accounts: list[NewAccount] = Field(default_factory=list, max_length=3)


class ChangeCategory(CategoryInput):
    category: Name
    name: Name | None = None
    cost_account: Account | None = None
    accumulated_account: Account | None = None
    depreciation_account: Account | None = None
    gain_loss_account: Account | None = None
    method: Method | None = None
    life_months: Life | None = None
    yearly_rate: str | None = None
    new_accounts: list[NewAccount] = Field(default_factory=list, max_length=3)


def by_id(ctx, table, row_id):
    return ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id,
                                              table.c.id == row_id)).mappings().one()


def find_category(ctx, said):
    row = ctx.conn.execute(select(category).where(category.c.company_id == ctx.company_id,
                           category.c.name_key == text_key(said))).mappings().first()
    if row is None:
        raise Refusal(f"There is no asset category {said}.", "fa_unknown_category", field="category")
    return row


def terms(inp, current):
    method = inp.method or current["method"]
    life = inp.life_months or current["life_months"]
    rate = inp.yearly_rate if inp.yearly_rate is not None else current.get("yearly_rate")
    if method == "straight_line":
        if inp.yearly_rate is not None:
            raise Refusal("Only declining balance takes a yearly rate.", "invalid_field", field="yearly_rate")
        rate = None
    elif not rate or not PLAIN.fullmatch(rate) or not 0 < to_decimal(rate) <= 100:
        raise Refusal("The yearly rate must be over zero and at most 100 percent.", "invalid_field", field="yearly_rate")
    return {"method": method, "life_months": life, "yearly_rate": rate}


def check_account(field, row):
    role = row["account_type"]
    live = not row["is_group"] and not row["frozen"]
    name = f"{row['number']} {row['name']}"
    if field == "cost_account" and not (live and role == "fixed_asset"):
        raise Refusal(f"{name} is not a fixed-asset account.", "fa_cost_account")
    if field == "accumulated_account" and not (live and row["root_type"] == "asset"
                                               and role in (None, "accumulated_depreciation")):
        raise Refusal(f"{name} is not an asset account that can hold accumulated depreciation.", "fa_accumulated_account")
    if field == "depreciation_account" and not (live and row["root_type"] == "expense" and role in (None, "depreciation")):
        raise Refusal(f"{name} is not an expense account for depreciation.", "fa_expense_account")
    if field == "gain_loss_account" and not (live and row["root_type"] in ("income", "expense")):
        raise Refusal(f"{name} is not an income or expense account for disposal gains and losses.",
                      "fa_gain_loss_account")


def check_gain_loss(row):
    check_account("gain_loss_account", row)


def _requested_accounts(ctx, inp):
    planned = {}
    if inp.new_accounts and not is_enabled(ctx.conn, "chart"):
        raise Refusal("Switch on the chart app to add accounts.", "plugin_not_enabled", plugin="chart")
    for new in inp.new_accounts:
        field = next(key for key, role in ROLES.items() if role == new.role)
        if getattr(inp, field) not in (new.name, new.number) or field in planned:
            raise Refusal("Each new account must be one of the category's named accounts.", "invalid_field")
        parent = accounts.find_account(ctx, new.parent)
        accounts.check_parent(ctx, parent)
        accounts.check_number_free(ctx, new.number)
        accounts.check_name_free(ctx, parent, new.name)
        for row in planned.values():
            if new.number == row["number"]:
                raise Refusal(f"Account number {new.number} appears twice.", "chart_duplicate")
            if row["parent_id"] == parent["id"] and accounts.norm_name(row["name"]) == accounts.norm_name(new.name):
                raise Refusal(f"{new.name} already exists under {parent['number']} {parent['name']}.", "account_exists")
        row = dict(id=None, number=new.number, name=new.name, root_type=parent["root_type"], parent_id=parent["id"],
                   normal_side=m.ROLE_SIDES[new.role][1], account_type=new.role, frozen=False, is_group=False)
        accounts.check_role(ctx, row, new.role)
        planned[field] = row
    return planned


def category_assets(ctx, category_id):
    return ctx.conn.execute(select(asset).where(asset.c.company_id == ctx.company_id,
        asset.c.category_id == category_id, asset.c.status == "registered").order_by(asset.c.number)).mappings().all()


def category_plan(ctx, inp):
    current = find_category(ctx, inp.category) if isinstance(inp, ChangeCategory) else {}
    name = inp.name or current["name"]
    name_key = text_key(name)
    existing = ctx.conn.scalar(select(category.c.id).where(category.c.company_id == ctx.company_id,
                                                          category.c.name_key == name_key))
    if existing and existing != current.get("id"):
        raise Refusal(f"There is already an asset category named {name}.", "invalid_field", field="name")
    planned = _requested_accounts(ctx, inp)
    reads = [("company", ctx.company_id)]
    if current:
        reads.append((category.name, current["id"]))
        for row in category_assets(ctx, current["id"]):
            reads.append((asset.name, row["id"]))
            reads.extend(editable(ctx, row))
    if planned:
        reads.extend(("account", key) for key in ctx.conn.scalars(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id)))
    resolved = {}
    for field in ROLES:
        said = getattr(inp, field)
        row = planned.get(field)
        if row is None:
            row = accounts.find_account(ctx, said) if said else by_id(ctx, m.account, current[field + "_id"])
            reads.append(("account", row["id"]))
        check_account(field, row)
        resolved[field] = row
    if inp.gain_loss_account is not None:
        gain_loss = accounts.find_account(ctx, inp.gain_loss_account)
        reads.append(("account", gain_loss["id"]))
    elif current and current.get("gain_loss_account_id"):
        gain_loss = by_id(ctx, m.account, current["gain_loss_account_id"])
        reads.append(("account", gain_loss["id"]))
    else:
        gain_loss = None
    if gain_loss is not None:
        check_gain_loss(gain_loss)
    resolved["gain_loss_account"] = gain_loss
    return current, {"name": name, "name_key": name_key, **terms(inp, current)}, resolved, reads


def show_terms(shown, values):
    shown.line("Method", values["method"].replace("_", " "))
    shown.line("Life", f"{shown.quantity(values['life_months'])} months")
    if values["yearly_rate"] is not None:
        shown.line("Yearly rate", shown.quantity(values["yearly_rate"]) + "%")


def preview_category(ctx, inp):
    current, values, resolved, _ = category_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Change an asset category" if current else "Add an asset category")
    shown.line("Category", values["name"])
    for field, row in resolved.items():
        if row is not None:
            shown.line(LABELS[field], f"{row['number']} {row['name']}")
    for new in inp.new_accounts:
        shown.line("New account", f"{new.number} {new.name} under {new.parent}")
    show_terms(shown, values)
    voided = [(row["number"], planned_months(ctx, row["id"]))
              for row in (category_assets(ctx, current["id"]) if current else [])]
    voided = [(number, months) for number, months in voided if months]
    for number, months in voided:
        shown.line(f"Schedule of {number}", voided_words(shown, months))
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(ctx.today, values, voided))


def commit_category(ctx, inp, key):
    current, values, resolved, _ = category_plan(ctx, inp)
    if inp.new_accounts:
        call_service(ctx, APP, "chart.insert_accounts", {"rows": [r.model_dump() for r in inp.new_accounts]})
    for field, row in resolved.items():
        values[field + "_id"] = None if row is None else (row["id"] or accounts.find_account(ctx, row["number"])["id"])
    if current:
        identifier = current["id"]
        void_planned(ctx, [row["id"] for row in category_assets(ctx, identifier)])
        ctx.conn.execute(category.update().where(
            category.c.company_id == ctx.company_id, category.c.id == identifier).values(
                name=values["name"], name_key=values["name_key"], cost_account_id=values["cost_account_id"],
                accumulated_account_id=values["accumulated_account_id"],
                depreciation_account_id=values["depreciation_account_id"],
                gain_loss_account_id=values["gain_loss_account_id"], method=values["method"],
                life_months=values["life_months"], yearly_rate=values["yearly_rate"]))
        action = "change_asset_category"
    else:
        identifier = new_id()
        ctx.conn.execute(category.insert().values(id=identifier, company_id=ctx.company_id, **values))
        action = "add_asset_category"
    audit(ctx, action, category.name, identifier)
    numbers = {field: (row["number"] if row is not None else None) for field, row in resolved.items()}
    return Result(f"Saved asset category {values['name']}.", category_data(values, numbers))


def category_data(row, numbers):
    return {**{field: row[field] for field in ("name", "method", "life_months", "yearly_rate")}, **numbers}


def list_categories(ctx, inp):
    query = select(category).where(category.c.company_id == ctx.company_id).order_by(category.c.name_key)
    for field in ROLES:
        account = m.account.alias(field)
        query = query.add_columns(account.c.number.label(field)).join(account, account.c.id == category.c[field + "_id"])
    gain_loss = m.account.alias("gain_loss_account")
    query = query.add_columns(gain_loss.c.number.label("gain_loss_account")).outerjoin(
        gain_loss, gain_loss.c.id == category.c.gain_loss_account_id)
    rows = [category_data(row, {**{field: row[field] for field in ROLES},
                                "gain_loss_account": row["gain_loss_account"]})
            for row in ctx.conn.execute(query).mappings()]
    lines = []
    for row in rows:
        rate = f", {row['yearly_rate']}% per year" if row["yearly_rate"] else ""
        lines.append(f"{row['name']}: cost {row['cost_account']}, accumulated depreciation "
                     f"{row['accumulated_account']}, expense {row['depreciation_account']}. "
                     f"{row['method'].replace('_', ' ')}, {row['life_months']} months{rate}.")
    return Result("\n".join(lines) or "There are no asset categories.", {"categories": rows})


def write(name, description, model, preview, read_set, commit, policy="ask"):
    return WriteContract(name, APP, "write", description, model, preview=preview, read_set=read_set, commit=commit,
                         find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=name),
                         moves_money=False, policy_class=policy,
                         no_date_reason=({"en": "these defaults apply when the category is saved."}
                                         if issubclass(model, CategoryInput) else None))


CONTRACTS = [
    write("add_asset_category", "Add an asset category with its accounts and depreciation defaults.", AddCategory,
          preview_category, lambda ctx, inp: category_plan(ctx, inp)[3], commit_category),
    write("change_asset_category", "Change an asset category's accounts, name or defaults.", ChangeCategory,
          preview_category, lambda ctx, inp: category_plan(ctx, inp)[3], commit_category),
    Contract("list_asset_categories", APP, "read", "List asset categories with their accounts and defaults.",
             Input, run=list_categories),
]
