"""Name tag kinds and tag values by approved card, freeze values, and read tagged ledger lines.

The three changes sit next to `add_customer`: they write the core tables behind the ledger's own validation and post
nothing, so each card carries no date. All matching and set logic comes from `dimensions`; this file holds only inputs,
previews, commits, read sets and finders.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal
from typing import Literal

from pydantic import Field, create_model, field_validator
from sqlalchemy import select

from . import dimensions, document_numbers, models as m
from .accounts import find_account, merged_ids
from .common import Ctx, Refusal, audit, new_id, now
from .contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from .masters import normalise_name
from .setup import books_start
from .money import quantize



def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed dimension card by its operation key, from its outcome row (its rows carry no key)."""
    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


def _resolve_kind(ctx: Ctx, said: str) -> dict:
    """The kind `dimensions` matches, with the field set so its choices carry what to send."""
    try:
        return dimensions.find_kind(ctx, said)
    except Refusal as refusal:
        refusal.data["field"] = "kind"
        raise


def _resolve_value(ctx: Ctx, kind: dict, said: str) -> dict:
    """The value `dimensions` matches (frozen values resolve, so reads and the freeze card find them)."""
    try:
        return dimensions.find_value(ctx, kind, said)
    except Refusal as refusal:
        refusal.data["field"] = "value"
        raise


# --- add_dimension_kind --------------------------------------------------------------------------------------------

# A short code for sorting and display: a letter or digit first, then letters, digits, dots and dashes. The database
# holds the same rule (`ck_dimension_type_code`, `ck_dimension_value_code`); the code is stored as typed.
CODE_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
CODE_BAD_SHAPE = "A code holds letters, digits, dots and dashes, and starts with a letter or digit."


def _blank_code_none(v):
    """A blank code counts as none."""
    if isinstance(v, str) and not v.strip():
        return None
    return v


def _check_code_shape(code: str) -> None:
    if CODE_SHAPE.fullmatch(code) is None:
        raise Refusal(CODE_BAD_SHAPE, "code_bad_shape")


class AddDimensionKind(Input):
    name: str = Field(min_length=1, max_length=40, description="The tag kind to name, e.g. Department.")
    code: str | None = Field(default=None, max_length=10,
                             description="A short code for sorting and display, e.g. DEPT. Leave empty for none.")

    @field_validator("code", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return _blank_code_none(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Naming a tag kind posts nothing, so it takes no date."""
        return True


def _check_kind_free(ctx: Ctx, name: str) -> None:
    """Refuse when any kind of this company holds the raw name or one that normalises alike: tag names are typed
    from speech, and near-duplicate kinds would poison every lookup."""
    want = normalise_name(name)
    rows = ctx.conn.execute(select(m.dimension_type).where(
        m.dimension_type.c.company_id == ctx.company_id)).mappings()
    for row in rows:
        if row["name"] == name or normalise_name(row["name"]) == want:
            raise Refusal(f"There is already a tag kind called '{name}'.", "dimension_kind_exists")


def _check_kind_code_free(ctx: Ctx, code: str) -> None:
    """Refuse when another kind of this company already holds the code, as typed."""
    row = ctx.conn.execute(select(m.dimension_type).where(
        m.dimension_type.c.company_id == ctx.company_id,
        m.dimension_type.c.code == code)).mappings().first()
    if row is not None:
        raise Refusal(f"{code} is already used by the tag kind {row['name']}.", "code_used")


def _check_kind(ctx: Ctx, name: str, code: str | None) -> None:
    _check_kind_free(ctx, name)
    if code is not None:
        _check_code_shape(code)
        _check_kind_code_free(ctx, code)


def preview_add_dimension_kind(ctx: Ctx, inp: AddDimensionKind) -> Preview:
    from .core_contracts import NOTHING_POSTED

    _check_kind(ctx, inp.name, inp.code)
    sh = Shown(ctx.currency)
    sh.title("Name a tag kind")
    sh.line("Kind", inp.name)
    if inp.code is not None:
        sh.line("Code", inp.code)
    sh.line("Next", "Name its values next with add_dimension_value.")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(inp.name, inp.code))


def commit_add_dimension_kind(ctx: Ctx, inp: AddDimensionKind, key: str) -> Result:
    _write_tag(ctx, inp.name, inp.code)
    if inp.code is not None:
        return Result(f"Named the tag kind {inp.name} (code {inp.code}).",
                      {"name": inp.name, "code": inp.code})
    return Result(f"Named the tag kind {inp.name}.", {"name": inp.name, "code": None})


def read_set_add_dimension_kind(ctx: Ctx, inp: AddDimensionKind) -> list[tuple[str, str]]:
    return [("company", ctx.company_id)]


ADD_DIMENSION_KIND = WriteContract(
    "add_dimension_kind", "core", "write",
    "Name a tag kind such as Department for tagging ledger lines. "
    "Naming posts nothing.",
    AddDimensionKind, preview=preview_add_dimension_kind, commit=commit_add_dimension_kind,
    find_by_operation_key=_committed, read_set=read_set_add_dimension_kind,
    plain="name tag kinds", planned_name="naming a tag kind", moves_money=False,
    no_date_reason={"en": "Naming a tag kind posts nothing."}, policy_class="routine")


# --- add_dimension_value -------------------------------------------------------------------------------------------


class AddDimensionValue(Input):
    kind: str = Field(min_length=1, max_length=200, description="The tag kind name, e.g. Department.")
    name: str = Field(min_length=1, max_length=40, description="The tag value to name, e.g. Sales.")
    code: str | None = Field(default=None, max_length=10,
                             description="A short code for sorting and display, e.g. D02. Leave empty for none.")

    @field_validator("code", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return _blank_code_none(v)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Naming a tag value posts nothing, so it takes no date."""
        return True


def _check_value_free(ctx: Ctx, kind: dict, name: str) -> None:
    """Refuse when the kind holds the raw name or one that normalises alike."""
    want = normalise_name(name)
    rows = ctx.conn.execute(select(m.dimension_value).where(
        m.dimension_value.c.company_id == ctx.company_id,
        m.dimension_value.c.type_id == kind["id"])).mappings()
    for row in rows:
        if row["name"] == name or normalise_name(row["name"]) == want:
            raise Refusal(f"There is already a '{kind['name']}' tag called '{name}'.", "dimension_value_exists")


def _check_value_code_free(ctx: Ctx, kind: dict, code: str) -> None:
    """Refuse when another value of this kind already holds the code, as typed."""
    row = ctx.conn.execute(select(m.dimension_value).where(
        m.dimension_value.c.company_id == ctx.company_id,
        m.dimension_value.c.type_id == kind["id"],
        m.dimension_value.c.code == code)).mappings().first()
    if row is not None:
        raise Refusal(f"{code} is already used in {kind['name']}.", "code_used")


def _check_value(ctx: Ctx, kind: dict | None, name: str, code: str | None) -> None:
    """A new kind has no names or codes in use yet."""
    if kind is not None:
        _check_value_free(ctx, kind, name)
    if code is not None:
        _check_code_shape(code)
        if kind is not None:
            _check_value_code_free(ctx, kind, code)


def _write_tag(ctx: Ctx, name: str, code: str | None, *, kind: dict | None = None,
               caller: str | None = None) -> str:
    """Write a kind, or a value of the given kind, and record who requested it."""
    fields = {"name": name, "code": code}
    detail = fields.copy()
    if kind is None:
        _check_kind(ctx, name, code)
        table, action = m.dimension_type, "add_dimension_kind"
    else:
        _check_value(ctx, kind, name, code)
        table, action = m.dimension_value, "add_dimension_value"
        fields.update(type_id=kind["id"], frozen=False)
        detail["kind"] = kind["name"]
    if caller is not None:
        detail["caller"] = caller
    row_id = new_id()
    ctx.conn.execute(table.insert().values(id=row_id, company_id=ctx.company_id, created_at=now(), **fields))
    audit(ctx, action, table.name, row_id, detail=detail)
    return row_id


def preview_add_dimension_value(ctx: Ctx, inp: AddDimensionValue) -> Preview:
    from .core_contracts import NOTHING_POSTED

    kind = _resolve_kind(ctx, inp.kind)
    _check_value(ctx, kind, inp.name, inp.code)
    sh = Shown(ctx.currency)
    sh.title("Name a tag value")
    sh.line("Kind", kind["name"])
    sh.line("Value", inp.name)
    if inp.code is not None:
        sh.line("Code", inp.code)
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(kind["id"], inp.name, inp.code))


def commit_add_dimension_value(ctx: Ctx, inp: AddDimensionValue, key: str) -> Result:
    kind = _resolve_kind(ctx, inp.kind)
    _write_tag(ctx, inp.name, inp.code, kind=kind)
    if inp.code is not None:
        return Result(f"Named the {kind['name']} tag {inp.name} (code {inp.code}).",
                      {"kind": kind["name"], "name": inp.name, "code": inp.code})
    return Result(f"Named the {kind['name']} tag {inp.name}.",
                  {"kind": kind["name"], "name": inp.name, "code": None})


def read_set_add_dimension_value(ctx: Ctx, inp: AddDimensionValue) -> list[tuple[str, str]]:
    return [("company", ctx.company_id), ("dimension_type", _resolve_kind(ctx, inp.kind)["id"])]


ADD_DIMENSION_VALUE = WriteContract(
    "add_dimension_value", "core", "write",
    "Name a tag value such as Sales inside a tag kind. "
    "Naming posts nothing.",
    AddDimensionValue, preview=preview_add_dimension_value, commit=commit_add_dimension_value,
    find_by_operation_key=_committed, read_set=read_set_add_dimension_value,
    plain="name tag values", planned_name="naming a tag value", moves_money=False,
    no_date_reason={"en": "Naming a tag value posts nothing."}, policy_class="routine")


# --- freeze_dimension_value ----------------------------------------------------------------------------------------


class FreezeDimensionValue(Input):
    kind: str = Field(min_length=1, max_length=200, description="The tag kind name, e.g. Department.")
    value: str = Field(min_length=1, max_length=200, description="The tag value to freeze or unfreeze, e.g. Ops.")
    frozen: bool = Field(default=True, description="True freezes the tag; false unfreezes it.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Freezing a tag value posts nothing, so it takes no date."""
        return True


def preview_freeze_dimension_value(ctx: Ctx, inp: FreezeDimensionValue) -> Preview:
    from .core_contracts import NOTHING_POSTED

    kind = _resolve_kind(ctx, inp.kind)
    value = _resolve_value(ctx, kind, inp.value)
    sh = Shown(ctx.currency)
    sh.title("Unfreeze a tag value" if not inp.frozen else "Freeze a tag value")
    sh.line("Kind", kind["name"])
    sh.line("Value", value["name"])
    sh.line("Frozen", "no" if not inp.frozen else "yes")
    sh.line("Note", "Old postings keep their tags; only new postings are refused.")
    sh.book(NOTHING_POSTED)
    return Preview(sh.card(), state_token(value["id"], inp.frozen, value["frozen"]))


def commit_freeze_dimension_value(ctx: Ctx, inp: FreezeDimensionValue, key: str) -> Result:
    kind = _resolve_kind(ctx, inp.kind)
    value = _resolve_value(ctx, kind, inp.value)
    ctx.conn.execute(m.dimension_value.update().where(m.dimension_value.c.id == value["id"]).values(frozen=inp.frozen))
    audit(ctx, "freeze_dimension_value", "dimension_value", value["id"],
          detail={"from": value["frozen"], "to": inp.frozen})
    if inp.frozen:
        return Result(f"Froze the {kind['name']} tag {value['name']}. Old postings keep their tags.",
                      {"kind": kind["name"], "value": value["name"], "frozen": True})
    return Result(f"Unfroze the {kind['name']} tag {value['name']}. New postings can use it again.",
                  {"kind": kind["name"], "value": value["name"], "frozen": False})


def read_set_freeze_dimension_value(ctx: Ctx, inp: FreezeDimensionValue) -> list[tuple[str, str]]:
    kind = _resolve_kind(ctx, inp.kind)
    return [("company", ctx.company_id), ("dimension_value", _resolve_value(ctx, kind, inp.value)["id"])]


FREEZE_DIMENSION_VALUE = WriteContract(
    "freeze_dimension_value", "core", "write",
    "Freeze a tag value so no new posting can use it, or unfreeze it again. Old postings keep their tags. "
    "Freezing posts nothing.",
    FreezeDimensionValue, preview=preview_freeze_dimension_value, commit=commit_freeze_dimension_value,
    find_by_operation_key=_committed, read_set=read_set_freeze_dimension_value,
    plain="freeze tag values", planned_name="freezing a tag value", moves_money=False,
    no_date_reason={"en": "Freezing a tag value posts nothing."}, policy_class="ask")


# --- list_dimensions -----------------------------------------------------------------------------------------------


class ListDimensions(Input):
    kind: str | None = Field(default=None, min_length=1, max_length=200,
                             description="One tag kind to list; leave empty for every kind.")


def _coded_first(rows):
    """Coded rows first, sorted by code as typed; rows without a code follow in creation order."""
    return sorted(rows, key=lambda r: (r["code"] is None, r["code"] or "", r["created_at"], r["id"]))


def _shown(name: str, code: str | None) -> str:
    """A kind or value for the list text: "D02 Ops" with a code, "Ops" without."""
    return f"{code} {name}" if code else name


def run_list_dimensions(ctx: Ctx, inp: ListDimensions) -> Result:
    if inp.kind is not None:
        kinds = [_resolve_kind(ctx, inp.kind)]
    else:
        kinds = _coded_first(ctx.conn.execute(select(m.dimension_type).where(
            m.dimension_type.c.company_id == ctx.company_id)).mappings().all())
    out = []
    lines = [f"Tag kinds: {len(kinds)}."]
    for kind in kinds:
        values = _coded_first(ctx.conn.execute(select(m.dimension_value).where(
            m.dimension_value.c.company_id == ctx.company_id,
            m.dimension_value.c.type_id == kind["id"])).mappings().all())
        out.append({"name": kind["name"], "code": kind["code"],
                    "values": [{"name": v["name"], "code": v["code"], "frozen": v["frozen"]} for v in values]})
        shown = ", ".join(f"{_shown(v['name'], v['code'])} (frozen)" if v["frozen"]
                          else _shown(v["name"], v["code"]) for v in values)
        lines.append(f"  {_shown(kind['name'], kind['code'])}: {shown if shown else 'no values yet'}")
    return Result("\n".join(lines), {"kinds": out})


LIST_DIMENSIONS = Contract(
    "list_dimensions", "core", "read",
    "List the tag kinds and their values, with frozen flags. Name one kind to list that kind alone.",
    ListDimensions, run=run_list_dimensions,
    plain="list tags", planned_name="listing tags")


# --- list_tagged_lines ---------------------------------------------------------------------------------------------


# `from` is a Python keyword, so the model is built with `create_model`: the tool field is literally `from`
# (no alias: the schema guard requires every model field name to be an offered property).
ListTaggedLines = create_model(
    "ListTaggedLines", __base__=Input, **{
        "kind": (str | None, Field(default=None, min_length=1, max_length=200,
                                    description="Only lines tagged with this kind. Leave this out unless the person names it; the books use every kind.")),
        "value": (str | None, Field(default=None, min_length=1, max_length=200,
                                     description="Only lines tagged with this value; needs kind.")),
        "account": (str | None, Field(default=None, min_length=1, max_length=200,
                                       description="Only lines on this account number or name; leave empty for every "
                                                   "account.")),
        "from": (dt.date | None, Field(default=None,
                                        description="Only postings dated on or after this date, YYYY-MM-DD.")),
        "to": (dt.date | None, Field(default=None,
                                      description="Only postings dated on or before this date, YYYY-MM-DD.")),
        "group_by": (Literal["kind"] | None, Field(
            default=None,
            description="kind groups the answer by tag value; leave empty for one line per ledger line.")),
    })


def run_list_tagged_lines(ctx: Ctx, inp: ListTaggedLines) -> Result:
    if inp.value is not None and inp.kind is None:
        raise Refusal("Name the tag kind too.", "dimension_kind_missing", field="kind")
    kind = _resolve_kind(ctx, inp.kind) if inp.kind is not None else None
    value = _resolve_value(ctx, kind, inp.value) if inp.value is not None else None
    account = None
    if inp.account is not None:
        try:
            account = find_account(ctx, inp.account)
        except Refusal as refusal:
            refusal.data["field"] = "account"
            raise
    le, p, a, ds = m.ledger_entry, m.posting, m.account, m.dimension_set
    q = (select(le.c.line_no, le.c.functional_debit, le.c.functional_credit, ds.c.content,
               p.c.posting_date, p.c.seq, p.c.voucher_type, p.c.voucher_id, a.c.number, a.c.name, a.c.root_type)
         .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
         .join(ds, (ds.c.id == le.c.dimension_set_id) & (ds.c.company_id == ctx.company_id))
         .where(le.c.company_id == ctx.company_id, p.c.company_id == ctx.company_id)
         .order_by(p.c.posting_date, p.c.seq, le.c.line_no))
    if account is not None:  # the account and every account merged into it
        q = q.where(le.c.account_id.in_(merged_ids(ctx, account["id"])))
    if getattr(inp, "from") is not None:
        q = q.where(p.c.posting_date >= getattr(inp, "from"))
    if inp.to is not None:
        q = q.where(p.c.posting_date <= inp.to)
    rows = ctx.conn.execute(q).mappings().all()
    # The tag filter runs on the stored content ({kind name: value id}): the names resolved above, so what is left is
    # exact matching, never name matching.
    kept = []
    for row in rows:
        content = json.loads(row["content"])
        if kind is not None and content.get(kind["name"]) is None:
            continue
        if value is not None and content.get(kind["name"]) != value["id"]:
            continue
        kept.append((row, content))
    want = {vid for _, content in kept for vid in content.values()}
    names: dict[str, str] = {}
    if want:
        names = dict(ctx.conn.execute(select(m.dimension_value.c.id, m.dimension_value.c.name).where(
            m.dimension_value.c.company_id == ctx.company_id, m.dimension_value.c.id.in_(want))).all())
    # A document shows its number, never the internal id it posts under; a voucher with no number keeps its id.
    numbers = document_numbers.numbers_for(
        ctx, "core", {(row["voucher_type"], row["voucher_id"]) for row, _ in kept if row["voucher_id"]})
    lines = []
    for row, content in kept:
        tags = {name: names[vid] for name, vid in content.items()}
        shown_voucher = numbers.get((row["voucher_type"], row["voucher_id"])) or row["voucher_id"]
        lines.append({"date": row["posting_date"].isoformat(), "seq": row["seq"],
                      "voucher": shown_voucher or f"posting {row['seq']}", "account": row["number"],
                      "debit": format(row["functional_debit"], "f"), "credit": format(row["functional_credit"], "f"),
                      "tags": dimensions.card_tags(tags)})
    sh = Shown(ctx.currency)
    # Debit less credit over income and cost accounts only; with an account in the question, that account alone.
    # A tagged line on any other account stands on a line of its own, outside the total.
    counted = [(row, content) for row, content in kept
               if account is not None or row["root_type"] in ("income", "expense")]
    others = [row for row, _ in kept if account is None and row["root_type"] not in ("income", "expense")]
    # One tag value, no account and no first day after the start of the books: the equity lines dated on or before
    # the start are the money set aside for the tag before the start. They leave the line of other accounts, and the
    # answer says what is left.
    before = []
    if value is not None and account is None and inp.group_by is None:
        start = books_start(ctx)
        if getattr(inp, "from") is None or getattr(inp, "from") <= start:
            before = [row for row in others if row["root_type"] == "equity" and row["posting_date"] <= start]
            others = [row for row in others if not (row["root_type"] == "equity" and row["posting_date"] <= start)]
    zero = Decimal("0")
    grand_debit = sum((r["functional_debit"] for r, _ in counted), zero)
    grand_credit = sum((r["functional_credit"] for r, _ in counted), zero)
    other_net = sum((r["functional_debit"] - r["functional_credit"] for r in others), zero)

    def other_line() -> list[str]:
        if not others:
            return []
        return [f"  Lines on other accounts: {sh.amount(other_net, 'row', 'other accounts')}, not in the total"]

    def other_data() -> dict:
        return {"other_accounts": {"count": len(others), "net": format(quantize(other_net, ctx.currency), "f")}} \
            if others else {}

    if inp.group_by == "kind":
        groups: dict[tuple[str, str], dict] = {}
        for row, content in counted:
            for name, vid in content.items():
                key = (name, names[vid])
                g = groups.setdefault(key, {"debit": zero, "credit": zero, "costs": zero, "income": zero,
                                            "has_costs": False, "has_income": False})
                g["debit"] += row["functional_debit"]
                g["credit"] += row["functional_credit"]
                if row["root_type"] == "expense":
                    g["costs"] += row["functional_debit"] - row["functional_credit"]
                    g["has_costs"] = True
                elif row["root_type"] == "income":
                    g["income"] += row["functional_credit"] - row["functional_debit"]
                    g["has_income"] = True
        text = [f"Tagged lines: {len(lines)}. By tag value:"]
        data_groups = []
        for (name, label) in groups:  # first appearance in the selected lines, never re-sorted
            g = groups[(name, label)]
            net = g["debit"] - g["credit"]
            data = {"value": label, "debit": format(quantize(g["debit"], ctx.currency), "f"),
                    "credit": format(quantize(g["credit"], ctx.currency), "f"),
                    "net": format(quantize(net, ctx.currency), "f")}
            if g["has_costs"] and g["has_income"]:
                # A tag with costs and income shows both sides and what is left: costs less income.
                text.append(f"  {label}: costs {sh.amount(g['costs'], 'row', f'{label} costs')}, "
                            f"income {sh.amount(g['income'], 'row', f'{label} income')}, "
                            f"difference {sh.amount(net, 'row', label)}")
                data["costs"] = format(quantize(g["costs"], ctx.currency), "f")
                data["income"] = format(quantize(g["income"], ctx.currency), "f")
            else:
                text.append(f"  {label}: {sh.amount(net, 'row', label)}")
            data_groups.append(data)
        text += other_line()
        text.append(f"  Total: {sh.amount(grand_debit - grand_credit, 'value')}, debits less credits")
        return Result("\n".join(text), {"count": len(lines), "groups": data_groups, "lines": lines,
                                        **other_data()},
                      amounts=sh.amounts)
    text = [f"Tagged lines: {len(lines)}."]
    for (row, _), line in zip(kept, lines):
        side = "debit" if row["functional_debit"] > 0 else "credit"
        text.append(f"  {line['date']} {line['voucher']} {row['number']} {row['name']} {side}; tags {line['tags']}")
    text += other_line()
    # A question about one tag (kind and value): a tag with costs and income shows both sides and the difference,
    # by the same rule as the grouped answer.
    sides: dict = {}
    cost_rows = [r for r, _ in counted if r["root_type"] == "expense"]
    income_rows = [r for r, _ in counted if r["root_type"] == "income"]
    if value is not None and (before or cost_rows and income_rows):
        costs = sum((r["functional_debit"] - r["functional_credit"] for r in cost_rows), zero)
        income = sum((r["functional_credit"] - r["functional_debit"] for r in income_rows), zero)
        label = value["name"]
        head = (f"  {label}: costs {sh.amount(costs, 'row', f'{label} costs')}, "
                f"income {sh.amount(income, 'row', f'{label} income')}, ")
        sides = {"costs": format(quantize(costs, ctx.currency), "f"),
                 "income": format(quantize(income, ctx.currency), "f")}
        if before:
            set_aside = sum((r["functional_credit"] - r["functional_debit"] for r in before), zero)
            left = set_aside + income - costs
            text.append(head + f"set aside before the start {sh.amount(set_aside, 'row', f'{label} set aside')}, "
                               f"left {sh.amount(left, 'row', f'{label} left')}")
            sides.update(set_aside=format(quantize(set_aside, ctx.currency), "f"),
                         left=format(quantize(left, ctx.currency), "f"))
        else:
            text.append(head + f"difference {sh.amount(grand_debit - grand_credit, 'row', label)}")
    text.append(f"  Total: {sh.amount(grand_debit - grand_credit, 'value')}, debits less credits")
    return Result("\n".join(text), {"count": len(lines), "lines": lines,
                                    "debit": format(quantize(grand_debit, ctx.currency), "f"),
                                    "credit": format(quantize(grand_credit, ctx.currency), "f"),
                                    "net": format(quantize(grand_debit - grand_credit, ctx.currency), "f"),
                                    **sides, **other_data()},
                  amounts=sh.amounts)


LIST_TAGGED_LINES = Contract(
    "list_tagged_lines", "core", "read",
    "Read the ledger lines that carry tags, filtered by tag kind, tag value, account and dates, grouped by tag "
    "value when asked. The figures are debit less credit over income and cost accounts (all lines of the account "
    "when one is named); tagged lines on other accounts stand on a line of their own. A tag value with costs and "
    "income shows both and the difference. For one tag value with money set aside for it before the start of the "
    "books (equity lines dated on or before the start), and no account and no first day after the start, it shows "
    "costs, income, set aside before the start and what is left. Debit and credit sums ride in the data.",
    ListTaggedLines, run=run_list_tagged_lines, amounts=("value", "row"),
    plain="read tagged lines", planned_name="reading tagged lines")
