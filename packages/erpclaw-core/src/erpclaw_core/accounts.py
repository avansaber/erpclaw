"""Shared account helpers: finding, numbering and creating accounts.

Every helper runs on the caller's transaction (`ctx.conn`) and commits
nothing. A caller that takes a number with `next_account_number` names the
company's account numbers in its range in its card's read set, so a second
card that took the same number goes stale and is made again.
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from .common import Ctx, Refusal, new_id
from .ledger import account_by_number
from .ledger import ROLE_WORDS
from .masters import _match

ROOTS = ("asset", "liability", "equity", "income", "expense")


def _company_accounts(ctx: Ctx) -> list[dict]:
    """Every account of this company: groups and leaves, live and frozen."""
    return [dict(r) for r in ctx.conn.execute(
        select(m.account).where(m.account.c.company_id == ctx.company_id)).mappings()]


def find_account(ctx: Ctx, said: str) -> dict:
    """The account the owner named: its number first, else the masters name
    match over every account, so an unknown name refuses with `account_unknown`
    and the account names as choices."""
    said = said.strip()
    rows = _company_accounts(ctx)
    for row in rows:
        if row["number"] == said:
            return row
    try:
        return _match(rows, said, "account")
    except Refusal as exc:
        if exc.code != "account_unknown":
            raise
        raise Refusal(f"I can't find an account called '{said}'.", exc.code,
                      options=list(exc.options), capability=exc.capability, **exc.data) from None


def next_account_number(ctx: Ctx, low: int, high: int, step: int = 10) -> str:
    """The first free account number from `low` to `high` in steps of `step`;
    a number counts as used when any row of this company holds it, live or
    frozen. A full range, or `low` above `high`, refuses `account_number_full`."""
    used = {row["number"] for row in _company_accounts(ctx)}
    n = low
    while n <= high:
        if str(n) not in used:
            return str(n)
        n += step
    raise Refusal(f"{low}-{high} has no free account number.", "account_number_full")


def create_account(ctx: Ctx, *, number: str, name: str, root: str, parent: str,
                   account_type: str | None) -> dict:
    """One leaf, unfrozen account under `parent`. The side is left out so the
    table default (the root's side) applies. Returns the row as a dict."""
    prow = account_by_number(ctx, parent)
    if root not in ROOTS or root != prow["root_type"]:
        raise Refusal(f"{root} is not the root of {parent}.", "account_root_mismatch")
    held = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == number)).mappings().first()
    if held is not None:
        raise Refusal(f"Account number {number} is already used by {held['name']}.", "account_number_used")
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(id=aid, company_id=ctx.company_id, number=number, name=name,
                                              root_type=root, account_type=account_type, is_group=False,
                                              parent_id=prow["id"], frozen=False))
    return dict(ctx.conn.execute(select(m.account).where(m.account.c.id == aid)).mappings().one())


#: Every account number the code finds or checks by number, with the code that does. An account with one of
#: these numbers keeps its number, is never archived and is never merged into another account
#: (`account_number_fixed`); a rename, a move under another group of its root, and a merge into it are allowed.
#: tests/accounts_chart/test_fixed_number_guard.py fails on a number the code uses that is not here.
FIXED_NUMBERS: dict[str, str] = {
    "1000": "the bank allocation range and the payments setup find the assets group by it",
    "1195": "the payments setup's provider clearing account",
    "1196": "the payments setup's second provider clearing account",
    "1200": "sales, discounts, write-offs and refunds post receivables to it",
    "2000": "tax rates and the US setup find the liabilities group by it",
    "4100": "sales post to it; the profit metric counts it",
    "4120": "discounts post to it; the profit metric counts it",
    "4130": "the profit metric counts sales returns on it",
    "5100": "the profit metric counts the cost of goods sold on it",
    "6000": "the payments setup finds the expenses group by it",
    "6310": "the payments setup's provider fee account",
    "6320": "the payments setup's second provider fee account",
    "6810": "expense lines refuse the realised exchange account by its number",
    "6820": "expense lines refuse the unrealised exchange account by its number",
    "6830": "write-offs post bad debts to it",
    "6900": "expense lines refuse the rounding account by its number",
}

#: The fixed leaves an expense, bill or order line may not use: exchange gains and losses and rounding.
SPECIAL_LEAVES = ("6810", "6820", "6900")

#: The settings that name an account, as (table, column, words): `account_in_use` refuses to archive or merge
#: away the account one of them names. A table of an app that is not loaded is skipped.
SETTINGS = (
    ("stock_warehouse", "account_id", "the stock account of {name}"),
    ("tax_rate", "liability_account_id", "the tax account of {name}"),
    ("bank_account_detail", "account_id", "the account of its bank details"),
    ("bank_rule", "account_id", "the account of the bank rule {name}"),
    ("pay_setting", "clearing_account_id", "the clearing account of the {provider} setup"),
    ("pay_setting", "payout_account_id", "the payout account of the {provider} setup"),
    ("feed_account_map", "bank_account_id", "the account of the bank feed account {name}"),
    ("account_map", "account_id", "the account of the {external_system} account map"),
)


def norm_name(value: str) -> str:
    """Lower-case and single-space: the only normalising a name check uses (in Python, never in SQL)."""
    return " ".join(value.lower().split())


def merged_ids(ctx: Ctx, account_id: str) -> list[str]:
    """The account's id, then the ids of every account merged into it, through the chain (A into B, B into C:
    C's list holds A and B). A reader that reads one account sums its lines over this list."""
    pointers = ctx.conn.execute(select(m.account.c.id, m.account.c.merged_into_id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.merged_into_id.is_not(None))).all()
    sources: dict[str, list[str]] = {}
    for aid, target in pointers:
        sources.setdefault(target, []).append(aid)
    out, stack = [account_id], [account_id]
    while stack:
        for aid in sorted(sources.get(stack.pop(), [])):
            if aid not in out:
                out.append(aid)
                stack.append(aid)
    return out


def check_parent(ctx: Ctx, parent: dict) -> None:
    """A new parent is a group and not frozen (a merged group is frozen)."""
    if not parent["is_group"]:
        raise Refusal(f"{parent['number']} {parent['name']} is not a group; pick a group.", "parent_not_group")
    if parent["frozen"]:
        raise Refusal(f"{parent['number']} {parent['name']} is frozen.", "frozen_account")


def check_number_free(ctx: Ctx, number: str) -> None:
    """No row of this company, live or frozen, holds the number."""
    held = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.number == number)).mappings().first()
    if held is not None:
        raise Refusal(f"Account number {number} is already used by {held['name']}.", "account_number_used")


def check_name_free(ctx: Ctx, parent: dict, name: str, *, other_than: str | None = None) -> None:
    """No other child of the parent has the name after normalising."""
    want = norm_name(name)
    for child in ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.parent_id == parent["id"])).mappings():
        if child["id"] != other_than and norm_name(child["name"]) == want:
            raise Refusal(f"{name} already exists under {parent['number']} {parent['name']}.", "account_exists")


def check_not_fixed(row: dict) -> None:
    """The books find this account by its number: it keeps it, stays live and is not merged away."""
    if row["number"] in FIXED_NUMBERS:
        raise Refusal(f"{row['number']} {row['name']} keeps its number: the books find it by that number.",
                      "account_number_fixed")


def check_not_last_of_role(ctx: Ctx, row: dict) -> None:
    """Another live leaf holds the account's role, so archiving or merging it leaves the role a holder."""
    if row["account_type"] is None or row["is_group"]:
        return
    other = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == row["account_type"],
        m.account.c.is_group.is_(False), m.account.c.frozen.is_(False), m.account.c.id != row["id"])).first()
    if other is None:
        words = ROLE_WORDS.get(row["account_type"], row["account_type"])
        raise Refusal(f"{row['number']} {row['name']} is the only live account with the {words} role; "
                      "it stays live.", "last_role_account")


def check_group_empty(ctx: Ctx, row: dict) -> None:
    """A group archives only when no live account sits under it."""
    if not row["is_group"]:
        return
    live = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.parent_id == row["id"],
        m.account.c.frozen.is_(False))).first()
    if live is not None:
        raise Refusal(f"{row['number']} {row['name']} still holds live accounts; archive them first.",
                      "group_not_empty")


def check_not_in_use(ctx: Ctx, row: dict) -> None:
    """No setting names the account: a later document that used it would be refused `frozen_account`."""
    for table_name, column, words in SETTINGS:
        table = m.metadata.tables.get(table_name)
        if table is None:
            continue
        found = ctx.conn.execute(select(table).where(
            table.c.company_id == ctx.company_id, table.c[column] == row["id"]).limit(1)).mappings().first()
        if found is not None:
            setting = words.format(**{k: found.get(k) for k in ("name", "provider", "external_system")})
            raise Refusal(f"{row['number']} {row['name']} is {setting}. Change that first; nothing was changed.",
                          "account_in_use")


def subtree_ids(ctx: Ctx, account_id: str) -> list[str]:
    """The account and every account under it, by parent links."""
    rows = ctx.conn.execute(select(m.account.c.id, m.account.c.parent_id).where(
        m.account.c.company_id == ctx.company_id)).all()
    children: dict[str, list[str]] = {}
    for aid, parent in rows:
        children.setdefault(parent, []).append(aid)
    out, stack = [], [account_id]
    while stack:
        current = stack.pop()
        if current not in out:
            out.append(current)
            stack.extend(children.get(current, []))
    return out


def holds_postings(ctx: Ctx, account_ids: list[str]) -> bool:
    """Whether any ledger line names one of the accounts."""
    return ctx.conn.execute(select(m.ledger_entry.c.id).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.account_id.in_(account_ids)).limit(1)).first() is not None
