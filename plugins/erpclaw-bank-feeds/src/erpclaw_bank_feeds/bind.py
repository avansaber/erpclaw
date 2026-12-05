"""Bind one provider account of a feed connection to a bank account of the books.

The person names the connection by its label and the provider account by
the name the provider gives it; code resolves both. When two provider
accounts share one name, the card asks which one, naming each with its
currency and its count of staged lines, and the person answers with the
name and its number. The bank account is a live bank leaf of the books.
Binding sets the map row's bank account and posts nothing.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.payables import paying_account
from erpclaw_core.text import same_text

from . import tables as t

NAME = "bind_feed_account"
CALLER = "bank_feeds"

_NUMBERED = re.compile(r"^(.*\S)\s+#(\d+)$")


class BindFeedAccount(Input):
    connection: str = Field(min_length=1, max_length=60,
                            description="The feed connection, by its label.")
    provider_account: str = Field(
        min_length=1, max_length=210,
        description="The provider account, by the name the provider gives it. "
                    "When two share one name, answer with the name and its number, e.g. Checking #2.")
    bank_account: str = Field(min_length=1, max_length=200,
                              description="The bank account to bind to, by name or number.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Binding a provider account posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


@dataclass
class BindPlan:
    connection: dict
    provider: dict
    bank: dict
    staged: int


def _connection(ctx: Ctx, said: str) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(t.connection).where(
        t.connection.c.company_id == ctx.company_id).order_by(
        t.connection.c.label)).mappings()]
    for row in rows:
        if same_text(said, row["label"]):
            return row
    if not rows:
        raise Refusal("There is no feed connection yet.", "feed_connection_unknown",
                      field="connection")
    only = rows[0]["label"]
    raise Refusal(f"I can't find a feed connection called '{said}'. "
                  f"The connection is '{only}'.",
                  "feed_connection_unknown", options=[only], field="connection",
                  choices=[{"label": only, "ref": only}])


def _maps(ctx: Ctx, connection_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.account_map).where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.connection_id == connection_id).order_by(
        t.account_map.c.provider_account_id)).mappings()]


def _staged_count(ctx: Ctx, connection_id: str, provider_account_id: str) -> int:
    return ctx.conn.execute(select(func.count()).select_from(t.staged_line).where(
        t.staged_line.c.company_id == ctx.company_id,
        t.staged_line.c.connection_id == connection_id,
        t.staged_line.c.provider_account_id == provider_account_id,
        t.staged_line.c.state == "staged")).scalar() or 0


def _has_imported(ctx: Ctx, connection_id: str, provider_account_id: str) -> bool:
    return ctx.conn.execute(select(t.staged_line.c.id).where(
        t.staged_line.c.company_id == ctx.company_id,
        t.staged_line.c.connection_id == connection_id,
        t.staged_line.c.provider_account_id == provider_account_id,
        t.staged_line.c.state == "imported").limit(1)).first() is not None


def _resolve_provider(ctx: Ctx, connection: dict, said: str) -> dict:
    rows = _maps(ctx, connection["id"])
    numbered = _NUMBERED.match(said.strip())
    if numbered is not None:
        base, pick = numbered.group(1), int(numbered.group(2))
        fits = [r for r in rows if same_text(base, r["name"])]
        if fits and 1 <= pick <= len(fits):
            return fits[pick - 1]
        if fits:
            names: list[str] = []
            for row in rows:
                if row["name"] not in names:
                    names.append(row["name"])
            raise Refusal(f"I can't find a provider account called '{said}' on "
                          f"{connection['label']}. The accounts are: {', '.join(names)}.",
                          "provider_account_unknown", options=names, field="provider_account",
                          choices=[{"label": n, "ref": n} for n in names])
    fits = [r for r in rows if same_text(said, r["name"])]
    if len(fits) == 1:
        return fits[0]
    if not fits:
        names = []
        for row in rows:
            if row["name"] not in names:
                names.append(row["name"])
        if not names:
            raise Refusal(f"{connection['label']} has no provider accounts yet.",
                          "provider_account_unknown", field="provider_account")
        raise Refusal(f"I can't find a provider account called '{said}' on "
                      f"{connection['label']}. The accounts are: {', '.join(names)}.",
                      "provider_account_unknown", options=names, field="provider_account",
                      choices=[{"label": n, "ref": n} for n in names])
    shown = fits[0]["name"]
    options = [f"{shown} #{pos}" for pos in range(1, len(fits) + 1)]
    choices = []
    for pos, row in enumerate(fits, 1):
        count = _staged_count(ctx, connection["id"], row["provider_account_id"])
        word = "1 staged" if count == 1 else f"{count} staged"
        choices.append({"label": f"{shown} #{pos} ({row['currency']}, {word})",
                        "ref": f"{shown} #{pos}"})
    raise Refusal(f"More than one provider account matches '{said}' on "
                  f"{connection['label']}: {', '.join(options)}. Which one?",
                  "provider_account_ambiguous", options=options, field="provider_account",
                  choices=choices)


def _resolve_bank(ctx: Ctx, said: str) -> dict:
    found = paying_account(ctx, said, field="bank_account")
    if found.get("frozen") or found["is_group"] or found["account_type"] != "bank":
        raise Refusal(f"{found['number']} {found['name']} is not a bank account.",
                      "account_not_bank", field="bank_account")
    return found


def _bank_label(ctx: Ctx, account_id: str) -> str:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id == account_id)).mappings().first()
    if row is None:
        return account_id
    return f"{row['number']} {row['name']}"


def _plan(ctx: Ctx, inp: BindFeedAccount) -> BindPlan:
    connection = _connection(ctx, inp.connection)
    provider = _resolve_provider(ctx, connection, inp.provider_account)
    bank = _resolve_bank(ctx, inp.bank_account)
    if provider["currency"] != ctx.currency:
        raise Refusal(f"{provider['name']} is in {provider['currency']}, "
                      f"but these books are in {ctx.currency}.",
                      "feed_currency_mismatch", field="provider_account")
    other = ctx.conn.execute(select(t.account_map).where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.connection_id == connection["id"],
        t.account_map.c.bank_account_id == bank["id"],
        t.account_map.c.id != provider["id"]).limit(1)).mappings().first()
    if other is not None:
        taken = dict(other)
        raise Refusal(f"{bank['number']} {bank['name']} is already bound to "
                      f"{taken['name']} on {connection['label']}.",
                      "bank_account_bound", field="bank_account")
    current = provider["bank_account_id"]
    if current is not None and current != bank["id"] and _has_imported(
            ctx, connection["id"], provider["provider_account_id"]):
        raise Refusal(f"{provider['name']} already has imported lines on "
                      f"{_bank_label(ctx, current)} and keeps it.",
                      "feed_account_bound", field="bank_account")
    return BindPlan(connection, provider, bank,
                    _staged_count(ctx, connection["id"], provider["provider_account_id"]))


def preview_bind_feed_account(ctx: Ctx, inp: BindFeedAccount) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Provider account", f"{plan.provider['name']}, {plan.provider['currency']}")
    sh.line("Bank account", f"{plan.bank['number']} {plan.bank['name']}")
    if "Read_as" in plan.bank:
        sh.filled("bank_account", f"{plan.bank['number']} {plan.bank['name']}",
                  "read_as", plan.bank["Read_as"])
    sh.line("Staged lines", str(plan.staged))
    sh.book("Nothing is posted.")
    sh.title("Bind a provider account")
    return Preview(sh.card(), _token(
        plan.connection["id"], plan.provider["id"], plan.provider["bank_account_id"],
        plan.bank["id"], plan.staged))


def read_set_bind_feed_account(ctx: Ctx, inp: BindFeedAccount) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id),
            ("feed_connection", plan.connection["id"]),
            ("feed_account_map", plan.provider["id"]),
            ("account", plan.bank["id"])]


def commit_bind_feed_account(ctx: Ctx, inp: BindFeedAccount, key: str) -> Result:
    plan = _plan(ctx, inp)
    t.set_account_bank(ctx.conn, ctx.company_id, plan.provider["id"], plan.bank["id"])
    audit(ctx, NAME, "feed_account_map", plan.provider["id"], detail={
        "connection": plan.connection["label"],
        "bank_account": f"{plan.bank['number']} {plan.bank['name']}"})
    return Result(f"Bound {plan.provider['name']} to "
                  f"{plan.bank['number']} {plan.bank['name']}.", {})


def bind_feed_account_by_key(ctx: Ctx, key: str) -> Result | None:
    found = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if found is None:
        return None
    stored = json.loads(found["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


BIND_FEED_ACCOUNT_CONTRACT = WriteContract(
    NAME, CALLER, "write",
    "Bind one provider account of a feed connection to a bank account of the books, "
    "by the name the provider gives the account. Approval sets the binding; nothing posts.",
    BindFeedAccount, preview=preview_bind_feed_account, commit=commit_bind_feed_account,
    find_by_operation_key=bind_feed_account_by_key, read_set=read_set_bind_feed_account,
    moves_money=False, no_date_reason={"en": "Binding a provider account posts nothing."},
    amounts=())

CONTRACTS = [BIND_FEED_ACCOUNT_CONTRACT]
SERVICES = []

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="bank_feeds", place=20)},
}
