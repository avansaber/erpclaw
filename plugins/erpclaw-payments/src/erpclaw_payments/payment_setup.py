"""Set up online payments: the four accounts with their roles, and each provider's settings.

The clearing accounts take the provider's money, the fee account takes its
fees, the chargeback account takes lost disputes. A number that is taken
keeps its account and the role stays unset; the person gives an account the
role with change_account and runs this again. The chart checks every role:
an account the settings record goes through its role check, and the made
accounts go in through its insert, which checks each one again.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service

from . import settings as pay_settings
from . import tables as t

# number, name, role, group number: the four accounts, in card order.
ROWS = (
    ("1195", "Stripe Clearing", "provider_clearing", "1000"),
    ("1196", "PayPal Clearing", "provider_clearing", "1000"),
    ("6310", "Provider Fees", "provider_fees", "6000"),
    ("6320", "Chargebacks", "provider_chargebacks", "6000"),
)
CLEARING_FIELD = {"stripe": "stripe_clearing", "paypal": "paypal_clearing"}
CLEARING_NUMBER = {"stripe": "1195", "paypal": "1196"}
ROW_PROVIDER = {"1195": "stripe", "1196": "paypal"}
# The roles one account may hold: the core's reader refuses two holders (ledger.account_by_type).
ONE_HOLDER = ("provider_fees", "provider_chargebacks")
_CALLER = "payments"


class SetUpPayments(Input):
    stripe_clearing: str | None = Field(
        default=None, max_length=200,
        description="The Stripe clearing account, by number or name. Leave empty to make or keep 1195.")
    paypal_clearing: str | None = Field(
        default=None, max_length=200,
        description="The PayPal clearing account, by number or name. Leave empty to make or keep 1196.")
    payout_account: str | None = Field(
        default=None, max_length=200,
        description="The bank account payouts go to, by number or name. "
                    "Leave empty for the first bank account by number.")
    paypal_sandbox: bool = Field(
        default=False,
        description="True when the PayPal keys are sandbox keys.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting up posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _label(row: dict) -> str:
    return f"{row['number']} {row['name']}"


def _not_clearing(acc: dict) -> Refusal:
    """The refusal for a named account that does not hold the provider clearing role."""
    return Refusal(f"{_label(acc)} is not a clearing account: give it the role "
                   f"{pay_settings.role_words('provider_clearing')} with change_account.", "account_not_clearing")


def _chart_check(ctx: Ctx, acc: dict, role: str) -> None:
    """The chart's own role check on an account of the books; its refusal reaches the person as the chart says it."""
    call_service(ctx, _CALLER, "chart.check_role", {"account": acc["number"], "role": role})


def _holder(ctx: Ctx, role: str) -> dict | None:
    """The live account that holds a role one account may hold, or None when no live account holds it."""
    try:
        return pay_settings.role_account(ctx, role)
    except Refusal as exc:
        if exc.code in (f"no_{role}_account", "frozen_account"):
            return None
        raise


@dataclass
class RowPlan:
    number: str
    name: str
    role: str
    group: str  # the group's number, the made row's parent
    outcome: str  # made, kept or skipped
    text: str  # the card's line
    label: str = ""  # the card's line label: the made name, or the kept account's own name
    account_id: str | None = None  # the kept, named or holding account
    group_id: str | None = None  # the made row's parent
    short: str = ""  # the skip's short reason, for the provider's line


@dataclass
class ProviderPlan:
    provider: str
    clearing_id: str | None  # set unless the row is made (then made_number) or unset
    made_number: str | None  # the made row's number, resolved to its id at commit
    clearing_number: str | None
    clearing_label: str | None
    payout_id: str | None
    payout_number: str | None
    payout_label: str | None
    sandbox: bool
    text: str  # the card's line
    setting_id: str | None = None  # the settings row to update, when one is there


@dataclass
class Plan:
    rows: list[RowPlan]
    providers: list[ProviderPlan]
    payout_named: bool
    payout_read_as: str | None
    payout_label: str | None
    payout_default_label: str | None


def _said(value: str | None) -> str | None:
    return value.strip() if value is not None and value.strip() != "" else None


def _plan(ctx: Ctx, inp: SetUpPayments) -> Plan:
    accounts = {r["number"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()}
    ordered = sorted(accounts.values(), key=lambda a: a["number"])
    named = {}
    for provider in pay_settings.PROVIDERS:
        said = _said(getattr(inp, CLEARING_FIELD[provider]))
        if said is None:
            continue
        acc = find_account(ctx, said)
        if acc["account_type"] != "provider_clearing":
            raise _not_clearing(acc)
        _chart_check(ctx, acc, "provider_clearing")
        named[provider] = acc
    said_payout = _said(inp.payout_account)
    if said_payout is not None:
        payout = paying_account(ctx, said_payout, field="payout_account")
        if payout["account_type"] != "bank":
            raise Refusal(f"{_label(payout)} is not a bank account.", "account_not_bank")
        payout_named, payout_read_as = True, payout.get("Read_as")
    else:
        payout = next((a for a in ordered
                       if a["account_type"] == "bank" and not a["is_group"] and not a["frozen"]), None)
        payout_named, payout_read_as = False, None

    rows = []
    for number, name, role, group in ROWS:
        held = accounts.get(number)
        named_provider = ROW_PROVIDER.get(number)
        if named_provider is not None and named_provider in named:
            acc = named[named_provider]
            rows.append(RowPlan(number, name, role, group, "skipped",
                                f"Skipped: {pay_settings.PROVIDER_WORDS[named_provider]} uses "
                                f"{_label(acc)}.",
                                label=f"{number} {name}", account_id=acc["id"]))
            continue
        holder = _holder(ctx, role) if role in ONE_HOLDER else None
        if holder is not None and (held is None or holder["id"] != held["id"]):
            rows.append(RowPlan(number, name, role, group, "skipped",
                                f"Skipped: {_label(holder)} already holds the "
                                f"{pay_settings.role_words(role)} role.",
                                label=f"{number} {name}", account_id=holder["id"]))
            continue
        if held is not None and held["account_type"] == role:
            _chart_check(ctx, held, role)
            rows.append(RowPlan(number, name, role, group, "kept", "Kept.", label=_label(held),
                                account_id=held["id"]))
            continue
        if held is None:
            grp = accounts.get(group)
            if grp is not None and grp["is_group"] and not grp["frozen"]:
                rows.append(RowPlan(number, name, role, group, "made", "Made.", label=f"{number} {name}",
                                    group_id=grp["id"]))
                continue
            rows.append(RowPlan(number, name, role, group, "skipped",
                                f"Skipped: group {group} is missing, so {number} {name} was not made.",
                                label=f"{number} {name}", short=f"group {group} is missing"))
            continue
        rows.append(RowPlan(number, name, role, group, "skipped",
                            f"Skipped: {_label(held)} holds this number. Give an account the role with "
                            f"change_account, then run this again.",
                            label=f"{number} {name}", account_id=held["id"],
                            short=f"{_label(held)} holds this number"))
    settings = {r["provider"]: dict(r) for r in ctx.conn.execute(select(t.setting).where(
        t.setting.c.company_id == ctx.company_id)).mappings()}
    providers = []
    for provider in pay_settings.PROVIDERS:
        row = next(r for r in rows if r.number == CLEARING_NUMBER[provider])
        if provider in named:
            clearing_id: str | None = named[provider]["id"]
            made_number = None
            clearing_number, clearing_label = named[provider]["number"], _label(named[provider])
        elif row.outcome == "kept":
            clearing_id, made_number = row.account_id, None
            clearing_number, clearing_label = row.number, row.label
        elif row.outcome == "made":
            clearing_id, made_number = None, row.number
            clearing_number, clearing_label = row.number, f"{row.number} {row.name}"
        else:
            clearing_id = made_number = clearing_number = clearing_label = None
        if clearing_label is None:
            text = f"Not set up: {row.short}."
        elif payout is None:
            text = (f"Clearing {clearing_label}; no payout account yet: "
                    f"name one with payout_account.")
        else:
            text = f"Clearing {clearing_label}; payouts to {_label(payout)}."
            if provider == "paypal" and inp.paypal_sandbox:
                text += " Test keys."
        sandbox = bool(inp.paypal_sandbox) if provider == "paypal" else False
        providers.append(ProviderPlan(
            provider, clearing_id, made_number, clearing_number, clearing_label,
            payout["id"] if payout is not None else None,
            payout["number"] if payout is not None else None,
            _label(payout) if payout is not None else None, sandbox, text,
            settings[provider]["id"] if provider in settings else None))
    label = _label(payout) if payout is not None else None
    return Plan(rows, providers, payout_named, payout_read_as, label,
                label if not payout_named else None)


def preview_set_up_payments(ctx: Ctx, inp: SetUpPayments) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    for row in plan.rows:
        sh.line(row.label, row.text)
    for provider in plan.providers:
        sh.line(pay_settings.PROVIDER_WORDS[provider.provider], provider.text)
    sh.book("Nothing is posted.")
    if plan.payout_default_label is not None:
        sh.filled("payout_account", plan.payout_default_label, "first_bank",
                  f"{plan.payout_default_label}: the first bank account by number; "
                  f"name another with payout_account.")
    if plan.payout_read_as is not None and plan.payout_label is not None:
        sh.filled("payout_account", plan.payout_label, "read_as", plan.payout_read_as)
    sh.title("Set up online payments")
    token = [inp.stripe_clearing or "", inp.paypal_clearing or "", inp.payout_account or "",
             str(inp.paypal_sandbox)]
    for row in plan.rows:
        token += [row.number, row.outcome, row.account_id or "", row.group_id or ""]
    for provider in plan.providers:
        token += [provider.provider, provider.clearing_id or "", provider.made_number or "",
                  provider.payout_id or "", str(provider.sandbox), provider.setting_id or ""]
    return Preview(sh.card(), _token(*token))


def read_set_set_up_payments(ctx: Ctx, inp: SetUpPayments) -> list[tuple[str, str]]:
    """The company, every account and every payments setting: numbers and roles decide the outcome."""
    account_ids = list(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id)).scalars())
    setting_ids = list(ctx.conn.execute(select(t.setting.c.id).where(
        t.setting.c.company_id == ctx.company_id)).scalars())
    return ([("company", ctx.company_id)] + [("account", aid) for aid in account_ids]
            + [("pay_setting", sid) for sid in setting_ids])


def commit_set_up_payments(ctx: Ctx, inp: SetUpPayments, key: str) -> Result:
    plan = _plan(ctx, inp)
    made = [row for row in plan.rows if row.outcome == "made"]
    made_ids: dict[str, str] = {}
    if made:
        call_service(ctx, _CALLER, "chart.insert_accounts", {"rows": [
            {"number": row.number, "name": row.name, "parent": row.group, "role": row.role, "is_group": False}
            for row in made]})
        made_ids = {number: aid for number, aid in ctx.conn.execute(select(m.account.c.number, m.account.c.id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number.in_([row.number for row in made])))}
    for provider in plan.providers:
        if provider.clearing_id is not None:
            clearing = provider.clearing_id
        elif provider.made_number is not None:
            clearing = made_ids[provider.made_number]
        else:
            continue
        values = {"clearing_account_id": clearing, "payout_account_id": provider.payout_id,
                  "sandbox": provider.sandbox, "set_at": now()}
        if provider.setting_id is None:
            ctx.conn.execute(t.setting.insert().values(
                id=new_id(), company_id=ctx.company_id, provider=provider.provider, **values))
        else:
            current = ctx.conn.execute(select(t.setting).where(
                t.setting.c.id == provider.setting_id)).mappings().one()
            if (current["clearing_account_id"], current["payout_account_id"], current["sandbox"]) != (
                    clearing, provider.payout_id, provider.sandbox):
                t.set_setting(ctx.conn, provider.setting_id, **values)
    detail = {outcome: [r.number for r in plan.rows if r.outcome == outcome]
              for outcome in ("made", "kept", "skipped")}
    detail["providers"] = {p.provider: p.clearing_number for p in plan.providers}
    audit(ctx, "set_up_payments", "company", ctx.company_id, detail=detail)
    parts = [f"{outcome} {', '.join(detail[outcome])}" for outcome in ("made", "kept", "skipped")
             if detail[outcome]]
    parts += [f"{pay_settings.PROVIDER_WORDS[p.provider]} not set up" for p in plan.providers
              if p.clearing_number is None]
    data = {"made": detail["made"], "kept": detail["kept"], "skipped": detail["skipped"]}
    for p in plan.providers:
        data[p.provider] = {"clearing": p.clearing_number, "payout": p.payout_number,
                            "sandbox": p.sandbox}
    return Result(f"Set up online payments: {'; '.join(parts)}.", data)


def _committed(ctx: Ctx, key: str) -> Result | None:
    """A committed set-up by its operation key, from its outcome row."""
    out = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if out is None:
        return None
    saved = json.loads(out["result_json"])
    return Result(saved.get("text") or "", saved.get("data") or {})


SET_UP_PAYMENTS = WriteContract(
    "set_up_payments", "payments", "write",
    "Set up online payments: make the Stripe and PayPal clearing accounts, the provider fees and chargebacks "
    "accounts, and record each provider's clearing and payout accounts. Posts nothing.",
    SetUpPayments, preview=preview_set_up_payments, commit=commit_set_up_payments,
    find_by_operation_key=_committed, read_set=read_set_set_up_payments,
    moves_money=False, no_date_reason={"en": "setting up online payments posts nothing."}, amounts=())

CONTRACTS = [SET_UP_PAYMENTS]
DECLARES = {"setup_action": "set_up_payments",
            "tool_areas": {"set_up_payments": ToolPlace(area="payments", place=10)},
            "uses": ["chart.check_role", "chart.insert_accounts"]}
