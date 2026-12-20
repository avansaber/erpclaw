"""The provider map cards and read: codes as the provider writes them, to accounts of the books."""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import find_account, norm_name
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.integration import set_system_of_record, system_of_record
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from .. import tables as t

PARTY_ROOTS = ("receivable", "payable")


class MapRow(Input):
    code: str = Field(min_length=1, max_length=40, description="The code as the provider writes it.")
    account: str = Field(description="Account number or name, exactly as the owner said it.")
    net_pay: bool = Field(default=False,
                          description="Mark the one code whose account the provider's "
                                      "bank debit for net pay clears.")


class AddAccountRow(Input):
    number: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=200)
    parent: str = Field(min_length=1, max_length=200)


class SetPayrollMap(Input):
    provider: str = Field(min_length=1, max_length=60,
                          description="The payroll provider's name, exactly as the owner said it.")
    rows: list[MapRow] = Field(min_length=1, max_length=500,
                              description="Each provider code and the account it imports into.")
    add_accounts: list[AddAccountRow] = Field(default_factory=list, max_length=100,
                                              description="Optional accounts to add in the same card.")


def _party(account: dict) -> bool:
    return (account.get("root_type") in PARTY_ROOTS
            or account.get("account_type") in PARTY_ROOTS
            or account.get("type") in PARTY_ROOTS)


def _account_said(ctx: Ctx, said: str, planned: list[dict]) -> dict:
    """The account a card row means: a number first, then a name that only one account has among the books'
    accounts and the card's additions. A name two of them share is refused, never picked."""
    for added in planned:
        if added["number"] == said:
            return _as_account(added)
    books = ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
        m.account.c.company_id == ctx.company_id).order_by(m.account.c.number)).all()
    if any(row.number == said for row in books):
        return find_account(ctx, said)
    want = norm_name(said)
    added_named = [a for a in planned if norm_name(a["name"]) == want]
    numbers = sorted([row.number for row in books if norm_name(row.name) == want]
                     + [a["number"] for a in added_named])
    if len(numbers) > 1:
        raise Refusal(f"More than one account is called {said}: {', '.join(numbers)}. "
                      f"Give the account number.", "account_ambiguous", options=numbers)
    return _as_account(added_named[0]) if added_named else find_account(ctx, said)


def _as_account(added: dict) -> dict:
    """A planned addition in the shape of an account not yet in the books."""
    return {"number": added["number"], "name": added["name"], "id": None, "is_group": False,
            "frozen": False, "root_type": added["parent"]["root_type"]}


def _planned_additions(ctx: Ctx, additions: list[AddAccountRow]) -> list[dict]:
    """The accounts this card would add, checked as the chart insert checks them (without writing)."""
    planned = []
    seen: set[str] = set()
    for row in additions:
        number = row.number.strip()
        if number in seen:
            raise Refusal(f"Account number {number} appears twice.", "chart_duplicate", field="add_accounts")
        seen.add(number)
        parent = _account_said(ctx, row.parent.strip(), [])
        if not parent["is_group"]:
            raise Refusal(f"{parent['number']} {parent['name']} is not a group; pick a group.",
                          "parent_not_group", field="add_accounts")
        if parent["frozen"]:
            raise Refusal(f"{parent['number']} {parent['name']} is frozen.", "frozen_account",
                          field="add_accounts")
        taken = ctx.conn.execute(select(m.account.c.name).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == number)).scalar()
        if taken is not None:
            raise Refusal(f"Account number {number} is already used by {taken}.",
                          "account_number_used", field="add_accounts")
        name = row.name.strip()
        want = norm_name(name)
        under_parent = ctx.conn.execute(select(m.account.c.name).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.parent_id == parent["id"])).scalars().all()
        if want in {norm_name(existing) for existing in under_parent} or any(
                done["parent"]["id"] == parent["id"] and norm_name(done["name"]) == want
                for done in planned):
            raise Refusal(f"{name} already exists under {parent['number']} {parent['name']}.",
                          "account_exists", field="add_accounts")
        planned.append({"number": number, "name": name, "parent": parent})
    return planned


def _resolve_rows(ctx: Ctx, inp: SetPayrollMap, planned: list[dict]) -> list[tuple[str, dict]]:
    """Each code with its account, an existing one or a planned addition. Party and group targets refuse."""
    if sum(1 for row in inp.rows if row.net_pay) > 1:
        raise Refusal("Only one code can be marked as net pay in a map.", "pay_net_pay_twice",
                      field="rows")
    out = []
    seen: set[str] = set()
    for row in inp.rows:
        code = row.code.strip()
        if code in seen:
            raise Refusal(f"Code {code} is in the map twice.", "pay_code_twice", field="rows")
        seen.add(code)
        account = _account_said(ctx, row.account.strip(), planned)
        number, name = account["number"], account["name"]
        if account["is_group"]:
            raise Refusal(f"{number} {name} is a group; map the code to one of the accounts under it.",
                          "pay_group_account", field="rows")
        if account["frozen"]:
            raise Refusal(f"{number} {name} is frozen.", "frozen_account", field="rows")
        if _party(account):
            raise Refusal(f"{number} {name} holds what customers or suppliers owe; "
                          f"map the code to another account.", "pay_party_account", field="rows")
        if row.net_pay and account.get("root_type") != "liability":
            raise Refusal(f"{number} {name} is not a liability; mark the net pay code to the "
                          f"clearing liability.", "pay_net_pay_account", field="rows")
        out.append((code, {**account, "planned": account["id"] is None,
                           "is_net_pay": bool(row.net_pay)}))
    return out


def _current_version(ctx: Ctx, provider: str) -> int:
    current = ctx.conn.execute(select(t.pay_map.c.version).where(
        t.pay_map.c.company_id == ctx.company_id, t.pay_map.c.provider == provider)
        .order_by(t.pay_map.c.version.desc())).scalars().first()
    return (current or 0) + 1


def preview_map(ctx: Ctx, inp: SetPayrollMap) -> Preview:
    planned = _planned_additions(ctx, inp.add_accounts)
    resolved = _resolve_rows(ctx, inp, planned)
    version = _current_version(ctx, inp.provider)
    shown = Shown(ctx.currency)
    shown.title("Set the payroll map")
    shown.line("Provider", inp.provider)
    shown.line("Version", str(version))
    for code, account in resolved:
        marking = ", the net pay account" if account.get("is_net_pay") else ""
        shown.line(code, f"imports into {account['number']} {account['name']}{marking}")
    for added in planned:
        shown.line("Add account", f"{added['number']} {added['name']} under "
                                  f"{added['parent']['number']} {added['parent']['name']}")
    if version == 1:  # a provider's first map records it as the system of record for payroll
        _mode, before = system_of_record(ctx, "payroll")
        instead = f", in place of {before}" if before and before != inp.provider else ""
        shown.line("Payroll records", f"{inp.provider} becomes the payroll system of record{instead}")
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(inp.provider, version,
                                             *[c for c, _ in resolved],
                                             *[a["number"] for _, a in resolved],
                                             *[c for c, a in resolved if a.get("is_net_pay")]))


def read_set_map(ctx: Ctx, inp: SetPayrollMap) -> list[tuple[str, str]]:
    planned = _planned_additions(ctx, inp.add_accounts)
    resolved = _resolve_rows(ctx, inp, planned)
    rows = [("company", ctx.company_id)]
    rows += [("account", a["id"]) for _, a in resolved if a["id"] is not None]
    rows += [("account", a["parent"]["id"]) for a in planned]
    rows += [("pay_map", str(r[0])) for r in ctx.conn.execute(select(t.pay_map.c.id).where(
        t.pay_map.c.company_id == ctx.company_id, t.pay_map.c.provider == inp.provider)).all()]
    return rows


def commit_map(ctx: Ctx, inp: SetPayrollMap, key: str) -> Result:
    # Resolve before the additions are written, as the card did: each row and each parent then means the
    # account the card showed, and the numbers carry that to the books.
    planned = _planned_additions(ctx, inp.add_accounts)
    resolved = _resolve_rows(ctx, inp, planned)
    if planned:
        call_service(ctx, "payroll_import", "chart.insert_accounts",
                     {"rows": [{"number": a["number"], "name": a["name"], "parent": a["parent"]["number"]}
                               for a in planned]})
    version = _current_version(ctx, inp.provider)
    map_id = new_id()
    ctx.conn.execute(t.pay_map.insert().values(
        id=map_id, company_id=ctx.company_id, provider=inp.provider, version=version,
        approved_on=ctx.today, approved_by=ctx.actor, operation_key=key, created_at=now()))
    rows = []
    for code, account in resolved:
        found = account if account["id"] is not None else find_account(ctx, account["number"])
        ctx.conn.execute(t.pay_map_line.insert().values(
            id=new_id(), company_id=ctx.company_id, map_id=map_id, code=code,
            account_id=found["id"], is_net_pay=bool(account.get("is_net_pay"))))
        rows.append({"code": code, "account": found["number"], "name": found["name"],
                     "net_pay": bool(account.get("is_net_pay"))})
    if version == 1:
        set_system_of_record(ctx, "payroll", "external", inp.provider)
    audit(ctx, "set_payroll_map", "pay_map", map_id,
          detail={"provider": inp.provider, "version": version})
    text = (f"Saved map version {version} for {inp.provider}: "
            + "; ".join(f"{r['code']} into {r['account']} {r['name']}"
                        + (", the net pay account" if r["net_pay"] else "") for r in rows) + ".")
    return Result(text, {"provider": inp.provider, "version": version, "rows": rows})


class ListPayrollMap(Input):
    provider: str = Field(min_length=1, max_length=60)
    version: int | None = Field(default=None)


def _map_row(ctx: Ctx, provider: str, version: int | None) -> dict:
    query = select(t.pay_map).where(t.pay_map.c.company_id == ctx.company_id,
                                     t.pay_map.c.provider == provider)
    if version is not None:
        query = query.where(t.pay_map.c.version == version)
    row = ctx.conn.execute(query.order_by(t.pay_map.c.version.desc())).mappings().first()
    if row is None:
        raise Refusal(f"There is no map for {provider}.", "pay_unknown_map", field="provider")
    return dict(row)


def run_list_map(ctx: Ctx, inp: ListPayrollMap) -> Result:
    version_row = _map_row(ctx, inp.provider, inp.version)
    rows = [dict(r) for r in ctx.conn.execute(
        select(t.pay_map_line.c.code, t.pay_map_line.c.is_net_pay,
               m.account.c.number, m.account.c.name)
        .join(m.account, m.account.c.id == t.pay_map_line.c.account_id)
        .where(t.pay_map_line.c.company_id == ctx.company_id,
               t.pay_map_line.c.map_id == version_row["id"])
        .order_by(t.pay_map_line.c.code)).mappings()]
    data_rows = [{"code": r["code"], "account": r["number"], "name": r["name"],
                  "net_pay": bool(r["is_net_pay"])} for r in rows]
    lines = [f"Map for {inp.provider}, version {version_row['version']}, approved "
             f"{version_row['approved_on'].isoformat()} by {version_row['approved_by']}."]
    lines += [f"{r['code']} imports into {r['account']} {r['name']}"
              + (", the net pay account" if r["net_pay"] else "") for r in data_rows]
    return Result("\n".join(lines),
                  {"provider": inp.provider, "version": version_row["version"],
                   "approved_on": version_row["approved_on"].isoformat(),
                   "approved_by": version_row["approved_by"], "rows": data_rows})


CONTRACTS = [
    WriteContract("set_payroll_map", "payroll_import", "write",
                  "Approve a payroll provider's code map, saving a new version each time.",
                  SetPayrollMap, preview=preview_map, commit=commit_map, read_set=read_set_map,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="set_payroll_map"),
                  moves_money=False, policy_class="ask"),
    Contract("list_payroll_map", "payroll_import", "read",
             "Show a payroll provider's map: current version, or a named one.",
             ListPayrollMap, run=run_list_map),
]
