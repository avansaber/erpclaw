"""Shared account helpers: finding, numbering and creating accounts.

Every helper runs on the caller's transaction (`ctx.conn`) and commits
nothing. A caller that takes a number with `next_account_number` names the
company's account numbers in its range in its card's read set, so a second
card that took the same number goes stale and is made again.

`create_account` is the one writer of an account row: every card and service
that adds an account goes through it and its checks, the chart's own, with
the chart's codes and words. Only the books' seed rows, laid at creation, are
inserted without it.
"""
from __future__ import annotations

from sqlalchemy import select

from . import models as m
from .common import Ctx, Refusal, new_id
from .ledger import account_by_number
from .ledger import ROLE_WORDS
from .masters import match_noted

ROOTS = ("asset", "liability", "equity", "income", "expense")

#: Roles many accounts may hold at once: one leaf per card beside 2180; a warehouse's own stock
#: account beside 1300; each bank or cash account (adding one gives it the role); each fixed asset
#: class (the US chart holds three); one clearing account per payment provider (Stripe, PayPal).
#: No lookup asks for just one of them. Every other role has at most one live leaf per company, and
#: setting it on a second account names the account that holds it.
MULTI_ACCOUNT_ROLES = frozenset({"credit_card", "stock", "bank", "cash", "fixed_asset", "provider_clearing"})


def _company_accounts(ctx: Ctx) -> list[dict]:
    """Every account of this company: groups and leaves, live and frozen."""
    return [dict(r) for r in ctx.conn.execute(
        select(m.account).where(m.account.c.company_id == ctx.company_id)).mappings()]


def _label(row: dict) -> str:
    return f"{row['number']} {row['name']}"


def _labels(rows: list[dict], names: list[str] | None = None) -> list[str]:
    """Accounts as "number name", the ones that take postings (a live leaf) first, each part in number order. The
    label can be sent back as it is: `find_account` reads "number name"."""
    chosen = [r for r in rows if names is None or r["name"] in names]
    chosen.sort(key=lambda r: (bool(r["is_group"]) or bool(r["frozen"]), r["number"]))
    return [_label(r) for r in chosen]


def _numbered(ctx: Ctx, rows: list[dict], said: str) -> dict | None:
    """An account named by its number at the start or the end of the words, the other words being words of this
    account's name ("6100 Rent", "Rent (6100)", "5010 Materials"): the account. The number of one account with the
    name of another is a question with both, never one of them by half of what was said. None when no first or
    last word is a number here, or when the rest names no account at all (the plain name match then speaks)."""
    from .masters import _find, _holds, _strict, _same_text

    words = _strict(said)
    if len(words) < 2:
        return None
    by_number = {r["number"].casefold(): r for r in rows}
    hit, crossed = None, None
    for number, rest in ((words[0], words[1:]), (words[-1], words[:-1])):
        row = by_number.get(number)
        if row is None:
            continue
        if _holds(" ".join(rest), row["name"], True):
            hit = hit or row
        elif crossed is None:
            crossed = (row, " ".join(rest))
    if hit is not None:
        shown = said.strip()
        if not _same_text(shown, hit["name"]):
            ctx.extra.setdefault("read_as", []).append(
                {"what": "account", "said": said, "name": hit["name"],
                 "text": f"You said {shown}. In the books: {hit['name']}."})
        return hit
    if crossed is None:
        return None
    row, rest = crossed
    try:
        others = [_find(rows, rest, "account", True)[0]]
    except Refusal as exc:
        if exc.code != "account_ambiguous":
            return None
        # Two accounts fit the name, or only a similar one: the number's account and those are a question.
        others = [r for r in rows if r["name"] in list(exc.options) and r["id"] != row["id"]]
        # The same order in every set of books: the ones that take postings first, each part by number.
        others.sort(key=lambda r: (bool(r["is_group"]) or bool(r["frozen"]), r["number"]))
        if not others:
            return None
    if others[0]["id"] == row["id"]:
        return row
    named = ", ".join(f"{o['name']} is {o['number']}" for o in others)
    raise Refusal(f"{row['number']} is {row['name']}, and {named}. Which one?",
                  "account_ambiguous", options=_labels([row, *others]), field="account",
                  choices=[{"label": l, "ref": l} for l in _labels([row, *others])])


def find_account(ctx: Ctx, said: str) -> dict:
    """The account the owner named: a number finds its account; else a number with the words of its name, at
    the start or the end ("6100 Rent", "Rent (6100)"); else the masters name match over every account (the last
    word may be singular or plural, and a name that is not the account's own leaves a note for the card). The
    number of one account with the name of another is a question with both. An unknown name refuses with
    `account_unknown`, and every refusal offers the accounts as "number name", the ones that take postings
    first."""
    said = said.strip()
    rows = _company_accounts(ctx)
    for row in rows:
        if row["number"] == said:
            return row
    from .masters import _strict

    if not any(_strict(r["name"]) == _strict(said) for r in rows):  # a name that starts with a number stays a name
        found = _numbered(ctx, rows, said)
        if found is not None:
            return found
    try:
        return match_noted(ctx, rows, said, "account", plural=True)
    except Refusal as exc:
        if exc.code not in ("account_unknown", "account_ambiguous"):
            raise
        labels = _labels(rows, None if exc.code == "account_unknown" else list(exc.options))
        data = dict(exc.data)
        if "choices" in data:
            data["choices"] = [{"label": l, "ref": l} for l in labels]
        message = f"I can't find an account called '{said}'." if exc.code == "account_unknown" else exc.message
        raise Refusal(message, exc.code, options=labels, capability=exc.capability, **data) from None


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


def create_account(ctx: Ctx, *, number: str, name: str, root: str, parent: str | None,
                   account_type: str | None, is_group: bool = False, frozen: bool = False,
                   normal_side: str | None = None) -> dict:
    """The one account writer: one account under the group numbered `parent`, or a top account when `parent`
    is None. Returns the new row as a dict.

    Checks in order, with the chart's codes and words: the parent exists (`no_account`), is a group and is not
    frozen (`parent_not_group`, `frozen_account`; a row added frozen may sit under a frozen group, as an
    archived group holds archived accounts); the root is the parent's, or one of the roots at the top
    (`account_root_mismatch`); the number is free (`account_number_used`); the name is free under the parent,
    or among the top accounts (`account_exists`); the role, when one is given, passes `check_role`. A row
    added frozen skips the role's frozen and one-holder rules: the plan of the caller that adds frozen rows
    (the chart file) decides those in its own words.

    The side written is `normal_side` when given, else the role's side from the role catalogue, else the
    root's side, so a role whose side is not its root's (sales returns: income, debit) is written as the
    role needs."""
    prow = account_by_number(ctx, parent) if parent is not None else None
    if prow is not None:
        check_parent(ctx, {**prow, "frozen": False} if frozen else prow)
    if prow is None and root not in ROOTS:
        raise Refusal(f"{root} is not a root: asset, liability, equity, income or expense.",
                      "account_root_mismatch")
    if prow is not None and (root not in ROOTS or root != prow["root_type"]):
        raise Refusal(f"{root} is not the root of {parent}.", "account_root_mismatch")
    check_number_free(ctx, number)
    check_name_free(ctx, prow, name)
    role, side = None, normal_side
    if account_type:
        side = side or _role_side(ctx, account_type.strip(), root)
        role = check_role(ctx, {"id": None, "number": number, "name": name, "root_type": root,
                                "is_group": is_group, "frozen": frozen, "normal_side": side},
                          account_type, planned_frozen=frozen)
    side = side or ("debit" if root in m.DEBIT_ROOTS else "credit")
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(
        id=aid, company_id=ctx.company_id, number=number, name=name, root_type=root, account_type=role,
        is_group=is_group, parent_id=prow["id"] if prow is not None else None, frozen=frozen, normal_side=side))
    return dict(ctx.conn.execute(select(m.account).where(m.account.c.id == aid)).mappings().one())


def _role_side(ctx: Ctx, role: str, root: str) -> str:
    """The normal side of a new account with `role`: the role catalogue's side (its `account_role` row, else
    the side core fixes for the role), else the side of `root`."""
    declared = ctx.conn.execute(select(m.account_role.c.normal_side).where(
        m.account_role.c.name == role)).scalar_one_or_none()
    if declared is not None:
        return declared
    if role in m.ROLE_SIDES:
        return m.ROLE_SIDES[role][1]
    return "debit" if root in m.DEBIT_ROOTS else "credit"


def check_role(ctx: Ctx, account: dict, role: str, *, planned_frozen: bool = False) -> str:
    """The stripped role after the checks; refuses what the books cannot hold.

    `account` is a books row, or a planned row with `id` None and the root its parent gives it. Checks in
    order: the account is a leaf and not frozen; the role is one the books know; the role's root and side fit
    the account (a planned row without a side takes its root's); no other live leaf holds a role only one may
    hold. With `planned_frozen`, a row its caller adds frozen, the frozen and one-holder checks are skipped.
    """
    name = role.strip()
    number, title = account["number"], account["name"]
    if account.get("is_group"):
        raise Refusal(f"{number} {title} is a group account; only a leaf account holds a role.",
                      "group_account")
    if account.get("frozen") and not planned_frozen:
        raise Refusal(f"{number} {title} is frozen.", "frozen_account")
    known = ctx.conn.execute(select(m.account_role).where(
        m.account_role.c.name == name)).mappings().first()
    if known is None:
        names = list(ctx.conn.execute(select(m.account_role.c.name).order_by(
            m.account_role.c.name)).scalars())
        raise Refusal(f"I can't find a role called '{role}'.", "role_unknown",
                      options=names, field="role",
                      choices=[{"label": entry, "ref": entry} for entry in names])
    side = account.get("normal_side")
    if side is None:
        side = "debit" if account["root_type"] in m.DEBIT_ROOTS else "credit"
    if ((known["root_type"] is not None and known["root_type"] != account["root_type"]) or
            (known["normal_side"] is not None and known["normal_side"] != side)):
        article = "an" if known["root_type"][0] in "aeiou" else "a"
        raise Refusal(f"The {_role_words(name)} role needs {article} {known['root_type']}, "
                      f"{known['normal_side']}-normal account; {number} {title} is "
                      f"{account['root_type']}, {side}-normal.", "role_account_mismatch")
    if name not in MULTI_ACCOUNT_ROLES and not planned_frozen:
        query = select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == name,
            m.account.c.is_group.is_(False), m.account.c.frozen.is_(False))
        if account.get("id") is not None:
            query = query.where(m.account.c.id != account["id"])
        other = ctx.conn.execute(query.order_by(m.account.c.number)).mappings().first()
        if other is not None:
            raise Refusal(f"{other['number']} {other['name']} already holds the {_role_words(name)} role, "
                          "and only one account may hold it.", f"several_{name}_accounts")
    return name


def _role_words(role: str) -> str:
    """A role in the owner's words, or its name when it has none."""
    return ROLE_WORDS.get(role, role)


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


def check_name_free(ctx: Ctx, parent: dict | None, name: str, *, other_than: str | None = None) -> None:
    """No other child of the parent, or no other top account when `parent` is None, has the name after
    normalising."""
    want = norm_name(name)
    under = m.account.c.parent_id.is_(None) if parent is None else m.account.c.parent_id == parent["id"]
    for child in ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, under)).mappings():
        if child["id"] != other_than and norm_name(child["name"]) == want:
            if parent is None:
                raise Refusal(f"{name} already exists at the top.", "account_exists")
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


def check_not_in_use(ctx: Ctx, row: dict, *, tables: tuple[str, ...] | None = None) -> None:
    """No setting names the account: a later document that used it would be refused `frozen_account`.
    `tables` asks about the settings of those tables only."""
    for table_name, column, words in SETTINGS:
        if tables is not None and table_name not in tables:
            continue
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
