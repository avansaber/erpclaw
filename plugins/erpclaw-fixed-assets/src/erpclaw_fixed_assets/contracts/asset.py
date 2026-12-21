"""Asset cards take cost from a standing debit and keep its account for the life of the record."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import accounts, ledger, models as m
from erpclaw_core.common import Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, state_token
from erpclaw_core.document_numbers import posting_of_number
from erpclaw_core.money import MoneyError, canonical, fmt, to_amount
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service

from ..schedule import (disposed_refusal, editable, history, history_text, planned_months, void_planned,
                        voided_words)
from ..services import counted_balance, counts_line, line_chain, standing_disposals
from ..tables import asset, category
from .category import APP, Life, Method, Name, by_id, check_account, find_category, show_terms, terms, write

AssetName = Annotated[str, Field(min_length=1, max_length=100)]


class AddAsset(Input):
    name: AssetName
    category: Name
    source_document: str = Field(min_length=1, max_length=200, description="Document number of the posted cost.")
    source_line: int | None = Field(default=None, ge=1, description="Bill or journal line number, when needed.")
    in_use_date: date
    method: Method | None = None
    life_months: Life | None = None
    residual: str = "0"
    yearly_rate: str | None = None


class AssetNumber(Input):
    asset: str = Field(min_length=1, max_length=40, description="Asset number.")


class ChangeAsset(AssetNumber):
    name: AssetName | None = None
    in_use_date: date | None = None
    method: Method | None = None
    life_months: Life | None = None
    residual: str | None = None
    yearly_rate: str | None = None


class ListAssets(Input):
    category: Name | None = None
    status: Literal["registered", "removed", "disposed"] | None = None


def find_asset(ctx, said, registered=False):
    row = ctx.conn.execute(select(asset).where(asset.c.company_id == ctx.company_id,
                           asset.c.number == said.upper())).mappings().first()
    if row is None:
        raise Refusal(f"There is no asset {said}.", "fa_unknown_asset")
    if registered and row["status"] == "removed":
        raise Refusal(f"Asset {row['number']} has been removed.", "invalid_field", field="asset")
    if registered and row["status"] == "disposed":
        raise disposed_refusal(ctx, row)
    return row


def reversed_source(ctx, posting):
    return bool(posting["reverses_posting_id"] or ctx.conn.scalar(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.reverses_posting_id == posting["id"])))


def source(ctx, document, wanted, account):
    posting = posting_of_number(ctx, APP, document)
    if posting is None:
        raise Refusal(f"I can't find {document} in these books.", "voucher_unknown")
    if reversed_source(ctx, posting):
        raise Refusal(f"{document} is reversed, so it cannot be an asset's cost.", "fa_source_reversed")
    entries = ctx.conn.execute(select(m.ledger_entry).where(m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == posting["id"], m.ledger_entry.c.account_id == account["id"])
        .order_by(m.ledger_entry.c.line_no)).mappings()
    debits = {r["line_no"]: r for r in entries if r["functional_debit"] > 0}
    if posting["voucher_type"] == "supplier_bill":
        bill = call_service(ctx, APP, "purchases.bill_asset_lines", {"bill": document})
        debits = {r["line"]: debits[r["ledger_line"]] for r in bill["lines"]
                  if bill["state"] == "submitted" and r["account"] == account["id"] and r["ledger_line"] in debits}
    if wanted is None and len(debits) > 1:
        raise Refusal(f"{document} has several debits on {account['number']}. Which line?", "line_ambiguous",
                      options=[str(n) for n in debits], field="source_line")
    if wanted is None and not debits:
        raise Refusal(f"{document} has no debit on {account['number']} {account['name']}.", "fa_wrong_line")
    number = wanted if wanted is not None else next(iter(debits))
    if number not in debits:
        raise Refusal(f"Line {number} of {document} is not a debit on {account['number']} {account['name']}.",
                      "fa_wrong_line")
    return posting, number, debits[number]


def _residual(ctx, said, cost):
    try:
        residual = to_amount(said, ctx.currency)
        if residual < cost:
            return canonical(residual, ctx.currency)
    except MoneyError:
        pass
    raise Refusal("The residual must be zero or more and less than the cost.", "fa_bad_residual")


def _next_asset(ctx):
    period = ledger.open_period(ctx, ctx.today)
    year = by_id(ctx, m.fiscal_year, period["fiscal_year_id"])
    series = m.number_series
    value = ctx.conn.scalar(select(series.c.next_value).where(series.c.company_id == ctx.company_id,
                            series.c.series == "FA", series.c.fiscal_year == year["label"])) or 1
    return f"FA-{year['label']}-{value:05d}", period


def _tag_input(number):
    return {"kind": "Asset", "name": number, "make_kind": True}


def _merged_in_cost(ctx, account, counted, rows):
    """The cost that the assets recorded on accounts merged into this one bring to it. A merge brings in only what
    stands on those accounts: no cost whose document is reversed, none that a journal moved outside them, none that
    another asset's disposal already took off, and one cost that two assets stand for only once."""
    merged_in = [row for row in rows if row["cost_account_id"] != account["id"]
                 and not reversed_source(ctx, by_id(ctx, m.posting, row["source_posting_id"]))]
    if not merged_in:
        return Decimal(0)

    def chain(row):
        return line_chain(ctx, row["source_posting_id"], row["ledger_line"])

    entry, total = m.ledger_entry, Decimal(0)
    seen = {chain(row)[-1] for row in rows if row["cost_account_id"] == account["id"]}
    for row in merged_in:
        held = chain(row)
        stands_on = ctx.conn.scalar(select(entry.c.account_id).where(entry.c.company_id == ctx.company_id,
                                    entry.c.posting_id == held[-1][0], entry.c.line_no == held[-1][1]))
        if held[-1] in seen or stands_on not in counted or standing_disposals(
                ctx, *(condition for each in held for condition in counts_line(*each))):
            continue
        seen.add(held[-1])
        total += Decimal(row["cost"])
    return total


def add_plan(ctx, inp):
    cat = find_category(ctx, inp.category)
    account = by_id(ctx, m.account, cat["cost_account_id"])
    check_account("cost_account", account)
    document = inp.source_document.upper()
    posting, ordinal, entry = source(ctx, document, inp.source_line, account)
    cost = entry["functional_debit"]
    total = cost
    reads = [(category.name, cat["id"]), ("account", account["id"]), ("posting", posting["id"]),
             ("ledger_entry", entry["id"]), ("posting_chain_head", ctx.company_id)]
    # the accounts merged into this one count on it, with the assets recorded on them
    counted = accounts.merged_ids(ctx, account["id"])
    reads.extend(("account", merged) for merged in counted[1:])
    registered = []
    for row in ctx.conn.execute(select(asset).where(asset.c.company_id == ctx.company_id,
                                 asset.c.cost_account_id.in_(counted))).mappings().all():
        reads.append((asset.name, row["id"]))
        if row["status"] == "removed":
            continue
        if row["status"] == "disposed":
            if row["source_posting_id"] == posting["id"] and row["ledger_line"] == entry["line_no"]:
                raise Refusal(f"Line {ordinal} of {document} is already the cost of asset {row['number']}.",
                              "fa_source_taken")
            continue
        if row["source_posting_id"] == posting["id"] and row["ledger_line"] == entry["line_no"]:
            raise Refusal(f"Line {ordinal} of {document} is already the cost of asset {row['number']}.",
                          "fa_source_taken")
        registered.append(row)
        if row["cost_account_id"] == account["id"]:
            total += Decimal(row["cost"])
    total += _merged_in_cost(ctx, account, counted, registered)
    balance = counted_balance(ctx, account["id"], ctx.today)
    if total > balance:
        raise Refusal(f"Assets on {account['number']} {account['name']} would total {fmt(total, ctx.currency)}, "
                      f"more than its balance of {fmt(balance, ctx.currency)}.", "fa_over_balance")
    number, period = _next_asset(ctx)
    tag = call_service(ctx, APP, "core.preview_dimension_value", _tag_input(number))
    reads.extend(tuple(pair) for pair in tag["read_set"])
    reads.extend([("fiscal_period", period["id"]), ("fiscal_year", period["fiscal_year_id"])])
    values = dict(number=number, name=inp.name, category_id=cat["id"], source_document=document,
                  source_line=ordinal, ledger_line=entry["line_no"], source_posting_id=posting["id"],
                  cost_account_id=account["id"], cost=canonical(cost, ctx.currency), in_use_date=inp.in_use_date,
                  residual=_residual(ctx, inp.residual, cost), status="registered", **terms(inp, cat))
    return values, cat, reads


def _card(ctx, title, values, cat, voided=0):
    shown = Shown(ctx.currency)
    shown.title(title)
    shown.line("Asset", values["name"])
    shown.line("Category", cat["name"])
    shown.line("Source", f"{values['source_document']} line {values['source_line']}")
    shown.line("Cost", f"{shown.amount(values['cost'])} {ctx.currency}")
    shown.line("In use", values["in_use_date"].isoformat())
    shown.line("Residual", f"{shown.amount(values['residual'])} {ctx.currency}")
    show_terms(shown, values)
    shown.line("Tag", f"Asset: {values['number']}")
    if voided:
        shown.line("Schedule", voided_words(shown, voided))
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(ctx.today, values["number"], voided))


def preview_add(ctx, inp):
    values, cat, _ = add_plan(ctx, inp)
    return _card(ctx, "Add an asset", values, cat)


def asset_data(row, cat):
    data = {k: row[k] for k in ("number", "name", "cost", "source_document", "source_line", "residual",
                                "method", "life_months", "yearly_rate", "status", "tag_value_id")}
    return dict(data, category=cat["name"], in_use_date=row["in_use_date"].isoformat())


def commit_add(ctx, inp, key):
    values, cat, _ = add_plan(ctx, inp)
    number = next_number(ctx, "FA", ctx.today)
    if number != values["number"]:
        raise Refusal("The asset number changed. Prepare the card again.", "conflict")
    tag = call_service(ctx, APP, "core.make_dimension_value", _tag_input(number))
    values.update(id=new_id(), company_id=ctx.company_id, tag_value_id=tag["value_id"])
    ctx.conn.execute(asset.insert().values(**values))
    audit(ctx, "add_asset", asset.name, values["id"], detail={"number": number})
    return Result(f"Registered asset {number} {inp.name}.", asset_data(values, cat))


def change_plan(ctx, inp):
    row = find_asset(ctx, inp.asset, registered=True)
    editable(ctx, row)
    cat = by_id(ctx, category, row["category_id"])
    changes = dict(name=inp.name or row["name"], in_use_date=inp.in_use_date or row["in_use_date"],
                   residual=_residual(ctx, inp.residual if inp.residual is not None else row["residual"],
                                      Decimal(row["cost"])), **terms(inp, row))
    return row, cat, changes


def preview_change(ctx, inp):
    row, cat, changes = change_plan(ctx, inp)
    return _card(ctx, "Change an asset", {**row, **changes}, cat, planned_months(ctx, row["id"]))


def read_change(ctx, inp):
    row, cat, _ = change_plan(ctx, inp)
    return [(asset.name, row["id"]), (category.name, cat["id"]), *editable(ctx, row)]


def commit_change(ctx, inp, key):
    row, cat, changes = change_plan(ctx, inp)
    void_planned(ctx, [row["id"]])
    ctx.conn.execute(asset.update().where(asset.c.company_id == ctx.company_id, asset.c.id == row["id"]).values(
        name=changes["name"], in_use_date=changes["in_use_date"], method=changes["method"],
        life_months=changes["life_months"], residual=changes["residual"], yearly_rate=changes["yearly_rate"]))
    audit(ctx, "change_asset", asset.name, row["id"])
    return Result(f"Changed asset {row['number']}.", asset_data({**row, **changes}, cat))


def read_remove(ctx, inp):
    row = find_asset(ctx, inp.asset, registered=True)
    return [(asset.name, row["id"]), *editable(ctx, row)]


def preview_remove(ctx, inp):
    row = find_asset(ctx, inp.asset, registered=True)
    editable(ctx, row)
    shown = Shown(ctx.currency)
    shown.title("Remove an asset")
    shown.line("Asset", f"{row['number']} {row['name']}")
    shown.line("Date", ctx.today.isoformat())
    shown.line("Tag", f"The Asset tag {row['number']} stays live and may be frozen with freeze_dimension_value.")
    voided = planned_months(ctx, row["id"])
    if voided:
        shown.line("Schedule", voided_words(
            shown, voided, "If the asset is registered again, make the depreciation schedule again."))
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(ctx.today, row["id"], voided))


def commit_remove(ctx, inp, key):
    row = find_asset(ctx, inp.asset, registered=True)
    editable(ctx, row)
    void_planned(ctx, [row["id"]])
    ctx.conn.execute(asset.update().where(asset.c.company_id == ctx.company_id, asset.c.id == row["id"]).values(
        status="removed", removed_on=ctx.today, removed_by=ctx.actor))
    audit(ctx, "remove_asset", asset.name, row["id"])
    return Result(f"Removed asset {row['number']}.", {"number": row["number"], "status": "removed"})


def asset_text(shown, row):
    number = row["number"]
    cost = shown.amount(row["cost"], "cost", number)
    residual = shown.amount(row["residual"], "residual", number)
    rate = f", {row['yearly_rate']}% per year" if row["yearly_rate"] else ""
    return (f"{number} {row['name']} ({row['category']}, {row['status']}), cost {cost} {shown.currency}, "
            f"residual {residual} {shown.currency}. In use {row['in_use_date']}, "
            f"{row['method'].replace('_', ' ')}, {row['life_months']} months{rate}. "
            f"Source {row['source_document']} line {row['source_line']}.")


def list_assets(ctx, inp):
    query = select(asset, category.c.name.label("category")).join(category, asset.c.category_id == category.c.id
        ).where(asset.c.company_id == ctx.company_id).order_by(asset.c.number)
    if inp.category:
        query = query.where(asset.c.category_id == find_category(ctx, inp.category)["id"])
    if inp.status:
        query = query.where(asset.c.status == inp.status)
    rows = [asset_data(r, {"name": r["category"]}) for r in ctx.conn.execute(query).mappings()]
    shown = Shown(ctx.currency)
    text = "\n".join(asset_text(shown, r) for r in rows) or "There are no matching assets."
    return Result(text, {"assets": rows}, amounts=shown.amounts)


def get_asset(ctx, inp):
    row = find_asset(ctx, inp.asset)
    cat = by_id(ctx, category, row["category_id"])
    tag = by_id(ctx, m.dimension_value, row["tag_value_id"])
    posting = by_id(ctx, m.posting, row["source_posting_id"])
    data = asset_data(row, cat)
    data["tag"] = dict(kind="Asset", name=tag["name"], value_id=tag["id"], frozen=tag["frozen"])
    data["source_status"] = "reversed" if reversed_source(ctx, posting) else "standing"
    shown = Shown(ctx.currency)
    text = (f"{asset_text(shown, data)} Source is {data['source_status']}.\nTag: Asset: {tag['name']}"
            + (" (frozen)" if tag["frozen"] else ""))
    data.update(history(ctx, row))
    text += "\n" + history_text(shown, row["number"], data)
    return Result(text, data, amounts=shown.amounts)


CONTRACTS = [
    write("add_asset", "Register an asset at the posted cost of a bill, journal or opening line.", AddAsset,
          preview_add, lambda ctx, inp: add_plan(ctx, inp)[2], commit_add),
    write("change_asset", "Change an asset's name, in-use date or depreciation terms.", ChangeAsset,
          preview_change, read_change, commit_change),
    Contract("list_assets", APP, "read", "List assets in number order by category and status.", ListAssets, run=list_assets,
             amounts=("cost", "residual")),
    Contract("get_asset", APP, "read", "Show an asset, its tag and whether its source still stands.", AssetNumber,
             run=get_asset, amounts=("cost", "residual", "amount", "book_value")),
    write("remove_asset", "Remove an asset and release its cost line.", AssetNumber, preview_remove,
          read_remove, commit_remove, "deletion"),
]
