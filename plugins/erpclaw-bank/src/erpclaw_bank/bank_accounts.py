"""Add a bank or savings account: one asset leaf plus one detail row, nothing posted."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select
from stdnum import iban

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import next_account_number
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.masters import normalise_name

from . import tables as t


class AddBankAccount(Input):
    name: str = Field(max_length=200, description="The account's display name, e.g. Savings 4421.")
    bank: str | None = Field(
        default=None, max_length=200, description="The bank's name, if the owner said it.")
    account_no: str | None = Field(
        default=None, max_length=60,
        description="The account number or its last digits, exactly as the owner wrote them.")
    iban: str | None = Field(
        default=None, max_length=34,
        description="The IBAN with no spaces required; checked before the card is shown.")
    make_default: bool | None = Field(
        default=None, description="True makes this the default bank account for payments.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding an account posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


@dataclass
class BankPlan:
    name: str
    number: str
    parent_id: str
    bank: str | None
    account_no: str | None
    iban_compact: str | None
    iban_display: str | None
    make_default: bool
    current_default: dict | None


def _plan(ctx: Ctx, inp: AddBankAccount) -> BankPlan:
    """Everything the card shows and the commit writes, worked out from the books."""
    name = (inp.name or "").strip()
    if not name:
        raise Refusal("What should the account be called?", "bank_name_missing", field="name")
    norm = normalise_name(name)
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False)
    ).order_by(m.account.c.number)).mappings().all()
    for row in rows:
        if norm in {normalise_name(row["name"]), normalise_name(row["number"]),
                    normalise_name(f"{row['number']} {row['name']}")}:
            raise Refusal(f"{row['number']} {row['name']} already covers that name.",
                          "bank_account_exists", field="name")
    iban_compact = None
    iban_display = None
    if inp.iban is not None and inp.iban.strip():
        compact = "".join(inp.iban.split()).upper()
        if not compact or not iban.is_valid(compact):
            raise Refusal("That IBAN does not check out.", "bank_iban_invalid", field="iban")
        existing = ctx.conn.execute(select(t.detail).where(
            t.detail.c.company_id == ctx.company_id, t.detail.c.iban_compact == compact)).mappings().first()
        if existing is not None:
            acc = ctx.conn.execute(select(m.account).where(
                m.account.c.id == existing["account_id"])).mappings().first()
            if acc is None:
                raise Refusal("That IBAN is already on another account.",
                              "bank_iban_used", field="iban")
            raise Refusal(f"That IBAN is already on {acc['number']} {acc['name']}.",
                          "bank_iban_used", field="iban")
        iban_compact = compact
        iban_display = " ".join(compact[i:i + 4] for i in range(0, len(compact), 4))
    number = next_account_number(ctx, 1110, 1190)
    parent = ledger.account_by_number(ctx, "1000")
    bank = inp.bank.strip() if inp.bank is not None and inp.bank.strip() else None
    account_no = inp.account_no.strip() if inp.account_no is not None and inp.account_no.strip() else None
    make_default = inp.make_default is True
    cur = ctx.conn.execute(select(t.detail.c.id, m.account.c.number, m.account.c.name)
                           .join(m.account, m.account.c.id == t.detail.c.account_id)
                           .where(t.detail.c.company_id == ctx.company_id,
                                  t.detail.c.is_default.is_(True))
                           .order_by(m.account.c.number)).mappings().first()
    current_default = dict(cur) if cur is not None else None
    return BankPlan(name, number, parent["id"], bank, account_no, iban_compact, iban_display,
                    make_default, current_default)


def preview_add_bank_account(ctx: Ctx, inp: AddBankAccount) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Account", f"{plan.number} {plan.name}")
    if plan.bank is not None:
        sh.line("Bank", plan.bank)
    if plan.account_no is not None:
        sh.line("Account no", plan.account_no)
    if plan.iban_display is not None:
        sh.line("IBAN", plan.iban_display)
    if plan.make_default:
        if plan.current_default is not None:
            sh.line("Default", f"Yes — replaces {plan.current_default['number']} "
                               f"{plan.current_default['name']} as default")
        else:
            sh.line("Default", "Yes")
    else:
        sh.line("Default", "No")
    sh.book("Nothing is posted; this only adds the account.")
    sh.filled("number", plan.number, "first_free",
              f"{plan.number}: the first free number from 1110 in steps of 10.")
    sh.title("Add a bank account")
    return Preview(sh.card(), _token(plan.name, plan.bank, plan.account_no, plan.iban_compact,
                                     plan.make_default, plan.number, plan.parent_id,
                                     plan.current_default["id"] if plan.current_default else None))


def read_set_bank_account(ctx: Ctx, inp: AddBankAccount) -> list[tuple[str, str]]:
    account_ids = list(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id)).scalars())
    detail_ids = list(ctx.conn.execute(select(t.detail.c.id).where(
        t.detail.c.company_id == ctx.company_id)).scalars())
    return ([("company", ctx.company_id)] + [("account", aid) for aid in account_ids]
            + [("bank_account_detail", did) for did in detail_ids])


def commit_add_bank_account(ctx: Ctx, inp: AddBankAccount, key: str) -> Result:
    plan = _plan(ctx, inp)
    aid = new_id()
    ctx.conn.execute(m.account.insert().values(
        id=aid, company_id=ctx.company_id, number=plan.number, name=plan.name, root_type="asset",
        account_type="bank", parent_id=plan.parent_id, normal_side="debit", is_group=False,
        frozen=False))
    did = new_id()
    ctx.conn.execute(t.detail.insert().values(
        id=did, company_id=ctx.company_id, account_id=aid, bank_name=plan.bank,
        account_no=plan.account_no, iban_compact=plan.iban_compact, iban_display=plan.iban_display,
        is_default=plan.make_default, operation_key=key))
    if plan.make_default:
        ctx.conn.execute(t.detail.update().where(
            t.detail.c.company_id == ctx.company_id, t.detail.c.id != did,
            t.detail.c.is_default.is_(True)).values(is_default=False))
    detail_audit = {"name": plan.name, "number": plan.number}
    audit(ctx, "add_bank_account", "account", aid, detail=detail_audit)
    return Result(f"Added {plan.number} {plan.name}.", {"name": plan.name, "number": plan.number})


def bank_account_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(t.detail).where(t.detail.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    acc = ctx.conn.execute(select(m.account).where(
        m.account.c.id == row["account_id"])).mappings().first()
    if acc is None:
        return None
    return Result(f"Added {acc['number']} {acc['name']}.",
                  {"name": acc["name"], "number": acc["number"]})


CONTRACT = WriteContract(
    "add_bank_account", "bank", "write",
    "Add a bank or savings account with a name and optional bank details. The engine chooses its "
    "account number.",
    AddBankAccount, preview=preview_add_bank_account, commit=commit_add_bank_account,
    find_by_operation_key=bank_account_by_key, read_set=read_set_bank_account,
    moves_money=False, no_date_reason={"en": "adding an account posts nothing."}, amounts=())
