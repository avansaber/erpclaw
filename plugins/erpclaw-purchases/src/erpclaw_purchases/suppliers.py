"""Supplier bank accounts and the supplier read, owned by the purchases plugin.

A supplier keeps up to five bank accounts, each under its own label; setting a
label that exists replaces its details. The read shows the supplier's record
from the core party row, its buying profile and its bank accounts. Nothing here
posts: setting a bank account only stores where money may be sent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import json

from pydantic import Field
from sqlalchemy import select
from stdnum import bic, iban

from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.masters import find_supplier

from . import tables as t

SET_NAME = "set_supplier_bank"
GET_NAME = "get_supplier"
MAX_BANKS = 5

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _display(day) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _grouped(compact: str) -> str:
    return " ".join(compact[i:i + 4] for i in range(0, len(compact), 4))


def is_supplier_blocked(supplier: dict, today: date) -> bool:
    """Whether buying from the supplier is stopped by its hold: on hold with no
    release date, or one still ahead. On the release date itself buying is open
    again."""
    if not supplier.get("on_hold"):
        return False
    release = supplier.get("hold_until")
    if release is not None and release <= today:
        return False
    return True


def refuse_if_blocked(supplier: dict, today: date, cannot: str) -> None:
    """Refuse an act of buying from a supplier whose hold stops it. `cannot` names
    the act in the refusal, e.g. "no bill can be recorded"."""
    if not is_supplier_blocked(supplier, today):
        return
    release = supplier.get("hold_until")
    until = f" until {_display(release)}" if release is not None else ""
    raise Refusal(f"{supplier['name']} is on hold{until}, so {cannot}.", "supplier_blocked", field="supplier")


def _banks_of(ctx: Ctx, supplier_id: str) -> list[dict]:
    rows = [dict(r) for r in ctx.conn.execute(select(t.supplier_bank).where(
        t.supplier_bank.c.company_id == ctx.company_id,
        t.supplier_bank.c.supplier_id == supplier_id)).mappings()]
    return sorted(rows, key=lambda r: ((r["label"] or "").casefold(), r["label"] or ""))


def _profile_of(ctx: Ctx, supplier_id: str) -> dict | None:
    row = ctx.conn.execute(select(t.supplier_profile).where(
        t.supplier_profile.c.company_id == ctx.company_id,
        t.supplier_profile.c.supplier_id == supplier_id)).mappings().first()
    return dict(row) if row is not None else None


class SetSupplierBank(Input):
    supplier: str = Field(max_length=200, description="The name of the supplier.")
    label: str = Field(min_length=1, max_length=40, description="Which account, e.g. main.")
    account_name: str | None = Field(
        default=None, max_length=200, description="The name on the account, if said.")
    account_number: str | None = Field(
        default=None, max_length=60, description="The account number, if said.")
    iban: str | None = Field(
        default=None, max_length=34,
        description="The IBAN, spaces allowed; checked before the card is shown.")
    bic: str | None = Field(
        default=None, max_length=11, description="The BIC, if said; checked before the card is shown.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a supplier's bank account posts nothing, so it takes no date."""
        return True


@dataclass(frozen=True)
class BankPlan:
    supplier: dict
    label: str
    existing: dict | None
    account_name: str | None
    account_number: str | None
    iban_compact: str | None
    iban_display: str | None
    bic: str | None


def _plan_bank(ctx: Ctx, inp: SetSupplierBank) -> BankPlan:
    """Everything the card shows and the commit writes, worked out from the books."""
    supplier = find_supplier(ctx, inp.supplier)
    label = inp.label.strip() if isinstance(inp.label, str) else ""
    if not label:
        raise Refusal("Which account?", "bank_label_missing", field="label")
    name = inp.account_name.strip() if isinstance(inp.account_name, str) and inp.account_name.strip() else None
    number = inp.account_number.strip() if isinstance(inp.account_number, str) and inp.account_number.strip() else None
    raw_iban = "".join(inp.iban.split()).upper() if isinstance(inp.iban, str) else ""
    raw_bic = "".join(inp.bic.split()).upper() if isinstance(inp.bic, str) else ""
    if not number and not raw_iban and not raw_bic:
        raise Refusal("A bank account needs an account number, an IBAN or a BIC.", "bank_details_missing")
    compact = display = code = None
    if raw_iban:
        if not iban.is_valid(raw_iban):
            raise Refusal("That IBAN does not check out.", "bank_iban_invalid", field="iban")
        compact, display = raw_iban, _grouped(raw_iban)
    if raw_bic:
        if not bic.is_valid(raw_bic):
            raise Refusal("That BIC does not check out.", "bank_bic_invalid", field="bic")
        code = raw_bic
    rows = _banks_of(ctx, supplier["id"])
    existing = next((r for r in rows if (r["label"] or "").casefold() == label.casefold()), None)
    if existing is None and len(rows) >= MAX_BANKS:
        raise Refusal(f"{supplier['name']} has {MAX_BANKS} bank accounts, the most a supplier can have.",
                      "too_many_banks")
    return BankPlan(supplier, existing["label"] if existing is not None else label, existing, name, number,
                    compact, display, code)


def _bank_lines(sh: Shown, plan: BankPlan) -> None:
    """The card's detail lines: plain values for a new label, old to new for a replaced one."""
    sh.line("Supplier", plan.supplier["name"])
    sh.line("Bank", f"{plan.label} (new)" if plan.existing is None else plan.label)
    new = (("Account name", plan.account_name), ("Account number", plan.account_number),
           ("IBAN", plan.iban_display), ("BIC", plan.bic))
    if plan.existing is None:
        for title, value in new:
            sh.line(title, value if value is not None else "none")
        return
    old = {"Account name": plan.existing["account_name"], "Account number": plan.existing["number"],
           "IBAN": _grouped(plan.existing["iban"]) if plan.existing["iban"] else None,
           "BIC": plan.existing["bic"]}
    for title, value in new:
        before = old[title]
        if before == value:
            sh.line(title, value if value is not None else "none")
        else:
            sh.line(title, f"{before if before is not None else 'none'} → "
                           f"{value if value is not None else 'none'}")


def preview_set_bank(ctx: Ctx, inp: SetSupplierBank) -> Preview:
    plan = _plan_bank(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Set a supplier bank account")
    _bank_lines(sh, plan)
    sh.book("Nothing is posted.")
    old = plan.existing
    return Preview(sh.card(), _token(plan.supplier["id"], plan.label, plan.account_name, plan.account_number,
                                     plan.iban_compact, plan.bic,
                                     old["id"] if old else None,
                                     old["account_name"] if old else None,
                                     old["number"] if old else None,
                                     old["iban"] if old else None, old["bic"] if old else None))


def read_set_set_bank(ctx: Ctx, inp: SetSupplierBank) -> list[tuple[str, str]]:
    plan = _plan_bank(ctx, inp)
    out = [("company", ctx.company_id), ("party", plan.supplier["id"])]
    if plan.existing is not None:
        out.append(("supplier_bank", plan.existing["id"]))
    return out


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed bank account by its operation key, from its outcome row (its rows carry no key)."""
    from erpclaw_core import models as m

    o = ctx.conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key,
                                                           m.operation_outcome.c.company_id == ctx.company_id,
                                                           m.operation_outcome.c.status == "committed")).mappings().first()
    if o is None:
        return None
    r = json.loads(o["result_json"])
    return Result(r.get("text") or "", r.get("data") or {})


def commit_set_bank(ctx: Ctx, inp: SetSupplierBank, key: str) -> Result:
    plan = _plan_bank(ctx, inp)
    values = {"account_name": plan.account_name, "number": plan.account_number,
              "iban": plan.iban_compact, "bic": plan.bic}
    if plan.existing is None:
        bank_id = new_id()
        ctx.conn.execute(t.supplier_bank.insert().values(
            id=bank_id, company_id=ctx.company_id, supplier_id=plan.supplier["id"], label=plan.label,
            account_name=plan.account_name, number=plan.account_number,
            iban=plan.iban_compact, bic=plan.bic))
        audit(ctx, SET_NAME, "supplier_bank", bank_id,
              detail={"supplier": plan.supplier["name"], "label": plan.label, **values})
    else:
        bank_id = plan.existing["id"]
        ctx.conn.execute(t.supplier_bank.update().where(
            t.supplier_bank.c.company_id == ctx.company_id,
            t.supplier_bank.c.id == bank_id).values(account_name=plan.account_name,
                                                    number=plan.account_number,
                                                    iban=plan.iban_compact, bic=plan.bic))
        audit(ctx, SET_NAME, "supplier_bank", bank_id,
              detail={field: {"old": plan.existing[field], "new": value} for field, value in values.items()})
    return Result(f"Set bank account {plan.label} of {plan.supplier['name']}.",
                  {"supplier": plan.supplier["name"], "label": plan.label})


SET_BANK_CONTRACT = WriteContract(
    SET_NAME, "purchases", "write",
    "Set a supplier's bank account under a label; a label that exists gets new details.",
    SetSupplierBank, preview=preview_set_bank, commit=commit_set_bank,
    read_set=read_set_set_bank, find_by_operation_key=_committed,
    moves_money=False, no_date_reason={"en": "setting a supplier's bank account posts nothing."})


class GetSupplier(Input):
    supplier: str = Field(max_length=200, description="The name of the supplier.")


def get_supplier(ctx: Ctx, inp: GetSupplier) -> Result:
    row = find_supplier(ctx, inp.supplier)
    head = f"{row['name']} ({row['code']})" if row.get("code") else row["name"]
    days = row.get("payment_days")
    hold = "no"
    if row.get("on_hold"):
        release = row.get("hold_until")
        hold = f"yes, until {_display(release)}" if release is not None else "yes"
    profile = _profile_of(ctx, row["id"])
    lines = [head, f"Email: {row.get('email') or 'none'}", f"Phone: {row.get('phone') or 'none'}",
             f"City: {row.get('city') or 'none'}", f"Tax number: {row.get('tax_number') or 'none'}",
             f"Currency: {row.get('currency') or 'none'}",
             f"Payment days: {days if days is not None else '30 (standard)'}", f"On hold: {hold}"]
    if profile is not None:
        if profile.get("type"):
            lines.append(f"Type: {profile['type']}")
        if profile.get("note"):
            lines.append(f"Note: {profile['note']}")
    banks = []
    for bank in _banks_of(ctx, row["id"]):
        parts = []
        if bank.get("iban"):
            parts.append(f"IBAN {_grouped(bank['iban'])}")
        if bank.get("bic"):
            parts.append(f"BIC {bank['bic']}")
        if bank.get("number"):
            parts.append(f"account {bank['number']}")
        if bank.get("account_name"):
            parts.append(f"name {bank['account_name']}")
        lines.append(f"Bank {bank['label']}: {', '.join(parts) if parts else 'none'}")
        banks.append({"label": bank["label"], "account_name": bank["account_name"],
                      "account_number": bank["number"],
                      "iban": _grouped(bank["iban"]) if bank.get("iban") else None, "bic": bank["bic"]})
    release = row.get("hold_until")
    data = {"name": row["name"], "code": row.get("code"), "email": row.get("email"),
            "phone": row.get("phone"), "city": row.get("city"), "tax_number": row.get("tax_number"),
            "currency": row.get("currency"), "payment_days": days,
            "on_hold": bool(row.get("on_hold")), "hold_until": release.isoformat() if release else None,
            "type": profile["type"] if profile is not None else None,
            "note": profile["note"] if profile is not None else None, "banks": banks}
    return Result("\n".join(lines), data)


GET_SUPPLIER_CONTRACT = Contract(
    GET_NAME, "purchases", "read",
    "Read one supplier: its record, payment days, hold and bank accounts.",
    GetSupplier, run=get_supplier)
