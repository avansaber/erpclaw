"""Payment reminders for overdue invoices.

Ported from Tryton `account_dunning` (steps as day delays after the due
date, one chain for each invoice, block, no reminder for a paid line, last
step final), with the live amount still to pay and credit notes from ERPNext
Dunning, and the "no reminder" flag from Odoo. Deviations: a daily due list
with one batch card (no source runs reminders on a timer); after a gap only
the highest due step is sent and the lower ones are marked skipped; steps
before and on the due date are allowed (-14 to +90 days); an invoice without
an email address is listed on the card as "cannot remind".

Rule: take each invoice with status `submitted` or `partly_paid` and
outstanding above zero, leave out stopped invoices and stopped customers.
Days late = the date minus the due date. The due steps are the plan steps at
most the days late with no reminder record yet; the highest one is sent.
After the last step, no more automatic reminders; the owner can still send
one by hand. Nothing is posted to the books.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import Field, model_validator
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, UniqueConstraint, delete, select)
from sqlalchemy.exc import IntegrityError

from erpclaw_core import models as m
from erpclaw_core import outbox
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, Shown, WriteContract
from erpclaw_core.db import APPEND, MoneyText, Runtime, metadata, scale_check, sign_check
from erpclaw_core.masters import customer_label, find_customer
from erpclaw_core.money import fmt, to_decimal

from . import recurring as rec
from . import service as s
from . import tables as t

STEP_MIN, STEP_MAX = -14, 90
MAX_STEPS = 10
BATCH_LIMIT = 20
DEFAULT_STEPS = [3, 7, 14]

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display(day) -> str:
    day = dt.date.fromisoformat(day) if isinstance(day, str) else day
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


# ---------------------------------------------------------------- tables (owned by sales; the migration makes them)
reminder_plan = Table(
    "sales_reminder_plan", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("step_days", Integer, nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("company_id", "id", name="uq_sales_reminder_plan_company_id"),
    UniqueConstraint("company_id", "step_days", name="uq_sales_reminder_plan_step"),
    CheckConstraint("step_days >= -14 AND step_days <= 90", name="ck_sales_reminder_plan_step_days"),
    info={"owner": "sales", "runtime": Runtime(insert=True, delete=True)},
)

reminder_stop = Table(
    "sales_reminder_stop", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("customer_id", String(36), nullable=True),
    Column("invoice_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("resume_operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("ended_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_reminder_stop_customer"),
    ForeignKeyConstraint(["company_id", "invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_reminder_stop_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_reminder_stop_company_id"),
    CheckConstraint("(customer_id IS NULL) <> (invoice_id IS NULL)", name="ck_sales_reminder_stop_target"),
    info={"owner": "sales", "runtime": Runtime(insert=True, update=("ended_at", "resume_operation_key"))},
)

reminder = Table(
    "sales_reminder", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("invoice_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("step_days", Integer, nullable=True),
    Column("state", String(7), nullable=False),
    Column("days_late", Integer, nullable=False),
    Column("outstanding", MoneyText, nullable=False),
    Column("outbox_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "invoice_id"], ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_reminder_invoice"),
    # A plain key to outbox.id: the composite anchor uq_outbox_company_id
    # exists only from core 0032, while sales_0013 still builds at 0019.
    ForeignKeyConstraint(["outbox_id"], ["outbox.id"],
                         name="fk_sales_reminder_outbox"),
    UniqueConstraint("company_id", "id", name="uq_sales_reminder_company_id"),
    UniqueConstraint("company_id", "invoice_id", "step_days", name="uq_sales_reminder_invoice_step"),
    CheckConstraint("state in ('sent','skipped')", name="ck_sales_reminder_state"),
    CheckConstraint("step_days IS NULL OR (step_days >= -14 AND step_days <= 90)",
                    name="ck_sales_reminder_step_days"),
    CheckConstraint("(state = 'skipped' AND outbox_id IS NULL) OR (state = 'sent' AND outbox_id IS NOT NULL)",
                    name="ck_sales_reminder_outbox_state"),
    *_amount("sales_reminder", "outstanding", "positive"),
    info={"owner": "sales", "runtime": APPEND},
)
# Rebind the module's own tables through an import: the runtime-role
# scanner resolves imported names, not module-level assignments, so the
# updates and the delete below would otherwise read as unknown writes.
from erpclaw_sales.reminders import reminder, reminder_plan, reminder_stop  # noqa: F401,E402,F811


# ---------------------------------------------------------------- small helpers
def _email_state(ctx: Ctx):
    """The mail setup a reminder depends on: the SMTP path (send slot plus
    sender) and the folder path. Either sends."""
    smtp_ok = outbox.slot_available(ctx.conn, "send_message")
    try:
        sender = outbox.sender(ctx)
    except Refusal as exc:
        if exc.code != "no_email_sender":
            raise
        sender = None
    folder_ok = outbox.slot_available(ctx.conn, "deliver_message")
    return smtp_ok, sender, folder_ok


def _mail_ready(state) -> bool:
    smtp_ok, sender, folder_ok = state
    return bool((smtp_ok and sender is not None) or folder_ok)


def _late_text(days: int) -> str:
    if days > 1:
        return f"{days} days late"
    if days == 1:
        return "1 day late"
    if days == 0:
        return "due today"
    if days == -1:
        return "due in 1 day"
    return f"due in {-days} days"


def _step_tag(step: int) -> str:
    if step > 0:
        return f"+{step}"
    return str(step)


def _numlist(days: list[int]) -> str:
    if len(days) == 1:
        return str(days[0])
    if len(days) == 2:
        return f"{days[0]} and {days[1]}"
    return ", ".join(str(x) for x in days[:-1]) + f" and {days[-1]}"


def _day_word(days: list[int]) -> str:
    return "day" if days == [1] else "days"


def _steps_text(steps: list[int]) -> str:
    """The plan in the owner's words: "3, 7 and 14 days after the due date"."""
    before = sorted(-x for x in steps if x < 0)
    after = sorted(x for x in steps if x > 0)
    parts = []
    if before:
        parts.append(f"{_numlist(before)} {_day_word(before)} before")
    if 0 in steps:
        parts.append("on")
    if after:
        parts.append(f"{_numlist(after)} {_day_word(after)} after")
    if len(parts) == 1:
        return parts[0] + " the due date."
    if len(parts) == 2:
        return parts[0] + " and " + parts[1] + " the due date."
    return ", ".join(parts[:-1]) + " and " + parts[-1] + " the due date."


# ---------------------------------------------------------------- due work (computed, never stored)
@dataclass
class DueReminder:
    invoice: dict
    customer: dict
    days_late: int
    step_days: int
    skipped: list[int]
    total: Decimal
    paid: Decimal
    outstanding: Decimal


def _plan_steps(ctx: Ctx) -> list[int]:
    return sorted(r[0] for r in ctx.conn.execute(select(reminder_plan.c.step_days).where(
        reminder_plan.c.company_id == ctx.company_id)).all())


def _plan_rows(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(reminder_plan).where(
        reminder_plan.c.company_id == ctx.company_id).order_by(reminder_plan.c.step_days)).mappings()]


def _stop_rows(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(reminder_stop).where(
        reminder_stop.c.company_id == ctx.company_id)).mappings()]


def _active_stops(ctx: Ctx) -> tuple[set[str], set[str]]:
    """The customers and invoices with a stop that has not ended."""
    rows = _stop_rows(ctx)
    return ({r["customer_id"] for r in rows if r["ended_at"] is None and r["customer_id"] is not None},
            {r["invoice_id"] for r in rows if r["ended_at"] is None and r["invoice_id"] is not None})


def _active_stop(ctx: Ctx, kind: str, target_id: str) -> dict | None:
    col = reminder_stop.c.customer_id if kind == "customer" else reminder_stop.c.invoice_id
    row = ctx.conn.execute(select(reminder_stop).where(
        reminder_stop.c.company_id == ctx.company_id, col == target_id,
        reminder_stop.c.ended_at.is_(None))).mappings().first()
    return dict(row) if row else None


def _recorded_steps(ctx: Ctx) -> dict[str, set[int]]:
    """Each invoice's plan steps with a record already (sent or skipped). A
    reminder sent by hand (null step) never blocks a plan step."""
    out: dict[str, set[int]] = {}
    for r in ctx.conn.execute(select(reminder.c.invoice_id, reminder.c.step_days).where(
            reminder.c.company_id == ctx.company_id, reminder.c.step_days.is_not(None))).all():
        out.setdefault(r[0], set()).add(r[1])
    return out


def _sent_invoices(ctx: Ctx) -> set[str]:
    """Invoices with at least one sent reminder (by hand or by the plan)."""
    return set(ctx.conn.execute(select(reminder.c.invoice_id).where(
        reminder.c.company_id == ctx.company_id, reminder.c.state == "sent")).scalars())


def _open_invoices(ctx: Ctx) -> list[tuple[dict, dict]]:
    """Open invoices (submitted or partly paid, still owed) with their
    customer, oldest due date first."""
    invs = [dict(r) for r in ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.company_id == ctx.company_id,
        t.invoice.c.status.in_(("submitted", "partly_paid"))).order_by(
        t.invoice.c.due_date, t.invoice.c.number)).mappings()]
    invs = [i for i in invs if to_decimal(i["outstanding"]) > 0]
    if not invs:
        return []
    custs = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id.in_({i["customer_id"] for i in invs}))).mappings()}
    return [(i, custs[i["customer_id"]]) for i in invs if i["customer_id"] in custs]


def _due(ctx: Ctx, as_of: date) -> tuple[list[DueReminder], list[DueReminder]]:
    """The reminders due on `as_of`: (mailable, cannot). The highest due step
    only; the lower due steps are named so the commit can mark them skipped."""
    steps = _plan_steps(ctx)
    if not steps:
        return [], []
    cust_stops, inv_stops = _active_stops(ctx)
    recorded = _recorded_steps(ctx)
    due, cannot = [], []
    for inv, cust in _open_invoices(ctx):
        if inv["id"] in inv_stops or cust["id"] in cust_stops:
            continue
        late = (as_of - inv["due_date"]).days
        had = recorded.get(inv["id"], set())
        avail = [x for x in steps if x <= late and x not in had]
        if not avail:
            continue
        top = max(avail)
        total, out = to_decimal(inv["total"]), to_decimal(inv["outstanding"])
        row = DueReminder(inv, cust, late, top, sorted(x for x in avail if x < top),
                          total, total - out, out)
        (cannot if not cust["email"] else due).append(row)
    return due, cannot


def reminder_email(customer_name: str, number: str, due: date, days_late: int, total: Decimal, paid: Decimal,
                   outstanding: Decimal, currency: str, company: str) -> tuple[str, str]:
    """One builder for the card and the message, like `service.invoice_email`."""
    subject = f"Reminder: invoice {number} from {company}"
    verb = "was due on" if days_late > 0 else "is due on"
    body = "\n".join([
        f"Hello {customer_name},", "",
        f"Invoice {number} {verb} {_display(due)}.", "",
        f"Total: {fmt(total, currency)}. Paid: {fmt(paid, currency)}. "
        f"Still to pay: {fmt(outstanding, currency)} {currency}.", "",
        "Please pay at your earliest convenience. If you have paid already, thank you, "
        "and please ignore this message.", "",
        f"Thank you, {company}"])
    return subject, body


# ---------------------------------------------------------------- set_reminder_plan
StepDays = Annotated[int, Field(ge=STEP_MIN, le=STEP_MAX)]


class SetPlan(Input):
    steps: list[StepDays] | None = Field(
        default=None, max_length=MAX_STEPS,
        description=("The days after (positive), on (0) or before (negative) the due date to remind, "
                     "e.g. [3, 7, 14]. Send [] to turn reminders off. "
                     "Leave out for the default plan (3, 7 and 14 days after)."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting the reminder plan posts nothing to the books."""
        return True


@dataclass
class PlanPlan:
    steps: list[int]
    filled: bool
    old: list[int]
    first_tomorrow: list[str]


def _resolve_set(ctx: Ctx, inp: SetPlan) -> PlanPlan:
    steps = sorted(set(inp.steps)) if inp.steps is not None else list(DEFAULT_STEPS)
    old = _plan_steps(ctx)
    first: list[str] = []
    if steps:
        tomorrow = ctx.today + dt.timedelta(days=1)
        cust_stops, inv_stops = _active_stops(ctx)
        recorded = _recorded_steps(ctx)
        sent = _sent_invoices(ctx)
        for inv, cust in _open_invoices(ctx):
            if inv["id"] in inv_stops or cust["id"] in cust_stops or not cust["email"]:
                continue
            if inv["id"] in sent:
                continue
            late = (tomorrow - inv["due_date"]).days
            had = recorded.get(inv["id"], set())
            if any(x <= late and x not in had for x in steps):
                first.append(inv["number"])
    return PlanPlan(steps, inp.steps is None, old, sorted(first))


def preview_set(ctx: Ctx, inp: SetPlan) -> Preview:
    plan = _resolve_set(ctx, inp)
    sh = Shown(ctx.currency)
    if not plan.steps:
        sh.line("Plan", "Off: no payment reminders are sent.")
    else:
        sh.line("Plan", _steps_text(plan.steps))
        if plan.first_tomorrow:
            names = plan.first_tomorrow[:5]
            more = f" and {len(plan.first_tomorrow) - 5} more" if len(plan.first_tomorrow) > 5 else ""
            n = len(plan.first_tomorrow)
            sh.line("First reminders tomorrow",
                    f"{n} invoice{'s' if n != 1 else ''}: {', '.join(names)}{more}.")
        else:
            sh.line("First reminders tomorrow", "None.")
        if plan.filled:
            sh.filled("steps", "3, 7, 14", "default_plan",
                      "3, 7, 14: you did not send steps, so the default plan is used.")
    sh.book("Nothing is posted.")
    sh.title("Set the payment reminder plan")
    return Preview(sh.card(), _token(tuple(plan.steps), tuple(plan.old)))


def read_set_set(ctx: Ctx, inp: SetPlan) -> list[tuple[str, str]]:
    _resolve_set(ctx, inp)
    return [("company", ctx.company_id),
            *[("sales_reminder_plan", r["id"]) for r in _plan_rows(ctx)]]


def _set_result(steps: list[int]) -> Result:
    if not steps:
        return Result("Payment reminders are off.", {"steps": []})
    return Result(f"Payment reminders: {_steps_text(steps)}", {"steps": steps})


def commit_set(ctx: Ctx, inp: SetPlan, key: str) -> Result:
    plan = _resolve_set(ctx, inp)
    ctx.conn.execute(delete(reminder_plan).where(reminder_plan.c.company_id == ctx.company_id))
    for step in plan.steps:
        ctx.conn.execute(reminder_plan.insert().values(
            id=new_id(), company_id=ctx.company_id, step_days=step, operation_key=key, created_at=now()))
    audit(ctx, "set_reminder_plan", "sales_reminder_plan", None, detail={"steps": plan.steps})
    return _set_result(plan.steps)


def set_by_key(ctx: Ctx, key: str) -> Result | None:
    rows = [dict(r) for r in ctx.conn.execute(select(reminder_plan).where(
        reminder_plan.c.operation_key == key).order_by(reminder_plan.c.step_days)).mappings()]
    if not rows:
        return None
    return _set_result([r["step_days"] for r in rows])


# ---------------------------------------------------------------- stop / resume
class OneTarget(Input):
    customer: str | None = Field(
        default=None, max_length=200,
        description="Customer name exactly as the owner said it. Leave out with invoice.")
    invoice: str | None = Field(
        default=None, max_length=30,
        description="The invoice number, e.g. INV-2026-00007. Leave out with customer.")

    @model_validator(mode="after")
    def _one(self):
        if self.customer and self.invoice:
            raise ValueError("name a customer or an invoice, not both")
        if not self.customer and not self.invoice:
            raise ValueError("name a customer or an invoice")
        return self


class StopReminders(OneTarget):
    def takes_no_date(self, ctx: Ctx) -> bool:
        """Stopping reminders posts nothing to the books."""
        return True


class ResumeReminders(OneTarget):
    def takes_no_date(self, ctx: Ctx) -> bool:
        """Resuming reminders posts nothing to the books."""
        return True


def _resolve_target(ctx: Ctx, inp: OneTarget) -> tuple[str, dict, dict | None]:
    """(kind, target row, customer row or None for a customer target)."""
    if inp.customer:
        return "customer", find_customer(ctx, inp.customer), None
    inv = s.find_invoice(ctx, inp.invoice or "")
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
    return "invoice", inv, cust


def _target_label(kind: str, target: dict) -> str:
    return target["name"] if kind == "customer" else f"invoice {target['number']}"


def _target_data(kind: str, target: dict) -> dict:
    return {"customer": target["name"]} if kind == "customer" else {"invoice": target["number"]}


def preview_stop(ctx: Ctx, inp: StopReminders) -> Preview:
    kind, target, _ = _resolve_target(ctx, inp)
    label = _target_label(kind, target)
    if _active_stop(ctx, kind, target["id"]) is not None:
        raise Refusal(f"Reminders for {label} are already stopped.", "reminder_stopped")
    sh = Shown(ctx.currency)
    sh.line("Stop", f"{label[0].upper() + label[1:]}: no payment reminders.")
    sh.book("Nothing is posted.")
    sh.title("Stop payment reminders")
    return Preview(sh.card(), _token("stop", kind, target["id"]))


def read_set_target(ctx: Ctx, inp: OneTarget) -> list[tuple[str, str]]:
    kind, target, cust = _resolve_target(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id)]
    if kind == "customer":
        rows.append(("party", target["id"]))
    else:
        rows.append(("sales_invoice", target["id"]))
        assert cust is not None
        rows.append(("party", cust["id"]))
    col = "customer_id" if kind == "customer" else "invoice_id"
    rows.extend(("sales_reminder_stop", r["id"]) for r in _stop_rows(ctx) if r[col] == target["id"])
    return rows


def commit_stop(ctx: Ctx, inp: StopReminders, key: str) -> Result:
    kind, target, _ = _resolve_target(ctx, inp)
    label = _target_label(kind, target)
    if _active_stop(ctx, kind, target["id"]) is not None:
        raise Refusal(f"Reminders for {label} are already stopped.", "reminder_stopped")
    sid = new_id()
    ctx.conn.execute(reminder_stop.insert().values(
        id=sid, company_id=ctx.company_id,
        customer_id=target["id"] if kind == "customer" else None,
        invoice_id=target["id"] if kind == "invoice" else None,
        operation_key=key, created_at=now()))
    audit(ctx, "stop_reminders", "sales_reminder_stop", sid, detail=_target_data(kind, target))
    return Result(f"Stopped reminders for {label}.", _target_data(kind, target))


def _stop_result_by(ctx: Ctx, column, key: str, verb: str) -> Result | None:
    row = ctx.conn.execute(select(reminder_stop).where(column == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    if row["customer_id"] is not None:
        name = ctx.conn.execute(select(m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id == row["customer_id"])).scalar_one()
        return Result(f"{verb} reminders for {name}.", {"customer": name})
    number = ctx.conn.execute(select(t.invoice.c.number).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == row["invoice_id"])).scalar_one()
    return Result(f"{verb} reminders for invoice {number}.", {"invoice": number})


def stop_by_key(ctx: Ctx, key: str) -> Result | None:
    return _stop_result_by(ctx, reminder_stop.c.operation_key, key, "Stopped")


def preview_resume(ctx: Ctx, inp: ResumeReminders) -> Preview:
    kind, target, _ = _resolve_target(ctx, inp)
    label = _target_label(kind, target)
    if _active_stop(ctx, kind, target["id"]) is None:
        raise Refusal(f"Reminders for {label} are not stopped.", "reminder_stopped")
    sh = Shown(ctx.currency)
    sh.line("Resume", f"{label[0].upper() + label[1:]}: reminders go on.")
    sh.book("Nothing is posted.")
    sh.title("Resume payment reminders")
    return Preview(sh.card(), _token("resume", kind, target["id"]))


def commit_resume(ctx: Ctx, inp: ResumeReminders, key: str) -> Result:
    kind, target, _ = _resolve_target(ctx, inp)
    label = _target_label(kind, target)
    row = _active_stop(ctx, kind, target["id"])
    if row is None:
        raise Refusal(f"Reminders for {label} are not stopped.", "reminder_stopped")
    ctx.conn.execute(reminder_stop.update().where(
        reminder_stop.c.id == row["id"], reminder_stop.c.ended_at.is_(None)).values(
        ended_at=now(), resume_operation_key=key))
    audit(ctx, "resume_reminders", "sales_reminder_stop", row["id"], detail=_target_data(kind, target))
    return Result(f"Resumed reminders for {label}.", _target_data(kind, target))


def resume_by_key(ctx: Ctx, key: str) -> Result | None:
    return _stop_result_by(ctx, reminder_stop.c.resume_operation_key, key, "Resumed")


# ---------------------------------------------------------------- list_due_reminders
class ListDueReminders(Input):
    date: dt.date | None = Field(default=None, description="Due on or before this date (ISO). Leave out for today.")


def list_due(ctx: Ctx, inp: ListDueReminders) -> Result:
    as_of = inp.date or ctx.today
    steps = _plan_steps(ctx)
    if not steps:
        return Result("Payment reminders are off.",
                      {"count": 0, "date": as_of.isoformat(), "steps": [], "rows": [], "cannot": []})
    due, cannot = _due(ctx, as_of)
    if not due and not cannot:
        return Result(f"No payment reminders are due on or before {_display(as_of)}.",
                      {"count": 0, "date": as_of.isoformat(), "steps": steps, "rows": [], "cannot": []})
    lines = [f"Due payment reminders on or before {_display(as_of)}: {len(due)}."]
    data_rows: list[dict] = []
    shown_amounts: list = []
    for r in due:
        ccy = r.invoice["currency"]
        sh = Shown(ctx.currency) if ccy == ctx.currency else Shown(ccy)
        total_text = sh.amount(r.total, "total", r.invoice["number"])
        out_text = sh.amount(r.outstanding, "outstanding", r.invoice["number"])
        shown_amounts.extend(sh.amounts)
        paid_text = fmt(r.paid, ccy)
        lines.append(f"  {r.invoice['number']}  {r.customer['name']:<18}  due {_display(r.invoice['due_date'])}, "
                     f"{_late_text(r.days_late)}, step {_step_tag(r.step_days)}  "
                     f"total {total_text} {ccy}, paid {paid_text}, still to pay {out_text} {ccy}")
        data_rows.append({"invoice": r.invoice["number"], "customer": r.customer["name"],
                          "due_date": r.invoice["due_date"].isoformat(), "days_late": r.days_late,
                          "step_days": r.step_days, "total": str(r.total), "paid": str(r.paid),
                          "outstanding": str(r.outstanding), "currency": ccy, "to": r.customer["email"]})
    data_cannot = []
    if cannot:
        lines.append(f"Cannot remind: {len(cannot)}.")
        for r in cannot:
            lines.append(f"  {r.invoice['number']}  {r.customer['name']}: no email address.")
            data_cannot.append({"invoice": r.invoice["number"], "customer": r.customer["name"],
                                "reason": "no email address"})
    return Result("\n".join(lines), {"count": len(due), "date": as_of.isoformat(), "steps": steps,
                                     "rows": data_rows, "cannot": data_cannot}, [], shown_amounts)


# ---------------------------------------------------------------- send_due_reminders
class SendDue(Input):
    date: dt.date | None = Field(default=None, description="Send reminders due on or before this date. "
                                                            "Leave out for today.")
    invoices: list[str] | None = Field(
        default=None, max_length=50,
        description="Invoice numbers to remind, e.g. INV-2026-00007. Leave this out unless the person names it; the books use all due invoices.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Sending reminders posts nothing to the books."""
        return True


def _due_for_send(ctx: Ctx, as_of: date, wanted: list[str] | None
                  ) -> tuple[list[DueReminder], list[DueReminder]]:
    due, cannot = _due(ctx, as_of)
    if not wanted:
        return due, cannot
    want = {s.find_invoice(ctx, said)["id"] for said in wanted}
    return [r for r in due if r.invoice["id"] in want], [r for r in cannot if r.invoice["id"] in want]


def _choose(due: list[DueReminder], cannot: list[DueReminder]
            ) -> tuple[list[DueReminder], int, list[DueReminder], int]:
    """This card: at most 20 reminders within the card bounds (100 lines), the
    rest on the next card; the cannot list fills what is left."""
    budget = 95 - 1  # the header row
    chosen: list[DueReminder] = []
    for r in due:
        if len(chosen) >= BATCH_LIMIT or budget < 3:
            break
        chosen.append(r)
        budget -= 3
    if not chosen and due:
        chosen = due[:1]
    left = len(due) - len(chosen)
    shown_cannot: list[DueReminder] = []
    for r in cannot:
        if budget < 1:
            break
        shown_cannot.append(r)
        budget -= 1
    return chosen, left, shown_cannot, len(cannot) - len(shown_cannot)


def _reminder_card_row(ctx: Ctx, sh: Shown, r: DueReminder) -> tuple[str, str, str]:
    """One reminder's three card rows: the summary (with its figures), the
    subject and the exact message."""
    inv, cust = r.invoice, r.customer
    ccy = inv["currency"]
    if ccy == sh.currency:
        total, paid, out = sh.amount(r.total), sh.amount(r.paid), sh.amount(r.outstanding)
    else:  # a foreign invoice's figures, like the batch card's: shown, not recorded
        total, paid, out = fmt(r.total, ccy), fmt(r.paid, ccy), fmt(r.outstanding, ccy)
    summary = (f"To {cust['email']}: invoice {inv['number']} for {customer_label(ctx, cust)}, "
               f"due {_display(inv['due_date'])} ({_late_text(r.days_late)}). "
               f"Total {total}, paid {paid}, still to pay {out} {ccy}.")
    subject, body = reminder_email(cust["name"], inv["number"], inv["due_date"], r.days_late,
                                   r.total, r.paid, r.outstanding, ccy, ctx.company_name)
    return summary, subject, body


def _check_send_date(ctx: Ctx, inp: SendDue) -> date:
    if inp.date is not None and inp.date > ctx.today:
        raise Refusal("Reminders can't be sent for a future date.", "future_date")
    return inp.date or ctx.today


def preview_send(ctx: Ctx, inp: SendDue) -> Preview:
    as_of = _check_send_date(ctx, inp)
    steps = _plan_steps(ctx)
    if not steps:
        raise Refusal("Payment reminders are off.", "reminders_off", next_action="set_reminder_plan")
    due, cannot = _due_for_send(ctx, as_of, inp.invoices)
    if not due:
        if cannot:
            n = len(cannot)
            raise Refusal(f"No payment reminder can be sent: {n} invoice{'s' if n != 1 else ''} "
                          "cannot be reminded (no email address).", "nothing_due")
        raise Refusal("No payment reminders are due.", "nothing_due")
    if inp.invoices and len(due) > BATCH_LIMIT:
        raise Refusal(f"{len(due)} reminders are due for these invoices, at most {BATCH_LIMIT} on one card. "
                      "Send them in two cards.", "too_many_reminders")
    email_state = _email_state(ctx)
    if not _mail_ready(email_state):
        raise Refusal("Email isn't set up.", "email_not_set_up", next_action="switch_on_plugin")
    ctx.extra["reminder_email"] = email_state
    chosen, left, shown_cannot, cannot_left = _choose(due, cannot)
    sh = Shown(ctx.currency)
    sh.line("Due on or before", _display(as_of))
    for r in chosen:
        summary, subject, body = _reminder_card_row(ctx, sh, r)
        sh.line("Reminder", summary)
        sh.line("Subject", subject)
        sh.line("Message", body)
    for r in shown_cannot:
        sh.line("Cannot remind", f"{r.invoice['number']} for {r.customer['name']}: no email address.")
    sh.book("Nothing is posted.")
    if left:
        sh.warning(f"{left} more reminder{'s' if left != 1 else ''} due: approve this card, then send the next.")
    if cannot_left:
        sh.warning(f"{cannot_left} more invoice{'s' if cannot_left != 1 else ''} cannot be reminded "
                   "(no email address).")
    sh.title("Send due payment reminders")
    smtp_ok, sender, folder_ok = email_state
    token = _token(as_of, tuple(steps), smtp_ok,
                   sender and (sender.from_address, sender.from_name, sender.reply_to), folder_ok,
                   *[(r.invoice["id"], r.invoice["status"], r.outstanding, r.invoice["due_date"],
                      r.customer["email"], r.step_days, r.days_late) for r in chosen],
                   *[(r.invoice["id"], r.step_days) for r in shown_cannot], left, cannot_left, len(cannot))
    return Preview(sh.card(), token)


def read_set_send(ctx: Ctx, inp: SendDue) -> list[tuple[str, str]]:
    as_of = _check_send_date(ctx, inp)
    if not _plan_steps(ctx):
        raise Refusal("Payment reminders are off.", "reminders_off", next_action="set_reminder_plan")
    due, cannot = _due_for_send(ctx, as_of, inp.invoices)
    rows: list[tuple[str, str]] = [("company", ctx.company_id)]
    rows.extend(("sales_reminder_plan", r["id"]) for r in _plan_rows(ctx))
    seen: set[str] = set()
    for inv, cust in _open_invoices(ctx):
        rows.append(("sales_invoice", inv["id"]))
        if cust["id"] not in seen:
            seen.add(cust["id"])
            rows.append(("party", cust["id"]))
    rows.extend(("sales_reminder_stop", r["id"]) for r in _stop_rows(ctx) if r["ended_at"] is None)
    for r in ctx.conn.execute(select(reminder.c.id).where(
            reminder.c.company_id == ctx.company_id)).scalars():
        rows.append(("sales_reminder", r))
    rows.append(("plugin_install", "email"))
    rows.append(("plugin_install", "email_folder"))
    _, sender, _ = _email_state(ctx)
    if sender is not None and sender.read_entry is not None:
        rows.append(sender.read_entry)
    if not due:
        raise Refusal("No payment reminders are due.", "nothing_due")
    return rows


def _sent_result(chosen: list[DueReminder], cannot: int, left: int, ctx: Ctx) -> Result:
    sh = Shown(ctx.currency)
    figures: list[str] = []
    items: list[str] = []
    data: list[dict] = []
    for r in chosen:
        inv = r.invoice
        if inv["currency"] == ctx.currency:
            out = _money(sh, r.outstanding, "outstanding", inv["number"])
        else:
            out = f"{fmt(r.outstanding, inv['currency'])} {inv['currency']}"
        figures.append(out)
        items.append(f"{inv['number']} ({out} still to pay)")
        data.append({"invoice": inv["number"], "customer": r.customer["name"], "step_days": r.step_days,
                     "days_late": r.days_late, "outstanding": str(r.outstanding),
                     "currency": inv["currency"], "to": r.customer["email"]})
    n = len(chosen)
    text = f"Sent {n} reminder{'s' if n != 1 else ''}: " + ", ".join(items) + "."
    if cannot:
        text += f" {cannot} invoice{'s' if cannot != 1 else ''} cannot be reminded (no email address)."
    if left:
        text += f" {left} more due: send the next card."
    return Result(text, {"reminders": data, "cannot": cannot, "left": left}, figures, sh.amounts)


def commit_send(ctx: Ctx, inp: SendDue, key: str) -> Result:
    as_of = _check_send_date(ctx, inp)
    if not _plan_steps(ctx):
        raise Refusal("Payment reminders are off.", "reminders_off", next_action="set_reminder_plan")
    approved = ctx.extra.get("reminder_email")
    if approved is None:
        approved = _email_state(ctx)

    def check_email() -> None:
        if _email_state(ctx) != approved:
            # Core rolls back the entire approval and makes a fresh card for
            # this exception, including drift after its initial digest check.
            from erpclaw_core.approvals import _Changed
            raise _Changed()

    check_email()
    due, cannot = _due_for_send(ctx, as_of, inp.invoices)
    chosen, left, _, _ = _choose(due, cannot)
    if not chosen:
        raise Refusal("No payment reminders are due.", "nothing_due")
    smtp_ok, sender, _ = approved
    use_sender = sender if smtp_ok and sender is not None else None
    try:
        for r in chosen:
            inv, cust = r.invoice, r.customer
            for step in r.skipped:
                ctx.conn.execute(reminder.insert().values(
                    id=new_id(), company_id=ctx.company_id, invoice_id=inv["id"],
                    currency=inv["currency"], step_days=step, state="skipped", days_late=r.days_late,
                    outstanding=r.outstanding, outbox_id=None, operation_key=key, created_at=now()))
            subject, body = reminder_email(cust["name"], inv["number"], inv["due_date"], r.days_late,
                                           r.total, r.paid, r.outstanding, inv["currency"], ctx.company_name)
            check_email()
            oid = outbox.enqueue(ctx, "send_message", cust["email"], subject, body, key,
                                 sender=use_sender, attachments=())
            rid = new_id()
            ctx.conn.execute(reminder.insert().values(
                id=rid, company_id=ctx.company_id, invoice_id=inv["id"], currency=inv["currency"],
                step_days=r.step_days, state="sent", days_late=r.days_late, outstanding=r.outstanding,
                outbox_id=oid, operation_key=key, created_at=now()))
            audit(ctx, "send_due_reminders", "sales_reminder", rid,
                  detail={"invoice": inv["number"], "step_days": r.step_days})
    except IntegrityError as exc:
        if "uq_sales_reminder_invoice_step" in str(exc):
            raise Refusal("No payment reminders are due.", "nothing_due") from None
        raise
    return _sent_result(chosen, len(cannot), left, ctx)


def send_by_key(ctx: Ctx, key: str) -> Result | None:
    rows = [dict(r) for r in ctx.conn.execute(select(reminder).where(
        reminder.c.operation_key == key, reminder.c.state == "sent")).mappings()]
    if not rows:
        return None
    chosen: list[DueReminder] = []
    for row in sorted(rows, key=lambda r: r["created_at"]):
        inv = dict(ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == row["invoice_id"])).mappings().one())
        cust = dict(ctx.conn.execute(select(m.party).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
        total = to_decimal(inv["total"])
        out = to_decimal(row["outstanding"])
        chosen.append(DueReminder(inv, cust, row["days_late"], row["step_days"] or 0, [], total,
                                  total - out, out))
    chosen.sort(key=lambda r: (r.invoice["due_date"], r.invoice["number"]))
    return _sent_result(chosen, 0, 0, ctx)


# ---------------------------------------------------------------- send_payment_reminder
class SendOne(Input):
    invoice: str = Field(description="The invoice number, e.g. INV-2026-00007.", max_length=30)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Sending a reminder posts nothing to the books."""
        return True


_NOT_OPEN = {"draft": "is still a draft", "paid": "is paid", "credited": "is credited",
             "written_off": "is written off", "cancelled": "is cancelled"}


@dataclass
class OnePlan:
    invoice: dict
    customer: dict
    days_late: int
    total: Decimal
    paid: Decimal
    outstanding: Decimal
    smtp_ok: bool
    sender: outbox.SenderSnapshot | None
    folder_ok: bool


def _resolve_one(ctx: Ctx, said: str) -> OnePlan:
    inv = s.find_invoice(ctx, said)
    if inv["status"] not in ("submitted", "partly_paid") or to_decimal(inv["outstanding"]) <= 0:
        word = _NOT_OPEN.get(inv["status"], f"is {inv['status'].replace('_', ' ')}")
        raise Refusal(f"{inv['number']} {word}, so no reminder can be sent.", "invoice_not_open")
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
    if _active_stop(ctx, "invoice", inv["id"]) is not None:
        raise Refusal(f"Reminders for invoice {inv['number']} are stopped.", "reminder_stopped")
    if _active_stop(ctx, "customer", cust["id"]) is not None:
        raise Refusal(f"Reminders for {cust['name']} are stopped.", "reminder_stopped")
    if not cust["email"]:
        raise Refusal(f"{cust['name']} has no email address on file.", "email_missing",
                      next_action="change_customer")
    smtp_ok, sender, folder_ok = _email_state(ctx)
    if not ((smtp_ok and sender is not None) or folder_ok):
        raise Refusal("Email isn't set up.", "email_not_set_up", next_action="switch_on_plugin")
    total, out = to_decimal(inv["total"]), to_decimal(inv["outstanding"])
    return OnePlan(inv, cust, (ctx.today - inv["due_date"]).days, total, total - out, out,
                   smtp_ok, sender, folder_ok)


def preview_one(ctx: Ctx, inp: SendOne) -> Preview:
    plan = _resolve_one(ctx, inp.invoice)
    inv, cust = plan.invoice, plan.customer
    ccy = inv["currency"]
    sh = Shown(ctx.currency)
    if ccy == ctx.currency:
        total = sh.amount(plan.total)
        paid = sh.amount(plan.paid)
        out = sh.amount(plan.outstanding)
    else:  # a foreign invoice's figures: shown, not recorded
        total, paid, out = fmt(plan.total, ccy), fmt(plan.paid, ccy), fmt(plan.outstanding, ccy)
    sh.line("Invoice", f"{inv['number']} for {customer_label(ctx, cust)}: due {_display(inv['due_date'])} "
                       f"({_late_text(plan.days_late)}). Total {total}, paid {paid}, still to pay {out} {ccy}.")
    sh.line("To", cust["email"])
    subject, body = reminder_email(cust["name"], inv["number"], inv["due_date"], plan.days_late,
                                   plan.total, plan.paid, plan.outstanding, ccy, ctx.company_name)
    sh.line("Email subject", subject)
    for value in body.split("\n"):
        sh.line("Email body", value)
    sh.book("Nothing is posted.")
    sh.title("Send a payment reminder")
    ctx.extra["reminder_one_email"] = (plan.smtp_ok, plan.sender, plan.folder_ok)
    token = _token(inv["id"], inv["status"], plan.outstanding, inv["due_date"], cust["id"], cust["email"],
                   plan.smtp_ok, plan.sender and (plan.sender.from_address, plan.sender.from_name,
                                                  plan.sender.reply_to), plan.folder_ok)
    return Preview(sh.card(), token)


def read_set_one(ctx: Ctx, inp: SendOne) -> list[tuple[str, str]]:
    plan = _resolve_one(ctx, inp.invoice)
    rows: list[tuple[str, str]] = [("company", ctx.company_id), ("sales_invoice", plan.invoice["id"]),
                                   ("party", plan.customer["id"]),
                                   ("plugin_install", "email"),
                                   ("plugin_install", "email_folder")]
    for r in _stop_rows(ctx):
        if r["ended_at"] is None and (r["invoice_id"] == plan.invoice["id"]
                                      or r["customer_id"] == plan.customer["id"]):
            rows.append(("sales_reminder_stop", r["id"]))
    if plan.sender is not None and plan.sender.read_entry is not None:
        rows.append(plan.sender.read_entry)
    return rows


def _one_result(number: str, to: str, outstanding: Decimal, currency: str, ctx: Ctx) -> Result:
    if currency == ctx.currency:
        sh = Shown(ctx.currency)
        out = _money(sh, outstanding, "outstanding", number)
        amounts = sh.amounts
    else:
        out = f"{fmt(outstanding, currency)} {currency}"
        amounts = []
    return Result(f"Sent a payment reminder for {number} to {to}: still to pay {out}.",
                  {"number": number, "to": to}, [out], amounts)


def commit_one(ctx: Ctx, inp: SendOne, key: str) -> Result:
    plan = _resolve_one(ctx, inp.invoice)
    approved = ctx.extra.get("reminder_one_email")
    if approved is None:
        approved = (plan.smtp_ok, plan.sender, plan.folder_ok)

    def check_email() -> None:
        if _email_state(ctx) != approved:
            from erpclaw_core.approvals import _Changed
            raise _Changed()

    check_email()
    smtp_ok, sender, _ = approved
    use_sender = sender if smtp_ok and sender is not None else None
    subject, body = reminder_email(plan.customer["name"], plan.invoice["number"], plan.invoice["due_date"],
                                   plan.days_late, plan.total, plan.paid, plan.outstanding,
                                   plan.invoice["currency"], ctx.company_name)
    check_email()
    oid = outbox.enqueue(ctx, "send_message", plan.customer["email"], subject, body, key,
                         sender=use_sender, attachments=())
    rid = new_id()
    ctx.conn.execute(reminder.insert().values(
        id=rid, company_id=ctx.company_id, invoice_id=plan.invoice["id"], currency=plan.invoice["currency"],
        step_days=None, state="sent", days_late=plan.days_late, outstanding=plan.outstanding,
        outbox_id=oid, operation_key=key, created_at=now()))
    audit(ctx, "send_payment_reminder", "sales_reminder", rid, detail={"invoice": plan.invoice["number"]})
    return _one_result(plan.invoice["number"], plan.customer["email"], plan.outstanding,
                       plan.invoice["currency"], ctx)


def one_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(reminder).where(
        reminder.c.operation_key == key, reminder.c.state == "sent",
        reminder.c.step_days.is_(None))).mappings().first()
    if row is None:
        return None
    row = dict(row)
    inv = dict(ctx.conn.execute(select(t.invoice).where(t.invoice.c.id == row["invoice_id"])).mappings().one())
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == inv["customer_id"])).mappings().one())
    return _one_result(inv["number"], cust["email"], to_decimal(row["outstanding"]), row["currency"], ctx)


# ---------------------------------------------------------------- due_work service (for the daily timer)
def due_work_fn(ctx: Ctx, inp: rec.DueWorkIn) -> dict:
    """Due work for the daily timer: recurring runs and payment
    reminders, under the one service name. With no reminder due, exactly the
    recurring answer."""
    base = rec.due_work_fn(ctx, inp)
    as_of = inp.date or ctx.today
    due, cannot = _due(ctx, as_of)
    found = len(due) + len(cannot)
    if found == 0:
        return base
    count = base["count"]
    if count == 0:
        if found == 1:
            return {"count": 1, "summary": "1 payment reminder is due."}
        return {"count": found, "summary": f"{found} payment reminders are due."}
    first = "1 recurring invoice" if count == 1 else f"{count} recurring invoices"
    second = "1 payment reminder" if found == 1 else f"{found} payment reminders"
    return {"count": count + found, "summary": f"{first} and {second} are due."}


DUE_WORK = Service("due_work", "read", rec.DueWorkIn, rec.DueWorkOut, due_work_fn)


# ---------------------------------------------------------------- contracts
SET_CONTRACT = WriteContract(
    "set_reminder_plan", "sales", "write",
    "Set the company's payment reminder plan: after how many days past the due date each reminder goes.",
    SetPlan, preview=preview_set, commit=commit_set,
    find_by_operation_key=set_by_key, read_set=read_set_set, amounts=(),
    moves_money=False, no_date_reason={"en": "Setting the reminder plan posts nothing to the books."})

STOP_CONTRACT = WriteContract(
    "stop_reminders", "sales", "write",
    "Stop payment reminders for one customer or one invoice.",
    StopReminders, preview=preview_stop, commit=commit_stop,
    find_by_operation_key=stop_by_key, read_set=read_set_target, amounts=(),
    moves_money=False, no_date_reason={"en": "Stopping reminders posts nothing to the books."})

RESUME_CONTRACT = WriteContract(
    "resume_reminders", "sales", "write",
    "Resume payment reminders for one customer or one invoice.",
    ResumeReminders, preview=preview_resume, commit=commit_resume,
    find_by_operation_key=resume_by_key, read_set=read_set_target, amounts=(),
    moves_money=False, no_date_reason={"en": "Resuming reminders posts nothing to the books."})

LIST_DUE_CONTRACT = Contract(
    "list_due_reminders", "sales", "read",
    "List the payment reminders due on or before a date, with the invoices that cannot get one.",
    ListDueReminders, run=list_due, amounts=("total", "outstanding"))

SEND_DUE_CONTRACT = WriteContract(
    "send_due_reminders", "sales", "write",
    "Send the due payment reminders: one card lists each reminder with its exact text.",
    SendDue, preview=preview_send, commit=commit_send,
    find_by_operation_key=send_by_key, read_set=read_set_send, amounts=("outstanding",),
    moves_money=True, no_date_reason={"en": "Sending reminders posts nothing to the books."})

SEND_ONE_CONTRACT = WriteContract(
    "send_payment_reminder", "sales", "write",
    "Send one invoice's payment reminder now, outside the plan.",
    SendOne, preview=preview_one, commit=commit_one,
    find_by_operation_key=one_by_key, read_set=read_set_one, amounts=("outstanding",),
    moves_money=True, no_date_reason={"en": "Sending a reminder posts nothing to the books."})

CONTRACTS = [SET_CONTRACT, STOP_CONTRACT, RESUME_CONTRACT, LIST_DUE_CONTRACT, SEND_DUE_CONTRACT,
             SEND_ONE_CONTRACT]
SERVICES = [DUE_WORK]
