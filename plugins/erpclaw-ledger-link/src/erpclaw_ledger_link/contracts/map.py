"""The account map cards and read: each account imports into one QuickBooks Online account name."""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.integration import map_account
from erpclaw_core.outcomes import committed_result

from .. import journal_file
from .. import tables as t

SYSTEM = journal_file.SYSTEM
NOTE = "A mapping cannot be changed later."


class MapRow(Input):
    account: str = Field(description="Account number or name, exactly as the owner said it.")
    target: str = Field(min_length=1, max_length=100,
                        description="The QuickBooks Online account name this account imports into.")


class MapAccounts(Input):
    rows: list[MapRow] = Field(min_length=1, max_length=100,
                               description="Each account and the QuickBooks Online name it imports into.")


def _resolve(ctx: Ctx, inp: MapAccounts) -> list[tuple[dict, str]]:
    """Each row's account and target, refused as a group. An account already mapped refuses here too,
    so the card never promises a second mapping."""
    out = []
    seen: set[str] = set()
    for row in inp.rows:
        account = find_account(ctx, row.account)
        if account["id"] in seen:
            raise Refusal(f"{account['number']} {account['name']} is in the map twice.",
                          "ll_account_twice", field="rows")
        seen.add(account["id"])
        if account["is_group"]:
            raise Refusal(f"{account['number']} {account['name']} is a group; map the accounts under it.",
                          "ll_group_account", field="account")
        existing = ctx.conn.execute(select(m.account_map.c.external_code).where(
            m.account_map.c.company_id == ctx.company_id,
            m.account_map.c.external_system == SYSTEM,
            m.account_map.c.account_id == account["id"])).scalar()
        if existing is not None:
            raise Refusal(f"{account['number']} {account['name']} already imports into {existing}; "
                          f"a mapping cannot be changed.",
                          "ll_already_mapped", field="account")
        out.append((account, row.target))
    return out


def preview_map(ctx: Ctx, inp: MapAccounts) -> Preview:
    resolved = _resolve(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Map accounts for QuickBooks Online")
    for account, target in resolved:
        shown.line(f"{account['number']} {account['name']}", f"imports into {target}")
    shown.line("Mapping", NOTE)
    shown.book("Nothing is posted.")
    return Preview(shown.card(), state_token(*[a["id"] for a, _ in resolved],
                                             *[target for _, target in resolved]))


def read_set_map(ctx: Ctx, inp: MapAccounts) -> list[tuple[str, str]]:
    resolved = _resolve(ctx, inp)
    rows = [("company", ctx.company_id)] + [("account", a["id"]) for a, _ in resolved]
    rows += [("account_map", str(r[0])) for r in ctx.conn.execute(select(m.account_map.c.id).where(
        m.account_map.c.company_id == ctx.company_id,
        m.account_map.c.external_system == SYSTEM,
        m.account_map.c.account_id.in_([a["id"] for a, _ in resolved]))).all()]
    return rows


def commit_map(ctx: Ctx, inp: MapAccounts, key: str) -> Result:
    resolved = _resolve(ctx, inp)
    mapped = []
    for account, target in resolved:
        map_account(ctx, SYSTEM, account["id"], target)
        mapped.append({"account": account["number"], "name": account["name"], "target": target})
        audit(ctx, "map_ledger_accounts", "account", account["id"],
              detail={"account": account["id"], "target": target})
    text = "Mapped " + "; ".join(f"{r['account']} {r['name']} into {r['target']}" for r in mapped) + "."
    return Result(text, {"mapped": mapped})


class ListMap(Input):
    pass


def run_list_map(ctx: Ctx, inp: ListMap) -> Result:
    mapped_rows = [dict(r) for r in ctx.conn.execute(
        select(m.account.c.number, m.account.c.name, m.account_map.c.external_code.label("target"))
        .join(m.account_map, m.account_map.c.account_id == m.account.c.id)
        .where(m.account.c.company_id == ctx.company_id,
               m.account_map.c.company_id == ctx.company_id,
               m.account_map.c.external_system == SYSTEM)
        .order_by(m.account.c.number)).mappings()]
    batched = set(ctx.conn.execute(select(t.batch_posting.c.posting_id).where(
        t.batch_posting.c.company_id == ctx.company_id)).scalars())
    used = {r[0] for r in ctx.conn.execute(
        select(m.ledger_entry.c.account_id).select_from(m.ledger_entry.join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)).where(
            m.posting.c.company_id == ctx.company_id)).all()}
    # Postings still outside a batch: their accounts, unmapped, sort with the mapped ones by number.
    open_used = {r[0] for r in ctx.conn.execute(
        select(m.ledger_entry.c.account_id).select_from(m.ledger_entry.join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)).where(
            m.posting.c.company_id == ctx.company_id)).all()} - batched_accounts(ctx, batched, used)
    mapped_ids = {r[0] for r in ctx.conn.execute(select(m.account_map.c.account_id).where(
        m.account_map.c.company_id == ctx.company_id,
        m.account_map.c.external_system == SYSTEM)).all()}
    unmapped_ids = sorted(open_used - mapped_ids)
    unmapped = []
    if unmapped_ids:
        unmapped = [dict(r) for r in ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id.in_(unmapped_ids))
            .order_by(m.account.c.number)).mappings()]
    shown = Shown(ctx.currency)
    lines = [f"Mapped accounts: {len(mapped_rows)}."]
    lines += [f"{r['number']} {r['name']} imports into {r['target']}" for r in mapped_rows]
    lines.append(f"Accounts with postings still outside a batch and no mapping: {len(unmapped)}.")
    lines += [f"{r['number']} {r['name']} has no mapping yet" for r in unmapped]
    data = {"mapped": mapped_rows,
            "unmapped": [{"number": r["number"], "name": r["name"]} for r in unmapped]}
    return Result("\n".join(lines), data, amounts=shown.amounts)


def batched_accounts(ctx: Ctx, batched: set[str], used: set[str]) -> set[str]:
    """Accounts whose only postings are already in a batch."""
    if not batched:
        return set()
    in_batches = {r[0] for r in ctx.conn.execute(
        select(m.ledger_entry.c.account_id).select_from(m.ledger_entry.join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.id.in_(batched))).all()}
    still_open = {r[0] for r in ctx.conn.execute(
        select(m.ledger_entry.c.account_id).select_from(m.ledger_entry.join(
            m.posting, m.posting.c.id == m.ledger_entry.c.posting_id)).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.id.notin_(batched))).all()}
    return in_batches - still_open


CONTRACTS = [
    WriteContract("map_ledger_accounts", "ledger_link", "write",
                  "Map accounts to their QuickBooks Online account names. A mapping cannot be changed later.",
                  MapAccounts, preview=preview_map, commit=commit_map, read_set=read_set_map,
                  find_by_operation_key=lambda ctx, key: committed_result(
                      ctx, key, contract="map_ledger_accounts"),
                  moves_money=False, policy_class="ask"),
    Contract("list_ledger_account_map", "ledger_link", "read",
             "List the account map and the accounts with unbatched postings that have no mapping yet.",
             ListMap, run=run_list_map),
]
