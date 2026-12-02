"""Chart plugin: list the chart, add accounts and change an account's role.

Nothing posts. `list_accounts` reads the chart page by page; `add_account`
adds one leaf or group under a group, with a given or picked number;
`change_account` sets one leaf's role.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import accounts
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract

from .roles import _role_words, check_role

PAGE_SIZE = 25

#: Roles many accounts may hold at once: one leaf per card beside 2180; a warehouse's own stock
#: account beside 1300; each bank or cash account (adding one gives it the role); each fixed asset
#: class (the US chart holds three); one clearing account per payment provider (Stripe, PayPal).
#: No lookup asks for just one of them. Every other role has at most one live leaf per company, and
#: setting it on a second account names the account that holds it.
MULTI_ACCOUNT_ROLES = frozenset({"credit_card", "stock", "bank", "cash", "fixed_asset", "provider_clearing"})


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed chart write by its operation key, from its outcome row."""
    out = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if out is None:
        return None
    saved = json.loads(out["result_json"])
    return Result(saved.get("text") or "", saved.get("data") or {})


class ListAccounts(Input):
    group: str | None = Field(
        default=None,
        description="Only accounts under this group number or name; leave empty for the whole chart.")
    page: int = Field(
        default=1, ge=1, le=1000000,
        description="Page number requested by the owner; the first page is 1.")


def _subtree(rows: list[dict], root_id: str) -> list[dict]:
    """The root and all its descendants, by parent links."""
    by_parent: dict[str | None, list[dict]] = {}
    for row in rows:
        by_parent.setdefault(row["parent_id"], []).append(row)
    wanted: set[str] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        if current in wanted:
            continue
        wanted.add(current)
        for child in by_parent.get(current, []):
            stack.append(child["id"])
    return [row for row in rows if row["id"] in wanted]


def _ordered(rows: list[dict], root_id: str | None) -> list[tuple[dict, int]]:
    """Rows in number order, each group followed by its children.

    Children sort by number under their parent; depths count from the
    filter root (or from the top groups for the whole chart).
    """
    children: dict[str | None, list[dict]] = {}
    for row in rows:
        children.setdefault(row["parent_id"], []).append(row)
    for group in children.values():
        group.sort(key=lambda r: r["number"])
    ordered: list[tuple[dict, int]] = []

    def visit(row: dict, depth: int) -> None:
        ordered.append((row, depth))
        for child in children.get(row["id"], []):
            visit(child, depth + 1)

    if root_id is not None:
        root = next(row for row in rows if row["id"] == root_id)
        visit(root, 0)
        return ordered
    for top in children.get(None, []):
        visit(top, 0)
    seen = {row["id"] for row, _ in ordered}
    for row in sorted((r for r in rows if r["id"] not in seen), key=lambda r: r["number"]):
        if row["id"] not in seen:
            visit(row, 0)
            seen.update(r["id"] for r, _ in ordered)
    return ordered


def run_list_accounts(ctx: Ctx, inp: ListAccounts) -> Result:
    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    root_id: str | None = None
    if inp.group is not None and inp.group.strip() != "":
        group = accounts.find_account(ctx, inp.group)
        rows = _subtree(rows, group["id"])
        root_id = group["id"]
    ordered = _ordered(rows, root_id)
    count = len(ordered)
    page_rows = ordered[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]
    if count == 0:
        text = "There are no accounts yet."
    elif not page_rows:
        text = f"Accounts, page {inp.page}.\nThere are no accounts on this page."
    else:
        lines = [f"Accounts, page {inp.page}."]
        for row, depth in page_rows:
            line = f"{'  ' * depth}{row['number']} {row['name']}"
            if row["frozen"]:
                line += " (frozen)"
            lines.append(line)
        text = "\n".join(lines)
    return Result(text, {"count": count, "page": inp.page})


class AddAccount(Input):
    name: str = Field(
        min_length=1, max_length=200,
        description="The account name exactly as the owner said it.")
    parent: str = Field(
        min_length=1, max_length=200,
        description="The parent group number or name, e.g. 6000 Expenses.")
    number: str | None = Field(
        default=None, max_length=20,
        description="The account number, only if the owner said one.")
    is_group: bool = Field(
        default=False,
        description="True only if the owner asked for a group or heading.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an account posts nothing, so it takes no date."""
        return True


def _norm_name(value: str) -> str:
    """Lower-case and single-space: the only normalising a name check uses."""
    return " ".join(value.lower().split())


def _add_account_plan(ctx: Ctx, inp: AddAccount) -> tuple[str, dict, str, str, str, bool]:
    """The resolved number, parent row, root, side, name and group flag.

    Checks in order: parent resolves, is a group, is not frozen; the
    number is free (or the first free in the parent range); the name is
    new among the parent's children after normalising.
    """
    parent = accounts.find_account(ctx, inp.parent)
    if not parent["is_group"]:
        raise Refusal(f"{parent['number']} {parent['name']} is not a group; pick a group.",
                      "parent_not_group")
    if parent["frozen"]:
        raise Refusal(f"{parent['number']} {parent['name']} is frozen.", "frozen_account")
    if inp.number is not None and inp.number.strip() != "":
        number = inp.number.strip()
        held = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.number == number)).mappings().first()
        if held is not None:
            raise Refusal(f"Account number {number} is already used by {held['name']}.",
                          "account_number_used")
    else:
        parent_number = parent["number"]
        try:
            base = int(parent_number)
        except ValueError:
            raise Refusal(f"{parent_number} has no free account number.",
                          "account_number_full") from None
        if parent_number.endswith("000"):
            number = accounts.next_account_number(ctx, base + 10, base + 990)
        else:
            number = accounts.next_account_number(ctx, base + 1, base + 9, step=1)
    name = inp.name.strip()
    want = _norm_name(name)
    children = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.parent_id == parent["id"])).mappings().all()
    for child in children:
        if _norm_name(child["name"]) == want:
            raise Refusal(f"{name} already exists under {parent['number']} {parent['name']}.",
                          "account_exists")
    root = parent["root_type"]
    side = "debit" if root in m.DEBIT_ROOTS else "credit"
    return number, parent, root, side, name, inp.is_group


def preview_add_account(ctx: Ctx, inp: AddAccount) -> Preview:
    number, parent, root, side, name, is_group = _add_account_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.line("Account", f"{number} {name}")
    shown.line("Parent", f"{parent['number']} {parent['name']}")
    shown.line("Type", "group" if is_group else "leaf")
    shown.line("Normal side", side)
    shown.book("Nothing is posted.")
    shown.title("Add an account")
    return Preview(shown.card(), _token(number, parent["id"], _norm_name(name), is_group, root))


def read_set_add_account(ctx: Ctx, inp: AddAccount) -> list[tuple[str, str]]:
    """The whole chart: numbers and sibling names decide the outcome."""
    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_add_account(ctx: Ctx, inp: AddAccount, key: str) -> Result:
    number, parent, root, _side, name, is_group = _add_account_plan(ctx, inp)
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(
        id=aid, company_id=ctx.company_id, number=number, name=name, root_type=root,
        account_type=None, is_group=is_group, parent_id=parent["id"], frozen=False))
    detail = {"name": name, "number": number, "parent": parent["number"], "is_group": is_group}
    audit(ctx, "add_account", "account", aid, detail=detail)
    return Result(f"Added {number} {name}.", {"name": name, "number": number})


LIST_ACCOUNTS = Contract(
    "list_accounts", "chart", "read",
    "List the accounts in the chart, page by page.",
    ListAccounts, run=run_list_accounts, amounts=())

ADD_ACCOUNT = WriteContract(
    "add_account", "chart", "write",
    "Add one account under a group.",
    AddAccount, preview=preview_add_account, commit=commit_add_account,
    find_by_operation_key=_committed, read_set=read_set_add_account,
    moves_money=False, no_date_reason={"en": "Adding an account posts nothing."},
    amounts=())


class ChangeAccount(Input):
    """The narrow form sets the role only; later fields (name, number, parent, archived) join as
    optionals beside `role`, and `_change_account_plan` reads each set field the same way."""

    account: str = Field(
        min_length=1, max_length=200,
        description="The account to change, by its number or its name.")
    role: str | None = Field(
        default=None, max_length=40,
        description="The role to set on the account, exactly as named, e.g. suspense.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing an account's role posts nothing, so it takes no date."""
        return True


def _change_account_plan(ctx: Ctx, inp: ChangeAccount) -> tuple[dict, str, str, bool]:
    """The account row, the role, its words, and whether the role differs from the row's.

    Checks in order: the account resolves (its number first, else its name, and a question when
    two match); a role is given; then the role checks of `check_role` (a leaf and not frozen, a
    role the books know, its root and side fit, no other live leaf holds a role only one may hold).
    """
    row = accounts.find_account(ctx, inp.account)
    if inp.role is None:
        raise Refusal("Which role should the account hold?", "change_missing")
    role = check_role(ctx, row, inp.role)
    return row, role, _role_words(role), row["account_type"] != role


def preview_change_account(ctx: Ctx, inp: ChangeAccount) -> Preview:
    row, role, words, changed = _change_account_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.line("Account", f"{row['number']} {row['name']}")
    if changed:
        old = _role_words(row["account_type"]) if row["account_type"] is not None else "none"
        shown.line("Role", f"{old} → {words}")
    else:
        shown.line("Role", f"{words} (no change)")
    shown.book("Nothing is posted.")
    shown.title("Change an account's role")
    return Preview(shown.card(), _token(row["id"], row["account_type"], role))


def read_set_change_account(ctx: Ctx, inp: ChangeAccount) -> list[tuple[str, str]]:
    """The whole chart: the single-holder check reads every account that could hold the role."""
    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_change_account(ctx: Ctx, inp: ChangeAccount, key: str) -> Result:
    row, role, words, changed = _change_account_plan(ctx, inp)
    ctx.conn.execute(m.account.update().where(m.account.c.company_id == ctx.company_id,
                                             m.account.c.id == row["id"]).values(account_type=role))
    audit(ctx, "change_account", "account", row["id"],
          detail={"account_type": {"old": row["account_type"], "new": role}})
    if changed:
        return Result(f"{row['number']} {row['name']} now holds the {words} role.",
                      {"number": row["number"], "name": row["name"], "role": role})
    return Result(f"{row['number']} {row['name']} already holds the {words} role; nothing changed.",
                  {"number": row["number"], "name": row["name"], "role": role})


CHANGE_ACCOUNT = WriteContract(
    "change_account", "chart", "write",
    "Set the role of one account.",
    ChangeAccount, preview=preview_change_account, commit=commit_change_account,
    find_by_operation_key=_committed, read_set=read_set_change_account,
    moves_money=False, no_date_reason={"en": "Changing an account's role posts nothing."},
    amounts=())
