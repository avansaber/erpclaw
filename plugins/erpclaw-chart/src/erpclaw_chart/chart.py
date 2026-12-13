"""Chart plugin: list the chart, add accounts and change an account's role.

Nothing posts. `list_accounts` reads the chart page by page; `add_account`
adds one leaf or group under a group, with a given or picked number;
`change_account` sets one leaf's role, or renames, renumbers, moves or
archives an account; `merge_accounts` points one leaf at a live leaf of the
same root and role, and every old line stays where it is;
`list_account_history` reads an account's recorded changes.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import accounts, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.ledger import ZERO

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
    numbers = {row["id"]: row["number"] for row in ctx.conn.execute(select(m.account.c.id, m.account.c.number).where(
        m.account.c.company_id == ctx.company_id)).mappings()}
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
            if row["merged_into_id"] is not None:
                line += f" (merged into {numbers[row['merged_into_id']]})"
            lines.append(line)
        text = "\n".join(lines)
    return Result(text, {"count": count, "page": inp.page})


class AddAccount(Input):
    name: str = Field(
        min_length=1, max_length=200,
        description="The account name exactly as the owner said it.")
    parent: str = Field(
        min_length=1, max_length=200,
        description="The parent group number or name, e.g. Expenses or 6000.")
    number: str | None = Field(
        default=None, max_length=20,
        description="The account number, only if the owner said one.")
    is_group: bool = Field(
        default=False,
        description="True only if the owner asked for a group or heading.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an account posts nothing, so it takes no date."""
        return True


_norm_name = accounts.norm_name


def _add_account_plan(ctx: Ctx, inp: AddAccount) -> tuple[str, dict, str, str, str, bool]:
    """The resolved number, parent row, root, side, name and group flag.

    Checks in order: parent resolves, is a group, is not frozen; the
    number is free (or the first free in the parent range); the name is
    new among the parent's children after normalising.
    """
    parent = accounts.find_account(ctx, inp.parent)
    accounts.check_parent(ctx, parent)
    if inp.number is not None and inp.number.strip() != "":
        number = inp.number.strip()
        accounts.check_number_free(ctx, number)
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
    accounts.check_name_free(ctx, parent, name)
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
    """A call with `role` only sets the role, as the role card always has; a call with any of `name`, `number`,
    `parent` or `archived` changes those, with the role beside them when it is sent."""

    account: str = Field(
        min_length=1, max_length=200,
        description="The account to change, by its number or its name.")
    role: str | None = Field(
        default=None, max_length=40,
        description="The role to set on the account, exactly as named, e.g. suspense.")
    name: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The new account name, only if the owner renames it.")
    number: str | None = Field(
        default=None, max_length=20,
        description="The new account number, only if the owner renumbers it.")
    parent: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The group to move the account under, by its number or name, only if the owner moves it.")
    archived: bool | None = Field(
        default=None,
        description="True to archive the account (new postings to it are refused), false to bring it back; "
                    "leave empty otherwise.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing an account posts nothing, so it takes no date."""
        return True


MISSING = "Name what changes: the name, the number, the parent, the role, or archived."


def _details_sent(inp: ChangeAccount) -> bool:
    return any(value is not None for value in (inp.name, inp.number, inp.parent, inp.archived))


def _number_of(ctx: Ctx, account_id: str | None) -> dict | None:
    if account_id is None:
        return None
    return dict(ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().one())


def _label(row: dict | None) -> str:
    return "none" if row is None else f"{row['number']} {row['name']}"


def _change_account_plan(ctx: Ctx, inp: ChangeAccount) -> tuple[dict, str, str, bool]:
    """The account row, the role, its words, and whether the role differs from the row's.

    Checks in order: the account resolves (its number first, else its name, and a question when
    two match); something is to change; then the role checks of `check_role` (a leaf and not frozen, a
    role the books know, its root and side fit, no other live leaf holds a role only one may hold).
    """
    row = accounts.find_account(ctx, inp.account)
    if inp.role is None:
        raise Refusal(MISSING, "change_missing")
    role = check_role(ctx, row, inp.role)
    return row, role, _role_words(role), row["account_type"] != role


def _details_plan(ctx: Ctx, inp: ChangeAccount) -> tuple[dict, dict, list[tuple[str, str]], dict]:
    """The account row, the new values by column, the card rows of each change, and the old parent row.

    Checks in order: the account resolves; a frozen account takes only `archived` false (a merged one
    refuses `account_merged`); a new number (fixed, then used); a new parent (a group, not frozen, not
    under itself, the same root, then the name free under it); a new name (free under its parent);
    archived true (fixed number, last live holder of its role, a group with live accounts under it, a
    setting that names it); then the role checks of `check_role`.
    """
    row = accounts.find_account(ctx, inp.account)
    label = f"{row['number']} {row['name']}"
    old_parent = _number_of(ctx, row["parent_id"])
    if row["frozen"]:
        if inp.archived is False and row["merged_into_id"] is not None:
            target = _number_of(ctx, row["merged_into_id"])
            raise Refusal(f"{label} is merged into {_label(target)}; it stays archived.", "account_merged")
        if (inp.archived is not False or inp.role is not None or inp.name is not None or inp.number is not None
                or inp.parent is not None):
            raise Refusal(f"{label} is frozen.", "frozen_account")
    new: dict = {}
    rows: list[tuple[str, str]] = []
    if inp.number is not None and inp.number.strip() not in ("", row["number"]):
        number = inp.number.strip()
        accounts.check_not_fixed(row)
        accounts.check_number_free(ctx, number)
        new["number"] = number
        rows.append(("Number", f"{row['number']} to {number}"))
    parent = old_parent
    if inp.parent is not None:
        found = accounts.find_account(ctx, inp.parent)
        if old_parent is None or found["id"] != old_parent["id"]:
            accounts.check_parent(ctx, found)
            if found["id"] in accounts.subtree_ids(ctx, row["id"]):
                raise Refusal("An account cannot sit under itself or its own child.", "parent_cycle")
            if found["root_type"] != row["root_type"]:
                root = row["root_type"]
                if accounts.holds_postings(ctx, accounts.subtree_ids(ctx, row["id"])):
                    raise Refusal(f"{label} or its children hold postings; it stays under {root}.",
                                  "root_change_with_entries")
                raise Refusal(f"{label} is a{'n' if root[0] in 'aeiou' else ''} {root} account; "
                              f"it stays under a{'n' if root[0] in 'aeiou' else ''} {root} group.", "root_change")
            parent = found
            new["parent_id"] = found["id"]
            rows.append(("Parent", f"{_label(old_parent)} to {_label(found)}"))
    name = row["name"]
    if inp.name is not None and inp.name.strip() != "" and inp.name.strip() != row["name"]:
        name = inp.name.strip()
        new["name"] = name
    if parent is not None and ("parent_id" in new or "name" in new):
        accounts.check_name_free(ctx, parent, name, other_than=row["id"])
    if "name" in new:
        rows.append(("Name", f"{row['name']} to {name}"))
    if inp.archived is True and not row["frozen"]:
        accounts.check_not_fixed(row)
        accounts.check_not_last_of_role(ctx, row)
        accounts.check_group_empty(ctx, row)
        accounts.check_not_in_use(ctx, row)
        new["frozen"] = True
        rows.append(("Archived", "no to yes"))
    elif inp.archived is False and row["frozen"]:
        if row["account_type"] is not None:  # live again, its role keeps the single-holder rule
            check_role(ctx, {**row, "frozen": False}, row["account_type"])
        new["frozen"] = False
        rows.append(("Archived", "yes to no"))
    if inp.role is not None:
        role = check_role(ctx, row, inp.role)
        words = _role_words(role)
        if row["account_type"] != role:
            old = _role_words(row["account_type"]) if row["account_type"] is not None else "none"
            new["account_type"] = role
            rows.append(("Role", f"{old} → {words}"))
        else:
            rows.append(("Role", f"{words} (no change)"))
    return row, new, rows, old_parent


def preview_change_account(ctx: Ctx, inp: ChangeAccount) -> Preview:
    if not _details_sent(inp):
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
    row, new, rows, _old_parent = _details_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.line("Account", f"{row['number']} {row['name']}")
    for label, text in rows:
        shown.line(label, text)
    if new.get("frozen") is True:
        shown.warning(f"New postings to {row['number']} will be refused; old entries stay.")
    shown.book("Nothing is posted.")
    shown.title("Change account")
    before = [row[k] for k in ("number", "name", "parent_id", "frozen", "account_type")]
    return Preview(shown.card(), _token(row["id"], *before, *sorted(f"{k}={v}" for k, v in new.items())))


def read_set_change_account(ctx: Ctx, inp: ChangeAccount) -> list[tuple[str, str]]:
    """The whole chart: the single-holder, number, name and parent checks read every account."""
    return [("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]


def commit_change_account(ctx: Ctx, inp: ChangeAccount, key: str) -> Result:
    if not _details_sent(inp):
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
    row, new, _rows, old_parent = _details_plan(ctx, inp)
    if new:
        final = {column: new.get(column, row[column])
                 for column in ("name", "number", "parent_id", "frozen", "account_type")}
        ctx.conn.execute(m.account.update().where(m.account.c.company_id == ctx.company_id,
                                                 m.account.c.id == row["id"]).values(
            name=final["name"], number=final["number"], parent_id=final["parent_id"], frozen=final["frozen"],
            account_type=final["account_type"]))
    detail = {}
    for column, value in new.items():
        if column == "parent_id":
            detail["parent"] = {"old": old_parent["number"] if old_parent else None,
                                "new": _number_of(ctx, value)["number"]}
        else:
            detail[column] = {"old": row[column], "new": value}
    audit(ctx, "change_account", "account", row["id"], detail=detail)
    saved = _number_of(ctx, row["id"])
    parent = _number_of(ctx, saved["parent_id"])
    return Result(f"Changed {saved['number']} {saved['name']}.",
                  {"number": saved["number"], "name": saved["name"],
                   "parent": parent["number"] if parent else None, "archived": saved["frozen"],
                   "role": saved["account_type"]})


CHANGE_ACCOUNT = WriteContract(
    "change_account", "chart", "write",
    "Change one account: its name, number, parent group, role, or archive it.",
    ChangeAccount, preview=preview_change_account, commit=commit_change_account,
    find_by_operation_key=_committed, read_set=read_set_change_account,
    moves_money=False, no_date_reason={"en": "Changing an account's role posts nothing."},
    amounts=())


class MergeAccounts(Input):
    source: str = Field(
        min_length=1, max_length=200,
        description="The account to merge away, by its number or its name.")
    target: str = Field(
        min_length=1, max_length=200,
        description="The account that counts the source's entries from now on, by its number or its name.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A merge posts nothing, so it takes no date."""
        return True


def _shown_balance(ctx: Ctx, row: dict):
    """Debit less credit over the account and every account merged into it, turned for a credit-normal account."""
    total = sum((ledger.balance(ctx, aid, date.max) for aid in accounts.merged_ids(ctx, row["id"])), ZERO)
    return -total if row["normal_side"] == "credit" else total


def _merge_plan(ctx: Ctx, inp: MergeAccounts) -> tuple[dict, dict]:
    """The source and target rows after the checks, in order: both resolve; not the same account; both
    leaves; the same root; the same role; the target live; the source not merged already; the source's
    number not fixed; the source not the last live holder of its role; no setting names the source."""
    source = accounts.find_account(ctx, inp.source)
    target = accounts.find_account(ctx, inp.target)
    s, t = f"{source['number']} {source['name']}", f"{target['number']} {target['name']}"
    if source["id"] == target["id"]:
        raise Refusal("Source and target are the same account.", "same_account")
    if source["is_group"]:
        raise Refusal(f"{s} is a group account, and only leaf accounts merge: merge each account under it "
                      "instead.", "merge_group")
    if target["is_group"]:
        raise Refusal(f"{t} is a group account, and only leaf accounts merge: to put {s} under it, change "
                      f"{s}'s parent group instead.", "merge_group")
    if source["root_type"] != target["root_type"]:
        raise Refusal(f"{s} is {source['root_type']} and {t} is {target['root_type']}; only same-root accounts "
                      "merge.", "merge_root_mismatch")
    if source["account_type"] != target["account_type"]:
        raise Refusal(f"{s} and {t} hold different roles; only same-role accounts merge.", "merge_role_mismatch")
    if target["frozen"] or target["merged_into_id"] is not None:
        raise Refusal(f"{t} is archived or merged; pick a live account.", "target_not_live")
    if source["merged_into_id"] is not None:
        into = _number_of(ctx, source["merged_into_id"])
        raise Refusal(f"{s} is merged into {_label(into)}; it stays archived.", "account_merged")
    accounts.check_not_fixed(source)
    if not source["frozen"]:
        accounts.check_not_last_of_role(ctx, source)
    accounts.check_not_in_use(ctx, source)
    return source, target


def preview_merge_accounts(ctx: Ctx, inp: MergeAccounts) -> Preview:
    source, target = _merge_plan(ctx, inp)
    s_bal, t_bal = _shown_balance(ctx, source), _shown_balance(ctx, target)
    shown = Shown(ctx.currency)
    shown.line("Source", f"{source['number']} {source['name']}, {shown.amount(s_bal)}")
    shown.line("Target", f"{target['number']} {target['name']}, {shown.amount(t_bal)}")
    shown.line("Result", f"{target['number']} {target['name']} will show {shown.amount(s_bal + t_bal)}")
    shown.warning(f"Old entries keep the name {source['number']} {source['name']}. "
                  f"New postings to {source['number']} will be refused.")
    shown.book("Nothing is posted.")
    shown.title("Merge accounts")
    return Preview(shown.card(), _token(source["id"], target["id"], s_bal, t_bal))


def read_set_merge_accounts(ctx: Ctx, inp: MergeAccounts) -> list[tuple[str, str]]:
    """The whole chart and the company's posting head: a posting before the approval changes the balances
    the card shows, so the card is made again."""
    return ([("company", ctx.company_id)] + [("account", aid) for aid in ctx.conn.execute(
        select(m.account.c.id).where(m.account.c.company_id == ctx.company_id)).scalars()]
        + [("posting_chain_head", ctx.company_id)])


def commit_merge_accounts(ctx: Ctx, inp: MergeAccounts, key: str) -> Result:
    source, target = _merge_plan(ctx, inp)
    ctx.conn.execute(m.account.update().where(m.account.c.company_id == ctx.company_id,
                                             m.account.c.id == source["id"]).values(
        frozen=True, merged_into_id=target["id"]))
    audit(ctx, "merge_accounts", "account", source["id"],
          detail={"merged_into": target["number"], "frozen": {"old": source["frozen"], "new": True}})
    audit(ctx, "merge_accounts", "account", target["id"], detail={"merged_from": source["number"]})
    return Result(f"Merged {source['number']} {source['name']} into {target['number']} {target['name']}.",
                  {"source": source["number"], "target": target["number"]})


MERGE_ACCOUNTS = WriteContract(
    "merge_accounts", "chart", "write",
    "Merge one account into another of the same root and role; old entries stay where they are.",
    MergeAccounts, preview=preview_merge_accounts, commit=commit_merge_accounts,
    find_by_operation_key=_committed, read_set=read_set_merge_accounts,
    moves_money=False, no_date_reason={"en": "A merge posts nothing."},
    amounts=())


class ListAccountHistory(Input):
    account: str = Field(
        min_length=1, max_length=200,
        description="The account whose changes to list, by its number or its name.")
    page: int = Field(
        default=1, ge=1, le=1000000,
        description="Page number requested by the owner; the first page is 1.")


def run_list_account_history(ctx: Ctx, inp: ListAccountHistory) -> Result:
    row = accounts.find_account(ctx, inp.account)
    al = m.audit_log
    where = (al.c.company_id == ctx.company_id, al.c.document_type == "account", al.c.document_id == row["id"])
    count = ctx.conn.execute(select(func.count()).select_from(al).where(*where)).scalar_one()
    found = ctx.conn.execute(select(al).where(*where).order_by(al.c.at.desc(), al.c.id.desc())
                             .offset((inp.page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).mappings().all()
    rows = [{"at": r["at"].isoformat(), "actor": r["actor"], "action": r["action"],
             "detail": json.loads(r["detail"]) if r["detail"] else None} for r in found]
    head = f"Changes to {row['number']} {row['name']}, page {inp.page}."
    if count == 0:
        text = f"{row['number']} {row['name']} has no recorded changes."
    elif not rows:
        text = f"{head}\nThere are no changes on this page."
    else:
        text = "\n".join([head] + [f"{r['at'][:16].replace('T', ' ')} {r['actor']}: {r['action']}"
                                   for r in rows])
    return Result(text, {"account": row["number"], "page": inp.page, "count": count, "rows": rows})


LIST_ACCOUNT_HISTORY = Contract(
    "list_account_history", "chart", "read",
    "List the recorded changes of one account, newest first, page by page.",
    ListAccountHistory, run=run_list_account_history, amounts=())
