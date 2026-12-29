"""Recurring invoices: schedules, due runs and the batch card.

The dates are anchored, with no drift (end date inclusive; each missed period
its own invoice; one check against duplicates); the options are frequencies,
submit, email, last day of month and pause. Also: a card before each made invoice; all missed
runs on one card at once; "end after N invoices"; the schedule keeps its
own lines.

Schedule data: customer; lines (item, quantity, rate, taxes; at most 20);
currency; discount; frequency (day, week, month, year) and interval (1-12);
start date; end (none, an end date, or a count); month-end flag; submit;
email; attach files; state (active, paused, ended).

Run k (k = 0, 1, 2 ...) has the date start + k x interval. For months and
years: the start's day, or the month's last day if the month is shorter (or
always the last day with the month-end option). For days and weeks: start +
k x interval days or weeks. Never compute run k from run k-1 (no drift).

The runs due on date D: each run k of an active schedule with a run date on
or before D, with no run record yet, and on or before the end date or
within the count. Each made invoice carries its schedule and its run
number, unique together: a second approval never makes a duplicate.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema, field_validator, model_validator
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Integer, String, Table, Text, UniqueConstraint, delete, select)

from erpclaw_core import ledger, outbox
from erpclaw_core import models as m
from erpclaw_core import attachments as core_attachments
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import (ApprovalNeeds, Contract, Input, Preview, Result, Service, ServiceModel, Shown,
                                    WriteContract, state_token)
from erpclaw_core.db import APPEND, Money, MoneyText, Qty, Runtime, metadata, rate_check, scale_check, sign_check
from erpclaw_core.masters import customer_label, find_customer, find_item
from erpclaw_core.money import upper_code, fmt, fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service

from . import discounts as d
from . import price_lists
from . import service as s
from . import stock_sales as ss
from . import tables as t
from . import unit_doubts as ud
from . import unit_words as uw

UNIT_VALUES = ("day", "week", "month", "year")
STATE_VALUES = ("active", "paused", "ended")
RUN_STATE_VALUES = ("made", "skipped")
BATCH_LIMIT = 20


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _amount(table: str, column: str, sign: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


# ---------------------------------------------------------------- tables (owned by sales; the migration makes them)
recurring = Table(
    "sales_recurring", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(30), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("discount_percent", Money, nullable=True),
    Column("discount_amount", MoneyText, nullable=True),
    Column("unit", String(5), nullable=False),
    Column("interval", Integer, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=True),
    Column("max_count", Integer, nullable=True),
    Column("month_end", Boolean, nullable=False, default=False),
    Column("submit", Boolean, nullable=False, default=True),
    Column("email", Boolean, nullable=False, default=False),
    Column("attach_files", Boolean, nullable=False, default=False),
    Column("state", String(6), nullable=False),
    Column("operation_key", String(36), nullable=True),
    Column("update_operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_recurring_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_recurring_company_id"),
    UniqueConstraint("company_id", "number", name="uq_sales_recurring_number"),
    UniqueConstraint("operation_key", name="uq_sales_recurring_operation_key"),
    UniqueConstraint("update_operation_key", name="uq_sales_recurring_update_key"),
    CheckConstraint("unit in ('day','week','month','year')", name="ck_sales_recurring_unit"),
    CheckConstraint("interval >= 1 AND interval <= 12", name="ck_sales_recurring_interval"),
    CheckConstraint("state in ('active','paused','ended')", name="ck_sales_recurring_state"),
    CheckConstraint("(end_date IS NULL OR max_count IS NULL)", name="ck_sales_recurring_end_and_count"),
    CheckConstraint("(max_count IS NULL OR max_count >= 1)", name="ck_sales_recurring_max_count"),
    CheckConstraint("(end_date IS NULL OR end_date >= start_date)", name="ck_sales_recurring_end_before_start"),
    *_amount("sales_recurring", "discount_amount", "positive"),
    CheckConstraint(rate_check("discount_percent"), name="ck_sales_recurring_discount_percent_shape"),
    CheckConstraint("discount_percent IS NULL OR discount_percent::numeric < 100",
                    name="ck_sales_recurring_discount_percent_range"),
    info={"owner": "sales", "runtime": Runtime(
        insert=True, update=("state", "end_date", "max_count", "discount_percent", "discount_amount", "submit",
                             "email", "attach_files", "update_operation_key"))},
)

recurring_line = Table(
    "sales_recurring_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("recurring_id", String(36), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("quantity", Qty, nullable=False),
    Column("rate", Money, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("taxes", Text, nullable=True),
    Column("position", Integer, nullable=False),
    ForeignKeyConstraint(["company_id", "recurring_id"],
                         ["sales_recurring.company_id", "sales_recurring.id"],
                         name="fk_sales_recurring_line_recurring"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_sales_recurring_line_item"),
    UniqueConstraint("company_id", "id", name="uq_sales_recurring_line_company_id"),
    UniqueConstraint("company_id", "recurring_id", "position", name="uq_sales_recurring_line_position"),
    CheckConstraint(rate_check("quantity"), name="ck_sales_recurring_line_quantity"),
    CheckConstraint(rate_check("rate"), name="ck_sales_recurring_line_rate"),
    CheckConstraint("position >= 1", name="ck_sales_recurring_line_position"),
    *_amount("sales_recurring_line", "amount", "positive"),
    info={"owner": "sales", "runtime": Runtime(insert=True, delete=True)},
)

run = Table(
    "sales_recurring_run", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("recurring_id", String(36), nullable=False),
    Column("run_no", Integer, nullable=False),
    Column("run_date", Date, nullable=False),
    Column("state", String(7), nullable=False),
    Column("invoice_id", String(36), nullable=True),
    Column("operation_key", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "recurring_id"],
                         ["sales_recurring.company_id", "sales_recurring.id"],
                         name="fk_sales_recurring_run_recurring"),
    ForeignKeyConstraint(["company_id", "invoice_id"],
                         ["sales_invoice.company_id", "sales_invoice.id"],
                         name="fk_sales_recurring_run_invoice"),
    UniqueConstraint("company_id", "id", name="uq_sales_recurring_run_company_id"),
    UniqueConstraint("company_id", "recurring_id", "run_no", name="uq_sales_recurring_run_no"),
    UniqueConstraint("invoice_id", name="uq_sales_recurring_run_invoice"),
    CheckConstraint("state in ('made','skipped')", name="ck_sales_recurring_run_state"),
    CheckConstraint("run_no >= 0", name="ck_sales_recurring_run_no"),
    CheckConstraint("(state = 'skipped' AND invoice_id IS NULL) OR (state = 'made' AND invoice_id IS NOT NULL)",
                    name="ck_sales_recurring_run_invoice_state"),
    info={"owner": "sales", "runtime": APPEND},
)

# The link back from a made invoice to its run (the migration adds the
# column; tables.py is unchanged here, so the column is declared
# here at import). No database foreign key: the invoice and its run
# insert in either order with ids made up front.
if "recurring_run_id" not in t.invoice.c:
    t.invoice.append_column(Column("recurring_run_id", String(36), nullable=True))
    t.invoice.append_constraint(UniqueConstraint("recurring_run_id", name="uq_sales_invoice_recurring_run"))
# Rebind the module's own tables through an import: the runtime-role
# scanner resolves imported names, not module-level assignments, so the
# updates and the delete below would otherwise read as unknown writes.
from erpclaw_sales.recurring import recurring, recurring_line, run  # noqa: F401,E402,F811


# ---------------------------------------------------------------- dates (anchored, no drift)
def run_date(start: date, unit: str, interval: int, k: int, month_end: bool = False) -> date:
    """Run k's date (k = 0, 1, 2 ...): start + k x interval, anchored on the
    start, never on run k-1. Months and years keep the start's day, or the
    month's last day when shorter; with month_end, always the last day."""
    if unit == "day":
        return start + timedelta(days=k * interval)
    if unit == "week":
        return start + timedelta(weeks=k * interval)
    if unit == "month":
        month = start.month - 1 + k * interval
        year, month = start.year + month // 12, month % 12 + 1
        if month_end:
            return date(year, month, calendar.monthrange(year, month)[1])
        return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
    if unit == "year":
        year = start.year + k * interval
        if month_end:
            return date(year, start.month, calendar.monthrange(year, start.month)[1])
        return date(year, start.month, min(start.day, calendar.monthrange(year, start.month)[1]))
    raise ValueError(f"unknown unit {unit!r}")


def _stored_taxes(raw) -> list:
    """A stored line's taxes: JSON, one entry for each, {"id": a tax rate} or, on a line saved before lines kept
    ids, the name as said."""
    if not raw:
        return []
    try:
        held = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return [n for n in held if isinstance(n, dict) or isinstance(n, str) and n.strip()]


def _usable_names(ctx: Ctx, day: date, usable_only: bool = True) -> list[str] | None:
    """The sales taxes that can be used on a day, or all of them by name; None with the tax plugin off."""
    try:
        return call_service(ctx, "sales", "tax.choices_on", {
            "date": day.isoformat(), "side": "sale", "usable_only": usable_only})["names"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None


def _spelled(name: str, usable: list[str], known: list[str]) -> str | None:
    """The usable tax with this name, ignoring case and spaces; no looser match. When the name's own spelling is
    not a usable tax and a tax that cannot be used fits it too, no tax is taken: the name may mean that one."""
    def key(text: str) -> str:
        return "".join(text.casefold().split())

    same = [one for one in usable if key(one) == key(name)]
    own = next((one for one in same if one.casefold() == name.casefold()), None)
    if own is not None or any(key(one) == key(name) for one in known if one not in usable):
        return own
    return same[0] if same else None


def _tax_names(ctx: Ctx, raw, day: date) -> list[str]:
    """A stored line's taxes by the names they have today, so a renamed tax stays on its line. A stored name is
    spelled as the tax usable on the day."""
    held = _stored_taxes(raw)
    ids = sorted({n["id"] for n in held if isinstance(n, dict)})
    names = {}
    if ids:
        names = {row["id"]: row["name"]
                 for row in call_service(ctx, "sales", "tax.rates_by_id", {"rate_ids": ids})["rows"]}
    by_name = any(isinstance(n, str) for n in held)
    usable = by_name and _usable_names(ctx, day) or []
    known = by_name and _usable_names(ctx, day, usable_only=False) or []
    return [names[n["id"]] if isinstance(n, dict) else _spelled(n.strip(), usable, known) or n.strip()
            for n in held]


def _unusable_tax(ctx: Ctx, customer_id: str, raw, day: date) -> str | None:
    """The first kept tax that cannot be used on the day, whether kept by id or by name: another tax with a near
    name must never stand in for it. With the tax plugin off the tax service refuses in its own words, and an
    exempt customer takes no tax at all."""
    held = _stored_taxes(raw)
    usable = _usable_names(ctx, day) if held else None
    if usable is None:
        return None
    found = next((name for name in _tax_names(ctx, raw, day) if name not in usable), None)
    if found is None or _takes_no_tax(ctx, customer_id, found, day):
        return None
    return found


def _takes_no_tax(ctx: Ctx, customer_id: str, name: str, day: date) -> bool:
    """Whether the customer is exempt: the tax service then works out nothing for a named tax."""
    try:
        out = call_service(ctx, "sales", "tax.compute", {
            "customer_id": customer_id, "document": "invoice", "date": day.isoformat(), "currency": ctx.currency,
            "lines": [{"line": 1, "net": "1", "quantity": "1", "taxes": [name]}]})
    except Refusal:
        return False
    return not out["lines"][0]["taxes"]


def _unusable_words(name: str, day: date) -> str:
    return f"{name}, which is switched off or not valid on {day:%d %b %Y}"


def _run_tax_words(item_name: str, name: str, day: date) -> str:
    return f"{item_name} has the tax {_unusable_words(name, day)}; change the schedule's taxes"


def _kept_tax_names(ctx: Ctx, customer_id: str, stored: list[dict], lines: list[tuple], items: list,
                    day: date) -> tuple[list, list, list]:
    """Each new line's tax names, the lines whose names are kept, and for each line whether its words are "no tax":
    those named, and for a line that names none the taxes of the schedule's lines of the same item. When those
    differ the books cannot say which the new line takes, so it is asked. An item new to the schedule keeps
    nothing, so its tax is chosen as when a schedule is made. A kept line that stored "no tax" with a known reason
    keeps it; one that stored nothing, and nobody knows why, is chosen again."""
    out, kept, no_tax = [], [], []
    for k, ((item, _), sent) in enumerate(zip(lines, items)):
        if sent.taxes is not None:
            out.append([n.strip() for n in sent.taxes if n.strip()])
            no_tax.append(sent.taxes == [])
            continue
        was = [ln for ln in stored if ln["item_id"] == item["id"]]
        held = [sorted(_tax_names(ctx, ln["taxes"], day)) for ln in was]
        if any(names != held[0] for names in held):
            said = "; ".join(sorted({", ".join(names) or "none" for names in held}))
            raise Refusal(f"{item['name']} is on lines with different taxes ({said}). Name the taxes for this "
                          "line, or [] for none.", "taxes_ambiguous", field=f"items.{k}.taxes")
        if not was:
            out.append([])
            no_tax.append(False)
            continue
        name = _unusable_tax(ctx, customer_id, was[0]["taxes"], day)
        if name is not None:
            raise Refusal(f"The {item['name']} line has the tax {_unusable_words(name, day)}. Name the taxes for "
                          "this line, or [] for none.", "kept_tax_unusable", field=f"items.{k}.taxes")
        out.append(_tax_names(ctx, was[0]["taxes"], day))
        no_tax.append(not out[-1] and _no_tax_known(was[0]["taxes"]))
        if out[-1]:
            kept.append(k)
    return out, kept, no_tax


def _no_tax_known(raw) -> bool:
    """Whether a stored line says "no tax" with a reason the books know: the empty list. A line that stored nothing
    is a line whose reason nobody knows (a schedule from before the books kept reasons, or no tax was chosen)."""
    return raw is not None and raw.strip() != "" and not _stored_taxes(raw)


# where an empty tax comes from, when the books know why: the words were "no tax", the item holds no tax, or the
# normal tax of the books is "no tax". Any other empty tax has no reason that anybody knows.
KNOWN_NO_TAX = ("no_tax", "item", "books")


def _tax_text(names: list[str] | None, slot=None, source: str | None = None) -> str | None:
    """A line's taxes as stored: the ids of the taxes worked out for it, or the names when none were. When no tax
    stands, "[]" says "no tax" and is kept only for a reason that is known (`source`); else nothing is stored, and
    a run says that nobody knows why."""
    if slot is not None and slot.taxes:
        return json.dumps([{"id": item["tax_id"]} for item in slot.taxes])
    cleaned = [n.strip() for n in (names or []) if isinstance(n, str) and n.strip()]
    if cleaned:
        return json.dumps(cleaned)
    return "[]" if source in KNOWN_NO_TAX else None


@dataclass
class KeptTax:
    """The tax of a schedule's lines as its card shows it, and as each line stores it. A customer who is exempt
    pays no tax now, but the lines store the tax that would hold without the exemption (`later`, by name), so a
    run after the exemption ends charges it."""
    tax: s.InvoiceTax
    stored: list
    later: list[str]
    holding: s.InvoiceTax | None = None  # for an exempt customer: the tax that the lines store, with its words


def _hold_for_nobody(ctx: Ctx, priced: list, day: date, discounted: list, names: list[list[str]], currency: str,
                     facts: s.TaxFacts | None) -> s.InvoiceTax:
    """The tax that would hold without the exemption. When one tax cannot be used, the lines are planned one by
    one: a line whose tax cannot be used keeps what was named for it, as a schedule of an exempt customer always
    has, and the other lines keep the tax that they would take."""
    try:
        return s.plan_invoice_tax(ctx, None, priced, day, discounted, names, currency, facts)
    except Refusal:
        pass
    by_no: dict = {}
    ask: list = []
    tell: list = []
    rows: list = []
    sources: list = []
    for k, (one, net, line_names) in enumerate(zip(priced, discounted, names)):
        alone = None if facts is None else s.TaxFacts([facts.no_tax[k]], [facts.price_from[k]], facts.kept_from)
        try:
            plan = s.plan_invoice_tax(ctx, None, [one], day, [net], [line_names], currency, alone)
        except Refusal:
            sources.append(None)
            continue
        by_no[k + 1] = plan.by_no.get(1) or s.TaxedLine(Decimal(0), [])
        if plan.notes is not None:
            ask += [w for w in plan.notes.ask if w not in ask]
            tell += [w for w in plan.notes.tell if w not in tell]
            rows += [r for r in plan.notes.rows if r not in rows]
            sources += plan.notes.sources
        else:
            sources.append(None)
    return s.InvoiceTax(by_no, [], Decimal(0), Decimal(0), Decimal(0), True, [], [],
                        s.TaxNotes(ask, tell, rows, sources))


def _plan_kept_tax(ctx: Ctx, customer: dict, priced: list, day: date, discounted: list, names: list[list[str]],
                   currency: str, facts: s.TaxFacts | None, kept_lines: tuple | list = ()) -> KeptTax:
    """The tax of the lines through the one function of the invoices, and the text each line stores. For an
    exempt customer the card has no tax, and the lines store what the books would choose for nobody; the words of
    that choice are heard too, and a tax that cannot be used refuses as it does for a customer who is not exempt.
    A kept line was not named by the person, so the exemption does not answer it."""
    tax = s.plan_invoice_tax(ctx, customer["id"], priced, day, discounted, names, currency, facts)
    exempt = tax.notes is not None and "exempt" in tax.notes.sources
    holding, later = tax, []
    if exempt:
        if kept_lines:
            sent = [[] if k in kept_lines else line_names for k, line_names in enumerate(names)]
            tax = s.plan_invoice_tax(ctx, customer["id"], priced, day, discounted, sent, currency, facts)
        holding = _hold_for_nobody(ctx, priced, day, discounted, names, currency, facts)
        later = sorted({item["name"] for slot in holding.by_no.values() for item in slot.taxes})
    stored = []
    sources = holding.notes.sources if holding.notes is not None else []
    for pos, line_names in enumerate(names, 1):
        stored.append(_tax_text(line_names, holding.by_no.get(pos), sources[pos - 1] if pos <= len(sources) else None))
    return KeptTax(tax, stored, later, holding if exempt else None)


def _tax_word_texts(tax: s.InvoiceTax | None) -> list[str]:
    """The words about the choice of the tax, for the state a card was made from."""
    notes = tax.notes if tax is not None else None
    return [] if notes is None else [w["text"] for w in (*notes.ask, *notes.tell)] + [r[1] for r in notes.rows]


def find_recurring(ctx: Ctx, said: str) -> dict:
    """A schedule by its number (REC-2026-00001), exact or by tail digits."""
    s_ = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(recurring).where(
        recurring.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == s_]
    if exact:
        return exact[0]
    tail = [r for r in rows if s_.isdigit() and r["number"].endswith(f"-{int(s_):05d}")]
    if len(tail) == 1:
        return tail[0]
    numbers = sorted(r["number"] for r in rows)
    if len(tail) > 1:
        raise Refusal(f"More than one recurring invoice ends in {said}: "
                      f"{', '.join(r['number'] for r in tail)}. Which one?",
                      "recurring_unknown", options=[r["number"] for r in tail], field="recurring",
                      choices=[{"label": r["number"], "ref": {"recurring": r["number"]}} for r in tail])
    raise Refusal(f"I can't find a recurring invoice '{said}'.", "recurring_unknown",
                  options=numbers[:5], field="recurring",
                  choices=[{"label": n, "ref": {"recurring": n}} for n in numbers[:5]])


def schedule_lines(ctx: Ctx, recurring_id: str) -> list[dict]:
    """A schedule's lines in position order."""
    return [dict(r) for r in ctx.conn.execute(select(recurring_line).where(
        recurring_line.c.company_id == ctx.company_id,
        recurring_line.c.recurring_id == recurring_id).order_by(
        recurring_line.c.position)).mappings()]


def run_records(ctx: Ctx, recurring_id: str) -> dict[int, dict]:
    """A schedule's runs by run number."""
    return {r["run_no"]: dict(r) for r in ctx.conn.execute(select(run).where(
        run.c.company_id == ctx.company_id, run.c.recurring_id == recurring_id)).mappings()}


def due_run_nos(sched: dict, as_of: date, records: dict[int, dict]) -> list[int]:
    """Run numbers due on or before `as_of`: active only, no record yet, on
    or before the end date and within the count."""
    if sched["state"] != "active":
        return []
    out: list[int] = []
    k = 0
    while True:
        day = run_date(sched["start_date"], sched["unit"], sched["interval"], k, bool(sched["month_end"]))
        if day > as_of:
            break
        if sched["end_date"] is not None and day > sched["end_date"]:
            break
        if sched["max_count"] is not None and k >= sched["max_count"]:
            break
        if k not in records:
            out.append(k)
        k += 1
        if k > 5000:  # a schedule never holds more runs than this; a guard, not a limit
            break
    return out


def next_run(sched: dict, records: dict[int, dict], as_of: date | None = None) -> tuple[int, date] | None:
    """The next run without a record (the earliest due when some are due,
    else the earliest future one), within the end and the count. An ended
    schedule has no next run; a paused one keeps its own."""
    if sched.get("state") == "ended":
        return None
    k = 0
    while True:
        day = run_date(sched["start_date"], sched["unit"], sched["interval"], k, bool(sched["month_end"]))
        if sched["end_date"] is not None and day > sched["end_date"]:
            return None
        if sched["max_count"] is not None and k >= sched["max_count"]:
            return None
        if k not in records:
            return k, day
        k += 1
        if k > 5000:
            return None


def posting_date(ctx: Ctx, run_day: date) -> date | None:
    """The invoice date for a run: the run date when its period is open,
    else the first open date after it; None when no open period follows."""
    try:
        ledger.open_period(ctx, run_day)
        return run_day
    except Refusal as exc:
        if exc.code == "no_period":
            return None
        if exc.code != "period_closed":
            raise
    row = ctx.conn.execute(select(m.fiscal_period.c.start_date).where(
        m.fiscal_period.c.company_id == ctx.company_id,
        m.fiscal_period.c.status == "open",
        m.fiscal_period.c.start_date > run_day).order_by(
        m.fiscal_period.c.start_date).limit(1)).first()
    return row[0] if row else None


def _customer_name(ctx: Ctx, customer_id: str) -> str:
    return ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id)).scalar_one()


def _email_state(ctx: Ctx):
    """The mail setup a run depends on: the SMTP path (send slot + sender)
    and the folder path. Either sends; a missing sender switches off email,
    not the invoice."""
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


def _never_sent(ctx: Ctx, state) -> bool:
    """Whether a run's mail would be stored as not sent in these books."""
    smtp_ok, sender, _ = state
    return outbox.never_sent(ctx.conn, sender if smtp_ok else None)


def _no_sender_warning(ctx: Ctx, then: str) -> str:
    """A card's words for a schedule or a run whose mail would not be sent."""
    return f"No email goes out: these books have no email sender. {outbox.way_to_email(ctx.conn, then)}."


def _no_float(v):
    if isinstance(v, (float, bool)):
        raise ValueError("amounts and quantities must be exact (text or integer), never floating point")
    return v


Number = Annotated[Decimal, BeforeValidator(_no_float),
                        Field(gt=0, max_digits=18, decimal_places=4),
                        WithJsonSchema({"type": "number", "exclusiveMinimum": 0})]

STATED_RATE_MAX_LIST_FACTOR = Decimal("10")
STATED_RATE_CEILING = Decimal("1000000.00")


class RecurringItem(Input):
    item: str = Field(description="Item name exactly as the owner said it.", max_length=200)
    quantity: Number = Field(description=uw.QUANTITY_FIELD)
    unit: str | None = Field(default=None, max_length=20, exclude_if=ss.not_named, description=uw.UNIT_FIELD)
    rate: Number | None = Field(
        default=None, description="The price the owner said for one of the line's unit, in the schedule currency. "
        "Leave out when the owner named no price: the engine fills in the list price.")
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description="The taxes on this line, each exactly as the owner said it. "
        "Leave out when the owner named no tax: on a change an item already billed keeps its taxes. [] for none.")

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        return [] if value == [] else s.named_taxes(value)


class CreateRecurring(Input):
    customer: str | None = Field(
        default=None, max_length=200,
        description="Customer name exactly as the owner said it. "
        "Leave out only with from_invoice: the engine fills in that invoice's customer.")
    items: list[RecurringItem] | None = Field(
        default=None, min_length=1, max_length=20,
        description="The lines to bill each time. Leave out only with from_invoice.")
    from_invoice: str | None = Field(
        default=None, max_length=30,
        description="An invoice number whose lines to copy, e.g. INV-2026-00007. "
        "Leave out when the owner named the lines.")
    currency: Annotated[str | None, BeforeValidator(upper_code)] = Field(
        default=None, min_length=3, max_length=3,
        description="The schedule currency, e.g. EUR. Leave empty for books currency.")
    discount_percent: d.Percent | None = Field(default=None, description="Percent off the invoice total, e.g. 10.")
    discount_amount: d.DiscountText | None = Field(default=None, description="Fixed amount off the total.")
    unit: Literal["day", "week", "month", "year"] = Field(description="How often: day, week, month or year.")
    interval: int = Field(default=1, ge=1, le=12, description="Every how many units, 1 to 12.")
    start_date: date | None = Field(default=None, description="The first run date (ISO). Leave out for today.")
    end_date: date | None = Field(default=None, description="The last run date, inclusive. Leave out for no end date.")
    max_count: int | None = Field(default=None, ge=1, description="End after this many invoices. Leave out for no count.")
    month_end: bool = Field(default=False, description="True only when the owner said the last day of the month.")
    submit: bool = Field(default=True, description="False only if the owner asked for drafts.")
    email: bool = Field(default=False, description="True when the owner says to email each invoice to the customer.")
    attach_files: bool = Field(default=False, description="True when the owner says each invoice carries files.")

    @model_validator(mode="after")
    def _lines_or_source(self):
        if bool(self.items) == bool(self.from_invoice):
            raise ValueError("a schedule names its items, or the invoice it copies, not both")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A schedule posts nothing until its runs are made."""
        return True


@dataclass
class RecurringPlan:
    customer: dict
    lines: list[tuple[dict, Decimal]]
    rates: list[Decimal]
    priced: list
    net: Decimal
    discount_percent: Decimal | None
    discount_amount: Decimal | None
    total: Decimal
    tax: s.InvoiceTax | None
    currency: str
    discounted: list
    source_invoice: dict | None = None
    filled_rates: list[bool] | None = None
    filled_customer: bool = False
    start_date: date | None = None
    kept: KeptTax | None = None


def _create_start(ctx: Ctx, inp: CreateRecurring) -> date:
    """The first run date: what was sent, or today when left out."""
    return inp.start_date or ctx.today


def _check_end(inp, start: date) -> None:
    if inp.end_date is not None and inp.max_count is not None:
        raise Refusal("Give either an end date or a count, not both.", "end_and_count")
    if inp.end_date is not None and inp.end_date < start:
        raise Refusal(f"The end date ({inp.end_date.isoformat()}) is before the start date "
                      f"({start.isoformat()}).", "end_before_start", field="end_date")


def _resolve_currency(ctx: Ctx, sent: str | None, fallback: str | None = None) -> str:
    code = sent.strip().upper() if isinstance(sent, str) and sent.strip() else None
    code = code or fallback or ctx.currency
    if ctx.conn.execute(select(m.currency.c.code).where(m.currency.c.code == code)).first() is None:
        raise Refusal(f"ERPClaw knows no currency {code}.", "unknown_currency", field="currency")
    return code


def _copy_lines(ctx: Ctx, inv: dict) -> tuple[list[tuple[dict, Decimal]], list[Decimal], list[list[str]]]:
    """An invoice's lines as a schedule's: item, quantity, rate and tax names."""
    lines = s.invoice_lines(ctx, inv["id"])
    if not lines:
        raise Refusal(f"{inv['number']} has no lines to copy.", "invoice_unknown")
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_([ln["item_id"] for ln in lines]))).mappings()}
    stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
    out, rates, taxes = [], [], []
    for ln in lines:
        item = items.get(ln["item_id"])
        if item is None:
            raise Refusal("An item on that invoice no longer exists.", "item_unknown")
        out.append((item, to_decimal(ln["quantity"])))
        rates.append(to_decimal(ln["rate"]))
        slot = stored.by_no.get(ln["line_no"]) if stored is not None else None
        taxes.append([item["name"] for item in slot.taxes] if slot is not None else [])
    return out, rates, taxes


def _create_in_stock_units(ctx: Ctx, inp: CreateRecurring) -> tuple[CreateRecurring, list]:
    """The schedule as every later step reads it: each line said in a unit put into the item's stock unit, once,
    here, so that the schedule keeps its lines in stock units; and beside it what each line said, for the card."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    currency = inp.currency.strip().upper() if isinstance(inp.currency, str) and inp.currency.strip() else ctx.currency
    lines, said = uw.in_stock_units(ctx, inp.items, currency)
    return inp.model_copy(update={"items": lines}), said


def _change_in_stock_units(ctx: Ctx, inp: "ChangeRecurring") -> tuple["ChangeRecurring", list]:
    """The change as every later step reads it: each line said in a unit put into the item's stock unit, once, here,
    in the schedule's currency; and beside it what each line said, for the card."""
    if not inp.items or not any(li.unit for li in inp.items):
        return inp, [None] * len(inp.items or [])
    lines, said = uw.in_stock_units(ctx, inp.items, find_recurring(ctx, inp.recurring)["currency"])
    return inp.model_copy(update={"items": lines}), said


def _filled_rate(sh: Shown, k: int, p, said, currency: str) -> bool:
    """The filled-in price of a line sent with no price, in the unit of the line, as the field `rate` reads it: for a
    line said in a unit, the list price of one of that unit (none when it has no exact form). Whether one came."""
    price = p.rate if said is None else said.unit_price(p.rate)
    if price is None:
        return False
    rate = fmt_rate(price, currency).replace(",", "")
    of = "" if said is None else f" of one {said.unit}"
    sh.filled(f"items.{k}.rate", rate, "list_price",
              f"{rate}: you did not send items.{k}.rate, and the {p.price_list or 'list'} price{of} is {rate}.")
    return True


def _resolve_create(ctx: Ctx, inp: CreateRecurring) -> RecurringPlan:
    """Everything a schedule will store, worked out from the books."""
    start = _create_start(ctx, inp)
    _check_end(inp, start)
    source = (s.find_invoice(ctx, inp.from_invoice, field="from_invoice")
              if inp.from_invoice else None)
    if source is not None:
        if inp.customer:
            cust = find_customer(ctx, inp.customer)
        else:
            cust = dict(ctx.conn.execute(select(m.party).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.id == source["customer_id"])).mappings().one())
        filled_customer = not bool(inp.customer)
    else:
        if not inp.customer:
            raise Refusal("Which customer?", "customer_missing", field="customer")
        cust = find_customer(ctx, inp.customer)
        filled_customer = False
    inv_ccy = _resolve_currency(ctx, inp.currency, source["currency"] if source else None)
    home = inv_ccy == ctx.currency
    if source is not None:
        lines, rates, tax_names = _copy_lines(ctx, source)
        filled_rates = [False] * len(lines)
        listed = [None] * len(lines)  # a copy keeps the rates of the invoice it copies
    else:
        listed = []
        assert inp.items is not None
        lines = [(find_item(ctx, li.item), to_decimal(li.quantity)) for li in inp.items]
        rates, filled_rates, tax_names = [], [], []
        for (item, _), li in zip(lines, inp.items):
            if li.rate is None:
                if not home:
                    # set after priced count known; field path needs the index
                    k = len(rates)
                    raise Refusal(f"Name the rate for {item['name']} in {inv_ccy}.", "rate_missing",
                                  field=f"items.{k}.rate")
                rate, by = price_lists.list_rate(ctx, cust["id"], item["id"])  # the one rule of price_lines
                rates.append(rate)
                listed.append(by)
                filled_rates.append(True)
            else:
                rates.append(to_decimal(li.rate))
                listed.append(None)
                filled_rates.append(False)
            tax_names.append([n.strip() for n in (li.taxes or []) if n.strip()])
    ss.guard(ctx, [item for item, _ in lines])
    if home and source is None:
        shown = Shown(ctx.currency)
        for (item, _), rate in zip(lines, rates):
            list_rate = price_lists.list_rate(ctx, cust["id"], item["id"])[0]
            if rate > STATED_RATE_CEILING:
                raise Refusal(f"The stated rate {shown.unit_price(rate)} exceeds the permitted ceiling of "
                              f"{shown.unit_price(STATED_RATE_CEILING)}; the list rate is "
                              f"{shown.unit_price(list_rate)}.", "rate_excessive")
            if rate > list_rate * STATED_RATE_MAX_LIST_FACTOR:
                raise Refusal(f"The stated rate {shown.unit_price(rate)} exceeds the permitted limit for the "
                              f"list rate {shown.unit_price(list_rate)}.", "rate_excessive")
    priced, net = s.price_lines(ctx, lines, rates, inv_ccy)
    for p, by in zip(priced, listed):
        p.price_list = by  # the list that gave a filled rate: the card names it
    if home:
        dpct, damt, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
    else:
        dpct, damt, total = s.creation_discount_ccy(ctx, net, inp.discount_percent, inp.discount_amount, inv_ccy)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
    # a new schedule chooses the tax of each line as an invoice does: the words, else the item, else the books. A
    # copy names the taxes its invoice charged, and its rates are stated
    if source is not None:
        facts = s.TaxFacts([False] * len(priced), ["said"] * len(priced))
    else:
        assert inp.items is not None
        facts = s.TaxFacts([li.taxes == [] for li in inp.items],
                           ["said" if li.rate is not None else ("listed" if p.price_list else "own")
                            for li, p in zip(inp.items, priced)])
    kept = _plan_kept_tax(ctx, cust, priced, start, discounted, tax_names, inv_ccy, facts)
    tax = kept.tax
    if tax.by_tax:
        total = tax.total
    if inp.email and not cust["email"]:
        raise Refusal(f"{cust['name']} has no email address on file.", "email_missing",
                      next_action="change_customer")
    return RecurringPlan(cust, lines, rates, priced, net, dpct, damt, total, tax, inv_ccy, discounted, source,
                         filled_rates, filled_customer, start, kept)


def _first_dates(inp=None, sched_like: dict | None = None, start=None, unit=None, interval=None,
                 month_end=None, end_date=None, max_count=None) -> list[date]:
    if inp is not None:
        start = inp.start_date if inp.start_date is not None else start
        unit, interval = inp.unit, inp.interval
        month_end, end_date, max_count = inp.month_end, inp.end_date, inp.max_count
    elif sched_like is not None:
        start, unit, interval = sched_like["start_date"], sched_like["unit"], sched_like["interval"]
        month_end = bool(sched_like["month_end"])
        end_date, max_count = sched_like["end_date"], sched_like["max_count"]
    out: list[date] = []
    for k in range(3):
        if max_count is not None and k >= max_count:
            break
        day = run_date(start, unit, interval, k, bool(month_end))
        if end_date is not None and day > end_date:
            break
        out.append(day)
    return out


def _freq_text(unit: str, interval: int, month_end: bool = False) -> str:
    base = {"day": "daily", "week": "weekly", "month": "monthly", "year": "yearly"}[unit]
    if interval == 1:
        text = base
    elif unit == "day":
        text = f"every {interval} days"
    elif unit == "week":
        text = f"every {interval} weeks"
    elif unit == "month":
        text = f"every {interval} months"
    else:
        text = f"every {interval} years"
    return f"{text}, on the last day of the month" if month_end and unit in ("month", "year") else text


def _tax_rows(sh: Shown, tax, home: bool, currency: str) -> None:
    """The taxes of the card, a tax of 0% too, and the words of the choice: what asks as a warning, what is told
    and the reason of a line without a tax as rows."""
    rows = s.by_tax_rows(tax) if tax.by_no else []
    for item in rows:
        if home:
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
        else:
            sh.line("Tax", f"{item['name']} on {fmt(item['base'], currency)} = {fmt(item['amount'], currency)}")
    s.show_tax_asks(sh, tax.notes, home=home, currency=currency)
    s.show_tax_notes(sh, tax.notes, home=home, currency=currency)
    if rows:
        sh.line("Tax note", "Tax is computed again at each run.")


def _kept_for_later(sh: Shown, kept: KeptTax | None, customer: str, home: bool = True,
                    currency: str | None = None) -> None:
    """A customer who is exempt: the taxes that the lines keep are not charged until the exemption ends, and the
    words of the choice of those taxes are heard as they are for a customer who is not exempt."""
    if kept is None or kept.holding is None:
        return
    if kept.later:
        names = s._and_list(kept.later)
        one = len(kept.later) == 1
        sh.line("Tax note", f"{names} {'is' if one else 'are'} kept for later. {'It is' if one else 'They are'} not "
                            f"charged while {customer} is exempt.")
    s.show_tax_asks(sh, kept.holding.notes, home=home, currency=currency)
    s.show_tax_notes(sh, kept.holding.notes, home=home, currency=currency)


def _same_schedule(ctx: Ctx, customer_id: str, currency: str, lines_total: Decimal) -> dict | None:
    """The oldest schedule of this customer that is not ended and holds lines of the same total in the same
    currency, or None. It is a word for the card, nothing more. The lines are added up here, in exact decimals."""
    rows = ctx.conn.execute(
        select(recurring).where(recurring.c.company_id == ctx.company_id,
                                recurring.c.customer_id == customer_id, recurring.c.currency == currency,
                                recurring.c.state != "ended")
        .order_by(recurring.c.created_at, recurring.c.number)).mappings().all()
    for row in rows:
        amounts = ctx.conn.execute(select(recurring_line.c.amount).where(
            recurring_line.c.recurring_id == row["id"])).scalars().all()
        total = sum((to_decimal(a) for a in amounts), Decimal("0"))
        if total == lines_total:
            return {**row, "total": total}
    return None


def preview_create(ctx: Ctx, inp: CreateRecurring) -> Preview:
    inp, said = _create_in_stock_units(ctx, inp)
    plan = _resolve_create(ctx, inp)
    said = said if inp.items else [None] * len(plan.priced)
    cust, priced, total = plan.customer, plan.priced, plan.total
    inv_ccy, home = plan.currency, plan.currency == ctx.currency
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    if plan.source_invoice is not None:
        sh.line("Copies", plan.source_invoice["number"])
    for k, p in enumerate(priced):
        if home:
            value = f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}"
        else:
            value = (f"{fmt_qty(p.quantity)} x {p.item['name']} @ {fmt_rate(p.rate, inv_ccy)} = "
                     f"{fmt(p.amount, inv_ccy)} {inv_ccy}")
        if said[k] is not None:  # a line said in a unit ends with its count and its price as said
            value = uw.with_unit_words(ctx, sh, value, p.item, p.quantity, None, said[k], p.rate, inv_ccy,
                                           p.amount)
        sh.line("Item", value)
        if plan.filled_rates and plan.filled_rates[k]:
            _filled_rate(sh, k, p, said[k], ctx.currency)
            price_lists.card_list_filled(sh, k, p.price_list, cust["name"])
    if plan.discount_amount:
        if home:
            d.card_net_discount(sh, plan.net, plan.discount_percent, plan.discount_amount)
        else:
            sh.line("Net", f"{fmt(plan.net, inv_ccy)} {inv_ccy}")
            text = f"{fmt(plan.discount_amount, inv_ccy)} {inv_ccy}"
            if plan.discount_percent is not None:
                text += f" ({fmt_qty(plan.discount_percent)}%)"
            sh.line("Discount", text)
    if home:
        sh.line("Total", _money(sh, total))
    else:
        sh.line("Total", f"{fmt(total, inv_ccy)} {inv_ccy}")
        sh.line("Rate", "Looked up again at each run.")
    _tax_rows(sh, plan.tax, home, inv_ccy)
    _kept_for_later(sh, plan.kept, cust["name"], home, inv_ccy)
    # a line with no unit whose count or price looks like cases: a warning when the schedule is made, never in a run
    if inp.items:
        ud.show(sh, ud.find(ctx, cust["id"], [ud.Line(p.item, p.quantity, li.rate, said[k])
                                              for k, (p, li) in enumerate(zip(priced, inp.items))], inv_ccy))
    sh.line("Frequency", _freq_text(inp.unit, inp.interval, inp.month_end))
    start = plan.start_date or ctx.today
    sh.line("Start", f"{start:%d %b %Y}")
    if inp.end_date is not None:
        sh.line("End", f"{inp.end_date:%d %b %Y} (inclusive)")
    elif inp.max_count is not None:
        sh.line("End", f"After {inp.max_count} invoice{'s' if inp.max_count != 1 else ''}")
    else:
        sh.line("End", "Never")
    first = _first_dates(start=start, unit=inp.unit, interval=inp.interval, month_end=inp.month_end,
                         end_date=inp.end_date, max_count=inp.max_count)
    sh.line("First runs", ", ".join(f"{day:%d %b %Y}" for day in first) if first else "None")
    sh.line("Invoices", "Submitted" if inp.submit else "Draft")
    if inp.email:
        sh.line("Email", f"Yes, to {cust['email']}")
    else:
        sh.line("Email", "No")
    if not inp.submit and inp.email:
        sh.warning("Drafts are not emailed: no email goes out until the invoice is submitted.")
    elif inp.email and _never_sent(ctx, _email_state(ctx)):
        sh.warning(_no_sender_warning(ctx, "later runs email their invoices"))
    sh.line("Attach files", "Yes" if inp.attach_files else "No")
    if plan.filled_customer and plan.source_invoice is not None:
        sh.filled("customer", cust["name"], "from_invoice",
                  f"{cust['name']}: you did not send customer, and it is that invoice's customer.")
    if inp.currency is None and plan.source_invoice is not None and plan.currency != ctx.currency:
        sh.filled("currency", plan.currency, "from_invoice",
                  f"{plan.currency}: you did not send currency, and it is that invoice's currency.")
    if inp.start_date is None:
        iso = start.isoformat()
        sh.filled("start_date", iso, "today", f"{iso}: you did not send start_date, so today is used.")
    same = _same_schedule(ctx, cust["id"], plan.currency, sum((p.amount for p in priced), Decimal("0")))
    if same is not None:
        sh.warning(f"{same['number']} already bills {cust['name']} {sh.amount(same['total'])} "
                   f"({_freq_text(same['unit'], same['interval'], same['month_end'])}). "
                   "This one bills the same again.")
    sh.book("Nothing is posted: a schedule posts nothing until its runs are made.")
    sh.title("Create a recurring invoice")
    token = state_token(cust["id"], cust["email"], plan.currency, same and same["number"], plan.net, plan.discount_percent,
                   plan.discount_amount, plan.tax.on, inp.unit, inp.interval, start, inp.end_date,
                   inp.max_count, inp.month_end, inp.submit, inp.email, inp.attach_files,
                   *[(p.item["id"], p.rate, p.quantity) for p in priced],
                   *[(n, item["tax_id"], item["base"], item["amount"])
                     for n, slot in sorted(plan.tax.by_no.items()) for item in slot.taxes],
                   *_tax_word_texts(plan.tax), *_tax_word_texts(plan.kept.holding), *plan.kept.later,
                   plan.source_invoice["id"] if plan.source_invoice else None)
    return Preview(sh.card(), token)


def _tax_rows_read(ctx: Ctx, tax: s.InvoiceTax, customer_id: str, item_ids: list[str]) -> list[tuple[str, str]]:
    """What decides the tax of a line that names none: the customer's exemption, and the rows that hold the tax of
    its item and the normal tax of the books. A card that waits ends when one of them changes."""
    if not tax.on:
        return []
    rows = []
    exempt = s.exempt_row_id(ctx, customer_id)
    if exempt is not None:
        rows.append(("tax_exempt_party", exempt))
    return rows + s.item_tax_row_ids(ctx, item_ids)


def read_set_create(ctx: Ctx, inp: CreateRecurring) -> list[tuple[str, str]]:
    inp, _ = _create_in_stock_units(ctx, inp)
    plan = _resolve_create(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id), ("party", plan.customer["id"]),
                                   ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"]),
                                   *[("item", item["id"]) for item, _ in plan.lines],
                                   *[("tax_rate", tid) for tid in plan.tax.rate_ids],
                                   *price_lists.price_read_rows(ctx, plan.customer["id"],
                                                                [item["id"] for item, _ in plan.lines])]
    rows += _tax_rows_read(ctx, plan.tax, plan.customer["id"], [item["id"] for item, _ in plan.lines])
    if plan.source_invoice is not None:
        rows += [("sales_invoice", plan.source_invoice["id"]),
                 *[("sales_invoice_line", ln["id"]) for ln in s.invoice_lines(ctx, plan.source_invoice["id"])]]
    return rows


def _created_result(ctx: Ctx, number: str, customer: str, total: Decimal, currency: str, first: list[date],
                    submit: bool, email_to: str | None) -> Result:
    if currency == ctx.currency:
        sh = Shown(ctx.currency)
        shown = _money(sh, total, "total", number)
        amounts = sh.amounts
    else:
        foreign = Shown(currency)
        shown = _money(foreign, total, "total", number)
        amounts = foreign.amounts
    kind = "submitted" if submit else "draft"
    if first:
        text = (f"Saved recurring invoice {number} for {customer}: {shown} each time, {kind}, "
                f"first {first[0]:%d %b %Y}.")
    else:
        text = f"Saved recurring invoice {number} for {customer}: {shown} each time, {kind}."
    if email_to and not submit:
        text += " Drafts are not emailed."
    elif email_to and _never_sent(ctx, _email_state(ctx)):
        way = outbox.way_to_email(ctx.conn, "later runs email their invoices")
        text += f" The invoices are not emailed: these books have no email sender. {way}."
    elif email_to:
        text += f" Each invoice emailed to {email_to}."
    data: dict = {"number": number, "total": str(total)}
    if currency != ctx.currency:
        data["currency"] = currency
    return Result(text, data, [shown], amounts)


def commit_create(ctx: Ctx, inp: CreateRecurring, key: str) -> Result:
    inp, _ = _create_in_stock_units(ctx, inp)
    plan = _resolve_create(ctx, inp)
    number = next_number(ctx, "REC", ctx.today)
    rid = new_id()
    start = plan.start_date or ctx.today
    ctx.conn.execute(recurring.insert().values(
        id=rid, company_id=ctx.company_id, number=number, customer_id=plan.customer["id"],
        currency=plan.currency, discount_percent=plan.discount_percent, discount_amount=plan.discount_amount,
        unit=inp.unit, interval=inp.interval, start_date=start, end_date=inp.end_date,
        max_count=inp.max_count, month_end=inp.month_end, submit=inp.submit, email=inp.email,
        attach_files=inp.attach_files, state="active", operation_key=key, created_at=now()))
    assert plan.kept is not None
    for pos, (p, stored) in enumerate(zip(plan.priced, plan.kept.stored), 1):
        ctx.conn.execute(recurring_line.insert().values(
            id=new_id(), company_id=ctx.company_id, recurring_id=rid, currency=plan.currency,
            item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount,
            taxes=stored, position=pos))
    audit(ctx, "create_recurring_invoice", "sales_recurring", rid,
          detail={"number": number, "total": str(plan.total)})
    first = _first_dates(start=start, unit=inp.unit, interval=inp.interval, month_end=inp.month_end,
                         end_date=inp.end_date, max_count=inp.max_count)
    email_to = plan.customer["email"] if inp.email else None
    return _created_result(ctx, number, plan.customer["name"], plan.total, plan.currency, first, inp.submit,
                           email_to)


def create_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(recurring).where(recurring.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    total = _schedule_total(ctx, row, row["start_date"])
    first = _first_dates(sched_like=row)
    email_to = _email_of(ctx, row["customer_id"]) if row["email"] else None
    return _created_result(ctx, row["number"], _customer_name(ctx, row["customer_id"]), total, row["currency"],
                           first, bool(row["submit"]), email_to)


def _email_of(ctx: Ctx, customer_id: str) -> str | None:
    return ctx.conn.execute(select(m.party.c.email).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id)).scalar_one_or_none()


# ---------------------------------------------------------------- change
class ChangeRecurring(Input):
    recurring: str = Field(description="The schedule number, e.g. REC-2026-00001.", max_length=30)
    items: list[RecurringItem] | None = Field(
        default=None, min_length=1, max_length=20,
        description="The full list of lines after the change. Leave out when the lines stay.")
    discount_percent: d.Percent | None = Field(default=None, description="New percent off. Leave out to keep.")
    discount_amount: d.DiscountText | None = Field(default=None, description="New fixed amount off. Leave out to keep.")
    no_discount: bool = Field(default=False, description="True to remove the discount.")
    end_date: date | None = Field(default=None, description="New last run date, inclusive. Leave out to keep.")
    max_count: int | None = Field(default=None, ge=1, description="New end-after count. Leave out to keep.")
    clear_end: bool = Field(default=False, description="True to remove the end: the schedule never ends.")
    submit: bool | None = Field(default=None, description="New submitted-or-draft choice. Leave out to keep.")
    email: bool | None = Field(default=None, description="New email choice. Leave out to keep.")
    attach_files: bool | None = Field(default=None, description="New attach-files choice. Leave out to keep.")

    @model_validator(mode="after")
    def _something(self):
        if (self.items is None and self.discount_percent is None and self.discount_amount is None
                and not self.no_discount and self.end_date is None and self.max_count is None
                and not self.clear_end and self.submit is None and self.email is None
                and self.attach_files is None):
            raise ValueError("say what changes: lines, discount, end or options")
        return self

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing a schedule posts nothing to the books."""
        return True


@dataclass
class ChangePlan:
    sched: dict
    customer: dict
    lines: list[tuple[dict, Decimal]]
    rates: list[Decimal]
    priced: list
    net: Decimal
    discount_percent: Decimal | None
    discount_amount: Decimal | None
    total: Decimal
    tax: s.InvoiceTax | None
    currency: str
    discounted: list
    end_date: date | None
    max_count: int | None
    submit: bool
    email: bool
    attach_files: bool
    tax_names: list[list[str]]
    filled_rates: list[bool]
    kept_taxes: list[int]
    kept: KeptTax | None = None


def _resolve_change(ctx: Ctx, inp: ChangeRecurring) -> ChangePlan:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] == "ended":
        raise Refusal(f"{sched['number']} has ended, so it can't be changed.", "recurring_not_active")
    if inp.discount_percent is not None and inp.discount_amount is not None:
        raise Refusal("Give either discount_percent or discount_amount, not both.", "discount_both")
    if inp.no_discount and (inp.discount_percent is not None or inp.discount_amount is not None):
        raise Refusal("no_discount clears the discount: give no new discount with it.", "discount_both")
    if inp.end_date is not None and inp.max_count is not None:
        raise Refusal("Give either an end date or a count, not both.", "end_and_count")
    if inp.clear_end and (inp.end_date is not None or inp.max_count is not None):
        raise Refusal("clear_end removes the end: give no new end with it.", "end_and_count")
    cust = dict(ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == sched["customer_id"])).mappings().one())
    inv_ccy = sched["currency"]
    home = inv_ccy == ctx.currency
    nxt = next_run(sched, run_records(ctx, sched["id"]))
    tax_day = nxt[1] if nxt else sched["start_date"]
    kept_taxes: list[int] = []
    no_tax: list[bool] = []
    if inp.items is not None:
        lines = [(find_item(ctx, li.item), to_decimal(li.quantity)) for li in inp.items]
        rates, filled, listed = [], [], []
        tax_names, kept_taxes, no_tax = _kept_tax_names(ctx, cust["id"], schedule_lines(ctx, sched["id"]), lines,
                                                        inp.items, tax_day)
        for (item, _), li in zip(lines, inp.items):
            if li.rate is None:
                if not home:
                    k = len(rates)
                    raise Refusal(f"Name the rate for {item['name']} in {inv_ccy}.", "rate_missing",
                                  field=f"items.{k}.rate")
                rate, by = price_lists.list_rate(ctx, cust["id"], item["id"])  # the one rule of price_lines
                rates.append(rate)
                listed.append(by)
                filled.append(True)
            else:
                rates.append(to_decimal(li.rate))
                listed.append(None)
                filled.append(False)
    else:
        stored = schedule_lines(ctx, sched["id"])
        item_ids = [ln["item_id"] for ln in stored]
        items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
        lines, rates, filled, tax_names = [], [], [], []
        listed = []  # a schedule that exists keeps the rates it stored
        for ln in stored:
            item = items.get(ln["item_id"])
            if item is None:
                raise Refusal("An item on this schedule no longer exists.", "item_unknown")
            lines.append((item, to_decimal(ln["quantity"])))
            rates.append(to_decimal(ln["rate"]))
            listed.append(None)
            filled.append(False)
            name = _unusable_tax(ctx, cust["id"], ln["taxes"], tax_day)
            if name is not None:
                raise Refusal(f"The {item['name']} line has the tax {_unusable_words(name, tax_day)}. Send the "
                              "lines with the taxes each takes, or [] for none.", "kept_tax_unusable",
                              field="items")
            tax_names.append(_tax_names(ctx, ln["taxes"], tax_day))
    ss.guard(ctx, [item for item, _ in lines])
    if home and inp.items is not None:
        shown = Shown(ctx.currency)
        for (item, _), rate in zip(lines, rates):
            list_rate = price_lists.list_rate(ctx, cust["id"], item["id"])[0]
            if rate > STATED_RATE_CEILING:
                raise Refusal(f"The stated rate {shown.unit_price(rate)} exceeds the permitted ceiling of "
                              f"{shown.unit_price(STATED_RATE_CEILING)}; the list rate is "
                              f"{shown.unit_price(list_rate)}.", "rate_excessive")
            if rate > list_rate * STATED_RATE_MAX_LIST_FACTOR:
                raise Refusal(f"The stated rate {shown.unit_price(rate)} exceeds the permitted limit for the "
                              f"list rate {shown.unit_price(list_rate)}.", "rate_excessive")
    priced, net = s.price_lines(ctx, lines, rates, inv_ccy)
    for p, by in zip(priced, listed):
        p.price_list = by
    if inp.no_discount:
        dpct, damt, total = None, None, net
    elif inp.discount_percent is not None or inp.discount_amount is not None:
        if home:
            dpct, damt, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
        else:
            dpct, damt, total = s.creation_discount_ccy(ctx, net, inp.discount_percent, inp.discount_amount,
                                                        inv_ccy)
    else:
        # a kept percent takes its money off the lines as they now stand, as each run's invoice does
        dpct = _run_discount(sched)[0]
        damt = (_run_discount_money(ctx, sched, net, inv_ccy)
                if sched["discount_percent"] is not None or sched["discount_amount"] is not None else None)
        total = net - (damt or Decimal(0))
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt or Decimal(0), inv_ccy))]
    facts = None
    if inp.items is not None:
        # lines that are sent are chosen as an invoice's lines are: an item new to the schedule takes the tax of
        # its item or of the books, and a line that was kept stays as it was stored
        facts = s.TaxFacts(no_tax, ["said" if li.rate is not None else ("listed" if p.price_list else "own")
                                    for li, p in zip(inp.items, priced)])
    kept = _plan_kept_tax(ctx, cust, priced, tax_day, discounted, tax_names, inv_ccy, facts, kept_taxes)
    tax = kept.tax
    if tax.by_tax:
        total = tax.total
    if inp.clear_end:
        end_date, max_count = None, None
    elif inp.end_date is not None:
        if inp.end_date < sched["start_date"]:
            raise Refusal(f"The end date ({inp.end_date.isoformat()}) is before the start date "
                          f"({sched['start_date'].isoformat()}).", "end_before_start", field="end_date")
        end_date, max_count = inp.end_date, None
    elif inp.max_count is not None:
        end_date, max_count = None, inp.max_count
    else:
        end_date, max_count = sched["end_date"], sched["max_count"]
    submit = inp.submit if inp.submit is not None else bool(sched["submit"])
    email = inp.email if inp.email is not None else bool(sched["email"])
    attach = inp.attach_files if inp.attach_files is not None else bool(sched["attach_files"])
    if email and not cust["email"]:
        raise Refusal(f"{cust['name']} has no email address on file.", "email_missing",
                      next_action="change_customer")
    return ChangePlan(sched, cust, lines, rates, priced, net, dpct, damt, total, tax, inv_ccy, discounted,
                      end_date, max_count, submit, email, attach, tax_names, filled, kept_taxes, kept)


def preview_change(ctx: Ctx, inp: ChangeRecurring) -> Preview:
    inp, said = _change_in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    said = said if inp.items is not None else [None] * len(plan.priced)
    sched, priced, total = plan.sched, plan.priced, plan.total
    inv_ccy, home = plan.currency, plan.currency == ctx.currency
    sh = Shown(ctx.currency)
    sh.line("Schedule", sched["number"])
    sh.line("Customer", customer_label(ctx, plan.customer))
    for k, p in enumerate(priced):
        if home:
            value = f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}"
        else:
            value = (f"{fmt_qty(p.quantity)} x {p.item['name']} @ {fmt_rate(p.rate, inv_ccy)} = "
                     f"{fmt(p.amount, inv_ccy)} {inv_ccy}")
        if said[k] is not None:  # a line said in a unit ends with its count and its price as said
            value = uw.with_unit_words(ctx, sh, value, p.item, p.quantity, None, said[k], p.rate, inv_ccy,
                                           p.amount)
        sh.line("Item", value)
        if plan.filled_rates[k]:
            _filled_rate(sh, k, p, said[k], ctx.currency)
            price_lists.card_list_filled(sh, k, p.price_list, plan.customer["name"])
    if plan.discount_amount:
        if home:
            d.card_net_discount(sh, plan.net, plan.discount_percent, plan.discount_amount)
        else:
            sh.line("Net", f"{fmt(plan.net, inv_ccy)} {inv_ccy}")
            text = f"{fmt(plan.discount_amount, inv_ccy)} {inv_ccy}"
            if plan.discount_percent is not None:
                text += f" ({fmt_qty(plan.discount_percent)}%)"
            sh.line("Discount", text)
    if home:
        sh.line("Total", _money(sh, total))
    else:
        sh.line("Total", f"{fmt(total, inv_ccy)} {inv_ccy}")
    _tax_rows(sh, plan.tax, home, inv_ccy)
    _kept_for_later(sh, plan.kept, plan.customer["name"], home, inv_ccy)
    # a line with no unit whose count or price looks like cases: a warning when the schedule changes, never in a run
    if inp.items is not None:
        ud.show(sh, ud.find(ctx, plan.customer["id"], [ud.Line(p.item, p.quantity, li.rate, said[k])
                                                       for k, (p, li) in enumerate(zip(priced, inp.items))], inv_ccy))
    for k in plan.kept_taxes:
        said = ", ".join(plan.tax_names[k])
        sh.filled(f"items.{k}.taxes", said, "kept_taxes",
                  f"{said}: you did not send items.{k}.taxes, so the taxes of the {priced[k].item['name']} line "
                  "are kept.")
    if plan.end_date is not None:
        sh.line("End", f"{plan.end_date:%d %b %Y} (inclusive)")
    elif plan.max_count is not None:
        sh.line("End", f"After {plan.max_count} invoice{'s' if plan.max_count != 1 else ''}")
    else:
        sh.line("End", "Never")
    sh.line("Invoices", "Submitted" if plan.submit else "Draft")
    sh.line("Email", f"Yes, to {plan.customer['email']}" if plan.email else "No")
    sh.line("Attach files", "Yes" if plan.attach_files else "No")
    sh.line("Runs made", "Runs already made do not change.")
    if plan.email and not plan.submit:
        sh.warning("Drafts are not emailed: no email goes out until the invoice is submitted.")
    elif plan.email and _never_sent(ctx, _email_state(ctx)):
        sh.warning(_no_sender_warning(ctx, "later runs email their invoices"))
    sh.book("Nothing is posted: changing a schedule posts nothing.")
    sh.title("Change a recurring invoice")
    return Preview(sh.card(), state_token(sched["id"], sched["state"], plan.currency, plan.net, plan.discount_percent,
                                     plan.discount_amount, plan.end_date, plan.max_count, plan.submit, plan.email,
                                     plan.attach_files, *[(p.item["id"], p.rate, p.quantity) for p in priced],
                                     *[(n, item["tax_id"], item["base"], item["amount"])
                                       for n, slot in sorted(plan.tax.by_no.items()) for item in slot.taxes],
                                     *_tax_word_texts(plan.tax), *_tax_word_texts(plan.kept.holding), *plan.kept.later))


def read_set_change(ctx: Ctx, inp: ChangeRecurring) -> list[tuple[str, str]]:
    inp, _ = _change_in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("sales_recurring", plan.sched["id"]),
            *[("sales_recurring_line", ln["id"]) for ln in schedule_lines(ctx, plan.sched["id"])],
            *[("item", item["id"]) for item, _ in plan.lines],
            *[("tax_rate", tid) for tid in plan.tax.rate_ids],
            *price_lists.price_read_rows(ctx, plan.customer["id"], [item["id"] for item, _ in plan.lines]),
            *_tax_rows_read(ctx, plan.tax, plan.customer["id"], [item["id"] for item, _ in plan.lines])]


def _stopped_by_tax(ctx: Ctx, sched: dict, day: date) -> str | None:
    """Why a run on the day is refused for a line's stored tax, as the run says it; None when it is not."""
    for ln in schedule_lines(ctx, sched["id"]):
        name = _unusable_tax(ctx, sched["customer_id"], ln["taxes"], day)
        if name is not None:
            item_name = ctx.conn.execute(select(m.item.c.name).where(
                m.item.c.company_id == ctx.company_id, m.item.c.id == ln["item_id"])).scalar_one()
            return _run_tax_words(item_name, name, day)
    return None


def _schedule_total(ctx: Ctx, sched: dict, tax_day: date) -> Decimal:
    """A stored schedule's per-invoice total: net less discount plus the tax
    of `tax_day` (the commit's figure, recomputed for a lookup by key). With a tax that cannot be used that day
    it is the total without tax: no other tax is worked out for it."""
    stored = schedule_lines(ctx, sched["id"])
    item_ids = [ln["item_id"] for ln in stored]
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
    lines = [(items[ln["item_id"]], to_decimal(ln["quantity"])) for ln in stored if ln["item_id"] in items]
    rates = [to_decimal(ln["rate"]) for ln in stored if ln["item_id"] in items]
    names = [_tax_names(ctx, ln["taxes"], tax_day) for ln in stored if ln["item_id"] in items]
    if not lines:
        return Decimal(0)
    priced, net = s.price_lines(ctx, lines, rates, sched["currency"])
    damt = to_decimal(sched["discount_amount"]) if sched["discount_amount"] else Decimal(0)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt, sched["currency"]))]
    if _stopped_by_tax(ctx, sched, tax_day) is not None:
        return net - damt
    try:
        tax = s.plan_invoice_tax(ctx, sched["customer_id"], priced, tax_day, discounted, names,
                                 sched["currency"])
    except Refusal:
        return net - damt
    return tax.total if tax.by_tax else net - damt


def _changed_result(ctx: Ctx, sched: dict, total: Decimal) -> Result:
    sh = Shown(ctx.currency) if sched["currency"] == ctx.currency else Shown(sched["currency"])
    shown = _money(sh, total, "total", sched["number"])
    text = f"Changed recurring invoice {sched['number']} for {_customer_name(ctx, sched['customer_id'])}: {shown}."
    return Result(text, {"number": sched["number"], "total": str(total)}, [shown], sh.amounts)


def commit_change(ctx: Ctx, inp: ChangeRecurring, key: str) -> Result:
    inp, _ = _change_in_stock_units(ctx, inp)
    plan = _resolve_change(ctx, inp)
    sched = plan.sched
    ctx.conn.execute(recurring.update().where(
        recurring.c.id == sched["id"], recurring.c.state == sched["state"]).values(
        discount_percent=plan.discount_percent, discount_amount=plan.discount_amount,
        end_date=plan.end_date, max_count=plan.max_count, submit=plan.submit, email=plan.email,
        attach_files=plan.attach_files, update_operation_key=key))
    if inp.items is not None:
        ctx.conn.execute(delete(recurring_line).where(
            recurring_line.c.company_id == ctx.company_id, recurring_line.c.recurring_id == sched["id"]))
        assert plan.kept is not None
        for pos, (p, stored) in enumerate(zip(plan.priced, plan.kept.stored), 1):
            ctx.conn.execute(recurring_line.insert().values(
                id=new_id(), company_id=ctx.company_id, recurring_id=sched["id"], currency=plan.currency,
                item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount,
                taxes=stored, position=pos))
    else:
        # the discount may change without new lines; lines keep their amounts
        pass
    audit(ctx, "change_recurring_invoice", "sales_recurring", sched["id"],
          detail={"number": sched["number"]})
    fresh = dict(ctx.conn.execute(select(recurring).where(recurring.c.id == sched["id"])).mappings().one())
    return _changed_result(ctx, fresh, plan.total)


def change_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(recurring).where(
        recurring.c.update_operation_key == key)).mappings().first()
    if row is None:
        return None
    sched = dict(row)
    nxt = next_run(sched, run_records(ctx, sched["id"]))
    total = _schedule_total(ctx, sched, nxt[1] if nxt else sched["start_date"])
    return _changed_result(ctx, sched, total)


# ---------------------------------------------------------------- pause / resume / end
class OneSchedule(Input):
    recurring: str = Field(description="The schedule number, e.g. REC-2026-00001.", max_length=30)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Pausing a schedule posts nothing to the books."""
        return True


def _one_result(action: str, sched: dict, verb: str) -> Result:
    return Result(f"{verb} recurring invoice {sched['number']}.", {"number": sched["number"]})


def preview_pause(ctx: Ctx, inp: OneSchedule) -> Preview:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] != "active":
        word = "paused" if sched["state"] == "paused" else "ended"
        raise Refusal(f"{sched['number']} is {word}, so it can't be paused.", "recurring_not_active")
    sh = Shown(ctx.currency)
    sh.line("Schedule", sched["number"])
    sh.line("Customer", _customer_name(ctx, sched["customer_id"]))
    sh.line("Paused", "No runs are due while paused.")
    sh.book("Nothing is posted.")
    sh.title("Pause a recurring invoice")
    return Preview(sh.card(), state_token(sched["id"], sched["state"]))


def read_set_one(ctx: Ctx, inp: OneSchedule) -> list[tuple[str, str]]:
    sched = find_recurring(ctx, inp.recurring)
    return [("company", ctx.company_id), ("sales_recurring", sched["id"])]


def commit_pause(ctx: Ctx, inp: OneSchedule, key: str) -> Result:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] != "active":
        word = "paused" if sched["state"] == "paused" else "ended"
        raise Refusal(f"{sched['number']} is {word}, so it can't be paused.", "recurring_not_active")
    ctx.conn.execute(recurring.update().where(
        recurring.c.id == sched["id"], recurring.c.state == "active").values(
        state="paused", update_operation_key=key))
    audit(ctx, "pause_recurring_invoice", "sales_recurring", sched["id"],
          detail={"number": sched["number"]})
    return _one_result("pause", sched, "Paused")


def pause_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(recurring).where(
        recurring.c.update_operation_key == key)).mappings().first()
    return None if row is None else _one_result("pause", dict(row), "Paused")


def _resume_skipped(sched: dict, records: dict[int, dict], today: date) -> list[tuple[int, date]]:
    """Runs before today without a record: resume marks them skipped, not billed."""
    before: list[tuple[int, date]] = []
    k = 0
    while True:
        day = run_date(sched["start_date"], sched["unit"], sched["interval"], k, bool(sched["month_end"]))
        if day >= today:
            break
        if sched["end_date"] is not None and day > sched["end_date"]:
            break
        if sched["max_count"] is not None and k >= sched["max_count"]:
            break
        if k not in records:
            before.append((k, day))
        k += 1
        if k > 5000:
            break
    return before


def preview_resume(ctx: Ctx, inp: OneSchedule) -> Preview:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] != "paused":
        word = "active" if sched["state"] == "active" else "ended"
        raise Refusal(f"{sched['number']} is {word}, so it can't be resumed.", "recurring_not_active")
    records = run_records(ctx, sched["id"])
    before = _resume_skipped(sched, records, ctx.today)
    sh = Shown(ctx.currency)
    sh.line("Schedule", sched["number"])
    sh.line("Customer", _customer_name(ctx, sched["customer_id"]))
    if before:
        sh.line("Skipped", f"{len(before)} run{'s' if len(before) != 1 else ''} before today, not billed: "
                           + ", ".join(f"{day:%d %b %Y}" for _, day in before[:5])
                           + ("..." if len(before) > 5 else ""))
    else:
        sh.line("Skipped", "None.")
    have = set(records) | {k for k, _ in before}
    nxt = next_run({**sched, "state": "active"}, {k: {} for k in have})
    sh.line("Next run", f"{nxt[1]:%d %b %Y}" if nxt else "None: the schedule ends.")
    sh.book("Nothing is posted.")
    sh.title("Resume a recurring invoice")
    return Preview(sh.card(), state_token(sched["id"], sched["state"], ctx.today,
                                     *sorted(records), *[k for k, _ in before], nxt))


def commit_resume(ctx: Ctx, inp: OneSchedule, key: str) -> Result:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] != "paused":
        word = "active" if sched["state"] == "active" else "ended"
        raise Refusal(f"{sched['number']} is {word}, so it can't be resumed.", "recurring_not_active")
    records = run_records(ctx, sched["id"])
    before = _resume_skipped(sched, records, ctx.today)
    for run_no, day in before:
        ctx.conn.execute(run.insert().values(
            id=new_id(), company_id=ctx.company_id, recurring_id=sched["id"], run_no=run_no,
            run_date=day, state="skipped", invoice_id=None, operation_key=key, created_at=now()))
    # ending: no future run left within the end and the count
    have = set(records) | {k for k, _ in before}
    ended = next_run({**sched, "state": "active"}, {k: {} for k in have}) is None
    ctx.conn.execute(recurring.update().where(
        recurring.c.id == sched["id"], recurring.c.state == "paused").values(
        state="ended" if ended else "active", update_operation_key=key))
    audit(ctx, "resume_recurring_invoice", "sales_recurring", sched["id"],
          detail={"number": sched["number"], "skipped": len(before)})
    text = f"Resumed recurring invoice {sched['number']}."
    if before:
        text += f" {len(before)} run{'s' if len(before) != 1 else ''} skipped, not billed."
    return Result(text, {"number": sched["number"], "skipped": len(before)})


def resume_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(recurring).where(
        recurring.c.update_operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    skipped = ctx.conn.execute(select(run.c.id).where(
        run.c.company_id == ctx.company_id, run.c.recurring_id == row["id"],
        run.c.operation_key == key, run.c.state == "skipped")).all()
    text = f"Resumed recurring invoice {row['number']}."
    if skipped:
        text += f" {len(skipped)} run{'s' if len(skipped) != 1 else ''} skipped, not billed."
    return Result(text, {"number": row["number"], "skipped": len(skipped)})


def preview_end(ctx: Ctx, inp: OneSchedule) -> Preview:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] == "ended":
        raise Refusal(f"{sched['number']} has already ended.", "recurring_not_active")
    sh = Shown(ctx.currency)
    sh.line("Schedule", sched["number"])
    sh.line("Customer", _customer_name(ctx, sched["customer_id"]))
    sh.line("End", "No more invoices from this schedule.")
    sh.book("Nothing is posted.")
    sh.title("End a recurring invoice")
    return Preview(sh.card(), state_token(sched["id"], sched["state"]))


def commit_end(ctx: Ctx, inp: OneSchedule, key: str) -> Result:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] == "ended":
        raise Refusal(f"{sched['number']} has already ended.", "recurring_not_active")
    ctx.conn.execute(recurring.update().where(
        recurring.c.id == sched["id"], recurring.c.state == sched["state"]).values(
        state="ended", update_operation_key=key))
    audit(ctx, "end_recurring_invoice", "sales_recurring", sched["id"],
          detail={"number": sched["number"]})
    return _one_result("end", sched, "Ended")


def end_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(recurring).where(
        recurring.c.update_operation_key == key)).mappings().first()
    return None if row is None else _one_result("end", dict(row), "Ended")


# ---------------------------------------------------------------- skip
class SkipRun(Input):
    recurring: str = Field(description="The schedule number, e.g. REC-2026-00001.", max_length=30)
    run_date: date = Field(description="The run date to skip (ISO).")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Skipping a run posts nothing to the books."""
        return True


def _run_no_by_date(sched: dict, day: date) -> int | None:
    k = 0
    while True:
        d = run_date(sched["start_date"], sched["unit"], sched["interval"], k, bool(sched["month_end"]))
        if d == day:
            if sched["end_date"] is not None and d > sched["end_date"]:
                return None
            if sched["max_count"] is not None and k >= sched["max_count"]:
                return None
            return k
        if d > day:
            return None
        k += 1
        if k > 5000:
            return None


def _resolve_skip(ctx: Ctx, inp: SkipRun) -> tuple[dict, int]:
    sched = find_recurring(ctx, inp.recurring)
    if sched["state"] == "ended":
        raise Refusal(f"{sched['number']} has ended, so no run can be skipped.", "recurring_not_active")
    run_no = _run_no_by_date(sched, inp.run_date)
    if run_no is None:
        raise Refusal(f"{sched['number']} has no run on {inp.run_date:%d %b %Y}.", "run_not_due",
                      field="run_date")
    records = run_records(ctx, sched["id"])
    if run_no in records:
        word = "made" if records[run_no]["state"] == "made" else "skipped"
        raise Refusal(f"Run {run_no} of {sched['number']} ({inp.run_date:%d %b %Y}) was already {word}.",
                      "run_not_due", field="run_date")
    return sched, run_no


def preview_skip(ctx: Ctx, inp: SkipRun) -> Preview:
    sched, run_no = _resolve_skip(ctx, inp)
    sh = Shown(ctx.currency)
    sh.line("Schedule", sched["number"])
    sh.line("Customer", _customer_name(ctx, sched["customer_id"]))
    sh.line("Skip", f"Run {run_no} on {inp.run_date:%d %b %Y}: no invoice, not billed.")
    sh.book("Nothing is posted.")
    sh.title("Skip a recurring run")
    records = run_records(ctx, sched["id"])
    return Preview(sh.card(), state_token(sched["id"], sched["state"], run_no, inp.run_date, *sorted(records)))


def read_set_skip(ctx: Ctx, inp: SkipRun) -> list[tuple[str, str]]:
    sched, _ = _resolve_skip(ctx, inp)
    records = run_records(ctx, sched["id"])
    return [("company", ctx.company_id), ("sales_recurring", sched["id"]),
            *[("sales_recurring_run", r["id"]) for r in records.values()]]


def _skipped_result(sched: dict, run_no: int, day: date) -> Result:
    return Result(f"Skipped run {run_no} of {sched['number']} on {day:%d %b %Y}: no invoice.",
                  {"number": sched["number"], "run_no": run_no, "run_date": day.isoformat()})


def commit_skip(ctx: Ctx, inp: SkipRun, key: str) -> Result:
    sched, run_no = _resolve_skip(ctx, inp)
    ctx.conn.execute(run.insert().values(
        id=new_id(), company_id=ctx.company_id, recurring_id=sched["id"], run_no=run_no,
        run_date=inp.run_date, state="skipped", invoice_id=None, operation_key=key, created_at=now()))
    records = run_records(ctx, sched["id"])
    records[run_no] = {}
    ended = next_run({**sched, "state": "active"}, records) is None
    if ended:
        ctx.conn.execute(recurring.update().where(recurring.c.id == sched["id"]).values(
            state="ended", update_operation_key=key))
    audit(ctx, "skip_recurring_run", "sales_recurring", sched["id"],
          detail={"number": sched["number"], "run_no": run_no})
    return _skipped_result(sched, run_no, inp.run_date)


def skip_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(run).where(run.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    sched = dict(ctx.conn.execute(select(recurring).where(
        recurring.c.id == row["recurring_id"])).mappings().one())
    return _skipped_result(sched, row["run_no"], row["run_date"])


# ---------------------------------------------------------------- list_recurring_invoices
class ListRecurring(Input):
    state: Literal["active", "paused", "ended", "all"] = Field(
        default="all", description="Which schedules to list.")
    customer: str | None = Field(default=None, max_length=200,
                                 description="Customer name, if the owner named one.")


def list_recurring(ctx: Ctx, inp: ListRecurring) -> Result:
    q = select(recurring, m.party.c.name.label("customer")).join(
        m.party, m.party.c.id == recurring.c.customer_id).where(
        recurring.c.company_id == ctx.company_id).order_by(recurring.c.number)
    if inp.state != "all":
        q = q.where(recurring.c.state == inp.state)
    customer_name = None
    if inp.customer is not None:
        cust = find_customer(ctx, inp.customer)
        q = q.where(recurring.c.customer_id == cust["id"])
        customer_name = cust["name"]
    rows = [dict(r) for r in ctx.conn.execute(q.limit(51)).mappings()]
    label = {"active": "Active recurring invoices", "paused": "Paused recurring invoices",
             "ended": "Ended recurring invoices", "all": "Recurring invoices"}[inp.state]
    who = f" for {customer_name}" if customer_name else ""
    if not rows:
        return Result(f"{label}{who}: none.", {"count": 0, "customer_name": customer_name})
    shown = rows[:50]
    more = " (first 50 shown; ask for one customer to narrow it)" if len(rows) > 50 else ""
    lines = [f"{label}{who}: {len(shown)}{more}."]
    data_rows: list[dict] = []
    amounts_shown: list = []
    for r in shown:
        sched = {k: r[k] for k in
                 ("id", "number", "customer_id", "currency", "unit", "interval", "start_date", "end_date",
                  "max_count", "month_end", "submit", "email", "attach_files", "state")}
        records = run_records(ctx, sched["id"])
        made = sum(1 for v in records.values() if v["state"] == "made")
        nxt = next_run(sched, records)
        full = dict(ctx.conn.execute(select(recurring).where(
            recurring.c.id == sched["id"])).mappings().one())
        tax_day = nxt[1] if nxt else full["start_date"]
        stopped = _stopped_by_tax(ctx, full, tax_day)
        total = _schedule_total(ctx, full, tax_day)
        ccy = sched["currency"]
        if stopped is not None:
            total_text = "no total"
        elif ccy == ctx.currency:
            sh = Shown(ctx.currency)
            total_text = _money(sh, total, "total", sched["number"])
            amounts_shown.extend(sh.amounts)
        else:
            sh = Shown(ccy)
            total_text = _money(sh, total, "total", sched["number"])
            amounts_shown.extend(sh.amounts)
        next_text = f"{nxt[1].isoformat()}" if nxt else "none"
        lines.append(f"  {sched['number']}  {r['customer']:<18}  {_freq_text(sched['unit'], sched['interval'], bool(sched['month_end'])):<30}  "
                     f"{total_text}  next {next_text}  made {made}  {sched['state']}"
                     + (f"  cannot be made: {stopped}" if stopped else ""))
        data_rows.append({"number": sched["number"], "customer": r["customer"], "currency": ccy,
                          "total": None if stopped else str(total), "cannot": stopped,
                          "frequency": _freq_text(sched["unit"], sched["interval"]),
                          "start_date": sched["start_date"].isoformat(),
                          "end_date": sched["end_date"].isoformat() if sched["end_date"] else None,
                          "max_count": sched["max_count"], "state": sched["state"],
                          "next_run": nxt[1].isoformat() if nxt else None, "runs_made": made})
    return Result("\n".join(lines), {"count": len(shown), "customer_name": customer_name, "rows": data_rows},
                  [], amounts_shown)


# ---------------------------------------------------------------- list_due_invoices
class ListDue(Input):
    date: dt.date | None = Field(default=None, description="Due on or before this date (ISO). Leave out for today.")


@dataclass
class DueRow:
    sched: dict
    customer: dict
    run_no: int
    run_day: date
    post_day: date | None
    moved: bool
    net: Decimal
    total: Decimal
    cannot: str | None = None


def _due_rows(ctx: Ctx, as_of: date) -> list[DueRow]:
    """Every due run on or before `as_of`, oldest first, with its totals and
    whether it can be made (a run that cannot shows its refusal; the others
    go on). The "cannot" and the total come from the same plan the make card
    uses, so a read never says a run can be made when the card cannot."""
    scheds = [dict(r) for r in ctx.conn.execute(select(recurring).where(
        recurring.c.company_id == ctx.company_id, recurring.c.state == "active").order_by(
        recurring.c.number)).mappings()]
    email_state = _email_state(ctx)
    out: list[DueRow] = []
    for sched in scheds:
        records = run_records(ctx, sched["id"])
        for run_no in due_run_nos(sched, as_of, records):
            run_day = run_date(sched["start_date"], sched["unit"], sched["interval"], run_no,
                               bool(sched["month_end"]))
            post_day = posting_date(ctx, run_day)
            moved = post_day is not None and post_day != run_day
            stored = schedule_lines(ctx, sched["id"])
            net0 = sum((to_decimal(ln["amount"]) for ln in stored), Decimal(0))
            damt0 = to_decimal(sched["discount_amount"]) if sched["discount_amount"] else Decimal(0)
            total0 = net0 - damt0
            cust = dict(ctx.conn.execute(select(m.party).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.id == sched["customer_id"])).mappings().one())
            prelim = DueRow(sched, cust, run_no, run_day, post_day, moved, net0, total0, None)
            plan = _plan_run(ctx, prelim, email_state)
            if plan.cannot is None:
                net, total, cannot = plan.net, plan.total, None
            else:
                net, total, cannot = net0, total0, plan.cannot
            out.append(DueRow(sched, cust, run_no, run_day, post_day, moved, net, total, cannot))
    out.sort(key=lambda r: (r.run_day, r.sched["number"], r.run_no))
    return out


def list_due(ctx: Ctx, inp: ListDue) -> Result:
    as_of = inp.date or ctx.today
    rows = _due_rows(ctx, as_of)
    if not rows:
        return Result(f"No recurring invoices are due on or before {as_of:%d %b %Y}.",
                      {"count": 0, "date": as_of.isoformat(), "rows": []})
    lines = [f"Due recurring invoices on or before {as_of:%d %b %Y}: {len(rows)}."]
    data_rows: list[dict] = []
    amounts_shown: list = []
    for r in rows:
        ccy = r.sched["currency"]
        when = f"{r.run_day:%d %b %Y}"
        if r.moved and r.post_day is not None:
            when += f" (dated {r.post_day:%d %b %Y}, period locked)"
        if r.cannot is not None:
            lines.append(f"  {r.sched['number']} run {r.run_no}  {r.customer['name']:<18}  {when}  "
                         f"cannot make: {r.cannot}")
            continue
        if ccy == ctx.currency:
            sh = Shown(ctx.currency)
            total_text = _money(sh, r.total, "total", r.sched["number"])
            amounts_shown.extend(sh.amounts)
        else:
            sh = Shown(ccy)
            total_text = _money(sh, r.total, "total", r.sched["number"])
            amounts_shown.extend(sh.amounts)
        lines.append(f"  {r.sched['number']} run {r.run_no}  {r.customer['name']:<18}  {when}  {total_text}")
        data_rows.append({"number": r.sched["number"], "customer": r.customer["name"], "run_no": r.run_no,
                          "run_date": r.run_day.isoformat(),
                          "posting_date": r.post_day.isoformat() if r.post_day else None,
                          "total": str(r.total), "currency": ccy, "cannot": r.cannot})
    return Result("\n".join(lines), {"count": len(rows), "date": as_of.isoformat(), "rows": data_rows},
                  [], amounts_shown)


# ---------------------------------------------------------------- make_due_invoices
class MakeDue(Input):
    date: dt.date | None = Field(default=None, description="Make runs due on or before this date. Leave out for today.")
    schedules: list[str] | None = Field(
        default=None, max_length=50,
        description="Schedule numbers to make, e.g. REC-2026-00001. Leave this out unless the person names it; the books use all due schedules.")


@dataclass
class RunPlan:
    due: DueRow
    priced: list | None = None
    net: Decimal = Decimal(0)
    total: Decimal = Decimal(0)
    tax: s.InvoiceTax | None = None
    rate_spelling: str | None = None
    stock: object | None = None
    email_to: str | None = None
    email_note: str | None = None
    cannot: str | None = None
    posting_lines: list | None = None
    files: list | None = None
    files_total: int = 0
    discount: Decimal = Decimal(0)
    unknown: list = field(default_factory=list)  # the items whose line has no tax, and nobody knows why


def _unknown_tax_items(ctx: Ctx, customer_id: str, stored: list[dict], items: dict, day: date) -> list[str]:
    """The items on lines that store no tax and no reason for it, when these books charge a tax and the customer
    is not exempt: a schedule from before the books kept reasons, or one made when nothing said why. A line that
    stores "no tax" (the empty list) has its reason; so has a line whose customer is exempt."""
    lacking = [items[ln["item_id"]]["name"] for ln in stored
               if (ln["taxes"] is None or not ln["taxes"].strip()) and ln["item_id"] in items]
    if not lacking or not _usable_names(ctx, day):
        return []
    try:
        probe = call_service(ctx, "sales", "tax.compute", {
            "customer_id": customer_id, "document": "invoice", "date": day.isoformat(), "place": "invoice",
            "lines": [{"line": 1, "net": "0", "quantity": "1", "no_tax": True}]})
    except Refusal:
        return lacking
    return [] if probe["lines"][0].get("source") == "exempt" else lacking


def _unknown_words(plan: RunPlan) -> list[str]:
    """The card's words for a run with a line whose reason for no tax nobody knows, one for each item."""
    words = [{"code": "unknown", "figures": [],
              "text": f"{name} has no tax, and the books do not know why. Change the repeating invoice to set one."}
             for name in plan.unknown]
    return [w["text"] for w in s._capped(words)]


def _run_discount(sched: dict) -> tuple[Decimal | None, Decimal | None]:
    """The one kind of discount a run's invoice is given, as the schedule states it: its percent when it
    stores one (the invoice works out the money off its own net), else its fixed amount; (percent, amount)."""
    if sched["discount_percent"] is not None:
        return to_decimal(sched["discount_percent"]), None
    if sched["discount_amount"] is not None:
        return None, to_decimal(sched["discount_amount"])
    return None, None


def _run_discount_money(ctx: Ctx, sched: dict, net: Decimal, inv_ccy: str) -> Decimal:
    """The money off a run's invoice, worked out from `_run_discount` as the invoice works it out."""
    percent, amount = _run_discount(sched)
    if inv_ccy == ctx.currency:
        _, money, _ = d.creation_discount(ctx, net, percent, amount)
    else:
        _, money, _ = s.creation_discount_ccy(ctx, net, percent, amount, inv_ccy)
    return money or Decimal(0)


def _plan_run(ctx: Ctx, due: DueRow, email_state) -> RunPlan:
    """One due run as its invoice: rates fixed, tax and rate again at its
    date. A run that cannot be made carries `cannot`; the others go on."""
    sched, cust = due.sched, due.customer
    if due.cannot is not None or due.post_day is None:
        return RunPlan(due, cannot=due.cannot or "no open period for its date")
    post_day = due.post_day
    stored = schedule_lines(ctx, sched["id"])
    item_ids = [ln["item_id"] for ln in stored]
    items = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
    lines: list[tuple[dict, Decimal]] = []
    rates: list[Decimal] = []
    tax_names: list[list[str]] = []
    for ln in stored:
        item = items.get(ln["item_id"])
        if item is None:
            return RunPlan(due, cannot="an item no longer exists")
        lines.append((item, to_decimal(ln["quantity"])))
        rates.append(to_decimal(ln["rate"]))
        name = _unusable_tax(ctx, cust["id"], ln["taxes"], post_day)
        if name is not None:
            return RunPlan(due, cannot=_run_tax_words(item["name"], name, post_day))
        tax_names.append(_tax_names(ctx, ln["taxes"], post_day))
    try:
        ss.guard(ctx, [item for item, _ in lines])
    except Refusal as exc:
        return RunPlan(due, cannot=exc.message)
    inv_ccy = sched["currency"]
    home = inv_ccy == ctx.currency
    priced, net = s.price_lines(ctx, lines, rates, inv_ccy)
    try:
        damt = _run_discount_money(ctx, sched, net, inv_ccy)
    except Refusal as exc:
        return RunPlan(due, cannot=exc.message)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], damt, inv_ccy))]
    try:
        tax = s.plan_invoice_tax(ctx, cust["id"], priced, post_day, discounted, tax_names, inv_ccy)
    except Refusal as exc:
        return RunPlan(due, cannot=exc.message)
    total = tax.total if tax.by_tax else net - damt
    rate_spelling = None
    if not home:
        try:
            found = call_service(ctx, "sales", "currency.lookup_rate",
                                 {"currency": inv_ccy, "date": post_day.isoformat()})
        except Refusal as exc:
            if exc.code == "no_rate":
                return RunPlan(due, cannot=f"no {inv_ccy} rate on {post_day.isoformat()}")
            raise
        rate_spelling = found["rate"]
    stock = ss.StockPlan()
    if sched["submit"]:
        try:
            wanted = [ss.Issued(k, item, qty, ss.source(ctx, item, qty), ss.ZERO)
                      for k, (item, qty) in enumerate(lines) if ss.is_stock(item)]
            stock = ss.preview_issue(ctx, "sales_invoice", post_day, wanted) if wanted else ss.StockPlan()
        except Refusal as exc:
            return RunPlan(due, cannot=exc.message)
        try:
            untaxed = tax.untaxed if tax.by_tax else None
            taxes = tax.by_tax if tax.by_tax else None
            if home:
                posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes)
            else:
                sale_bases = s.sale_leg_bases(discounted, tax.by_no if tax.by_tax else None,
                                              list(range(1, len(priced) + 1)))
                posting = s.invoice_posting_lines(ctx, cust["id"], total, untaxed, taxes, currency=inv_ccy,
                                                 rate=to_decimal(rate_spelling), rate_spelling=rate_spelling,
                                                 lines=discounted, sale_bases=sale_bases)
            ledger.check_post(ctx, post_day, "sales_invoice", None, posting + stock.lines)
        except Refusal as exc:
            return RunPlan(due, cannot=exc.message)
    else:
        posting = []
    email_to, email_note = None, None
    if sched["email"] and sched["submit"]:
        if not cust["email"]:
            email_note = "no address"
        elif not _mail_ready(email_state):
            email_note = "not set up"
        elif _never_sent(ctx, email_state):
            email_note = "not sent, no email sender"
        else:
            email_to = cust["email"]
    elif sched["email"] and not sched["submit"]:
        email_note = "draft, not sent"
    files: list = []
    if sched["attach_files"]:
        files = core_attachments.files_for(ctx, "sales_recurring", sched["id"])
    plan = RunPlan(due, priced, net, total, tax, rate_spelling, stock, email_to, email_note, None, posting,
                   files, sum(f["size"] for f in files), discount=damt,
                   unknown=_unknown_tax_items(ctx, cust["id"], stored, items, post_day))
    return plan


def _due_for_make(ctx: Ctx, as_of: date, wanted: list[str] | None) -> list[DueRow]:
    rows = _due_rows(ctx, as_of)
    if not wanted:
        return rows
    want = set()
    for said in wanted:
        want.add(find_recurring(ctx, said)["id"])
    return [r for r in rows if r.sched["id"] in want]


def _stock_books(sh: Shown, ctx: Ctx, lines: list) -> None:
    for ln in lines:
        acc = ctx.conn.execute(select(m.account).where(m.account.c.id == ln.account_id)).mappings().one()
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(ln.debit if debit else ln.credit)}")


def _check_make_date(ctx: Ctx, inp: MakeDue) -> date:
    """The date to make up to: a future date is refused, as a future payment is."""
    if inp.date is not None and inp.date > ctx.today:
        raise Refusal("Invoices can't be made for a future date.", "future_date")
    return inp.date or ctx.today


def _second_issues(ctx: Ctx, plans: list[RunPlan]) -> list[tuple[str, tuple, dict]]:
    """For the runs that take goods out of stock, by customer: the customer's id, the sales orders that delivered
    some of those goods and did not invoice them, and by order id the runs that take them."""
    by_customer: dict[str, list[RunPlan]] = {}
    for plan in plans:
        if plan.cannot is None and getattr(plan.stock, "issued", None):
            by_customer.setdefault(plan.due.customer["id"], []).append(plan)
    out = []
    for customer_id, mine in by_customer.items():
        unbilled = ss.unbilled_orders(ctx, customer_id, {
            i.item["id"]: i.item["name"] for plan in mine for i in plan.stock.issued})
        runs = {}
        for found in unbilled:
            goods = {item_id for item_id, _, _ in found.goods}
            runs[found.order_id] = [(plan.due.sched["number"], plan.due.run_no) for plan in mine
                                    if goods & {i.item["id"] for i in plan.stock.issued}]
        if unbilled:
            out.append((customer_id, unbilled, runs))
    return out


def preview_make(ctx: Ctx, inp: MakeDue) -> Preview:
    as_of = _check_make_date(ctx, inp)
    due = _due_for_make(ctx, as_of, inp.schedules)
    if not due:
        raise Refusal("No recurring invoices are due.", "nothing_due")
    if inp.schedules and len(due) > BATCH_LIMIT:
        raise Refusal(f"{len(due)} invoices are due for these schedules, at most {BATCH_LIMIT} on one card. "
                      "Make them in two cards.", "too_many_invoices")
    email_state = _email_state(ctx)
    ctx.extra["recurring_email"] = email_state
    plans = [_plan_run(ctx, r, email_state) for r in due]
    # this card: at most 20 invoices, fitting the card bounds (100 lines, 50 books)
    chosen: list[RunPlan] = []
    book_count, line_count = 0, 4
    for plan in plans:
        if plan.cannot is not None:
            need_lines = 1
            need_books = 0
        else:
            n_lines = len(plan.priced or [])
            need_lines = 2 + n_lines + (1 if plan.due.moved else 0)
            n_post = len(plan.posting_lines or []) + len(getattr(plan.stock, "lines", []) or [])
            need_books = n_post
        n_inv = sum(1 for c in chosen if c.cannot is None) + (0 if plan.cannot is not None else 1)
        if n_inv > BATCH_LIMIT or line_count + need_lines > 95 or book_count + need_books > 48:
            break
        chosen.append(plan)
        line_count += need_lines
        book_count += need_books
    if not chosen:
        # one invoice alone exceeds the bounds: show it alone and let the card check refuse honestly
        chosen = plans[:1]
    left = len(plans) - len(chosen)
    from . import attachments as at

    for plan in chosen:
        if plan.cannot is None and plan.email_to and plan.files:
            at.check_mail_size(plan.files, f"Schedule {plan.due.sched['number']} run {plan.due.run_no}")
    ctx.extra["recurring_files"] = {plan.due.sched["id"]: plan.files for plan in chosen
                                    if plan.cannot is None and plan.files}
    sh = Shown(ctx.currency)
    sh.line("Due on or before", f"{as_of:%d %b %Y}")
    for plan in chosen:
        r = plan.due
        sched = r.sched
        inv_ccy, home = sched["currency"], sched["currency"] == ctx.currency
        if plan.cannot is not None:
            sh.line("Cannot make", f"{sched['number']} run {r.run_no} for {r.customer['name']} "
                                   f"on {r.run_day:%d %b %Y}: {plan.cannot}")
            continue
        assert plan.priced is not None and plan.tax is not None
        due_day = s.invoice_due_date(r.customer, r.post_day or r.run_day)
        if home:
            total_text = _money(sh, plan.total)
        else:
            total_text = f"{fmt(plan.total, inv_ccy)} {inv_ccy}"
        head = (f"{sched['number']} run {r.run_no} for {r.customer['name']}: {total_text}, "
                f"date {r.post_day:%d %b %Y}" if r.post_day else f"{sched['number']} run {r.run_no}")
        head += f", due {due_day:%d %b %Y}"
        head += ", submitted" if sched["submit"] else ", draft"
        if plan.email_to:
            head += f", email to {plan.email_to}"
        elif sched["email"]:
            head += f", email: {plan.email_note or 'no'}"
        else:
            head += ", email: no"
        if sched["attach_files"] and plan.files:
            n = len(plan.files)
            head += (f", {n} file{'s' if n != 1 else ''}, {at.fmt_size(plan.files_total)}"
                     f"{' together' if n > 1 else ''}")
        else:
            head += ", attach files: yes" if sched["attach_files"] else ", no files"
        sh.line("Invoice", head)
        if r.moved and r.post_day is not None:
            sh.line("Dated", f"Run {r.run_day:%d %b %Y}, dated {r.post_day:%d %b %Y}: its period is locked.")
        for p in plan.priced:
            if home:
                value = f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}"
            else:
                value = (f"{fmt_qty(p.quantity)} x {p.item['name']} @ {fmt_rate(p.rate, inv_ccy)} = "
                         f"{fmt(p.amount, inv_ccy)} {inv_ccy}")
            sh.line("Item", value)
    made = [c for c in chosen if c.cannot is None]
    if made and all(not c.due.sched["submit"] for c in made):
        sh.book("Nothing posts to the books until the drafts are submitted.")
    elif not made:
        sh.book("Nothing is posted: no invoice on this card can be made.")
    else:
        for plan in made:
            if not plan.due.sched["submit"]:
                continue
            r, sched = plan.due, plan.due.sched
            inv_ccy, home = sched["currency"], sched["currency"] == ctx.currency
            cust_name = r.customer["name"]
            if home:
                sh.book(f"Accounts Receivable ({cust_name}) +{sh.amount(plan.total)}")
                untaxed = plan.tax.untaxed if plan.tax and plan.tax.by_tax else plan.total
                sh.book(f"Sales +{sh.amount(untaxed)}")
                for item in plan.tax.by_tax if plan.tax else []:
                    sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
            else:
                assert plan.rate_spelling is not None
                discounted = [p.amount - share for p, share in zip(
                    plan.priced or [], s.split_discount(
                        ctx, [p.amount for p in plan.priced or []], plan.discount, inv_ccy))]
                taxed_by_no = plan.tax.by_no if plan.tax and plan.tax.by_tax else None
                credits = s.sale_leg_bases(discounted, taxed_by_no,
                                           list(range(1, len(plan.priced or []) + 1)))
                if credits is None:
                    credits = discounted
                func_total = s.convert_to_books(ctx, plan.total, inv_ccy, plan.rate_spelling)
                sh.book(f"Accounts Receivable ({cust_name}) +{fmt(plan.total, inv_ccy)} {inv_ccy} = "
                        f"{sh.amount(func_total)} {ctx.currency}")
                line_functionals = [s.convert_to_books(ctx, amt, inv_ccy, plan.rate_spelling)
                                    for amt in credits]
                for amt, func in zip(credits, line_functionals):
                    sh.book(f"Sales +{fmt(amt, inv_ccy)} {inv_ccy} = {sh.amount(func)} {ctx.currency}")
                tax_functionals = []
                for item in plan.tax.by_tax if plan.tax else []:
                    func = s.convert_to_books(ctx, item["amount"], inv_ccy, plan.rate_spelling)
                    tax_functionals.append(func)
                    sh.book(f"{item['name']} +{fmt(item['amount'], inv_ccy)} {inv_ccy} = "
                            f"{sh.amount(func)} {ctx.currency}")
                remainder = (sum(line_functionals, Decimal(0)) + sum(tax_functionals, Decimal(0))
                             - func_total)
                if remainder != 0:
                    exchange = ledger.account_by_type(ctx, "exchange_gain_loss_realised")
                    if remainder > 0:
                        sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(remainder)}")
                    else:
                        sh.book(f"{exchange['name']} ({exchange['number']}) +{sh.amount(-remainder)}")
            _stock_books(sh, ctx, getattr(plan.stock, "lines", []) or [])
    ss.warn_second_runs(sh, ctx, _second_issues(ctx, chosen))
    if left > 0:
        sh.warning(f"{left} more invoice{'s' if left != 1 else ''} due: approve this card, then make the next.")
    if any(plan.email_note == "not sent, no email sender" for plan in chosen):
        sh.warning(_no_sender_warning(ctx, "email the invoices"))
    for plan in chosen:
        if plan.cannot is None and plan.email_note == "no address":
            sh.warning(f"{plan.due.sched['number']} run {plan.due.run_no}: the customer has no email address, "
                       "so nothing is emailed.")
    said: set[str] = set()
    for plan in made:
        for words in _unknown_words(plan):
            if words not in said:  # the same item on two schedules is named once
                said.add(words)
                sh.warning(words)
    sh.title("Make due recurring invoices")
    smtp_ok, sender, folder_ok = email_state
    token = state_token(as_of, smtp_ok, sender and (
        sender.from_address, sender.from_name, sender.reply_to), folder_ok,
        *[(p.due.sched["id"], p.due.run_no, p.due.run_day, p.due.post_day, p.total, p.cannot,
           p.email_to, p.email_note, *p.unknown) for p in chosen], left,
        *[(f["id"], f["file_id"], f["sha256"]) for p in chosen for f in (p.files or [])])
    # the approval amount: every invoice this card makes, at its books total; a draft at the total it would post
    books_total = Decimal(0)
    for plan in made:
        inv_ccy = plan.due.sched["currency"]
        books_total += plan.total if inv_ccy == ctx.currency else s.convert_to_books(
            ctx, plan.total, inv_ccy, plan.rate_spelling or "")
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=books_total))


def read_set_make(ctx: Ctx, inp: MakeDue) -> list[tuple[str, str]]:
    as_of = _check_make_date(ctx, inp)
    due = _due_for_make(ctx, as_of, inp.schedules)
    email_state = _email_state(ctx)
    plans = [_plan_run(ctx, r, email_state) for r in due[:BATCH_LIMIT]]
    rows: list[tuple[str, str]] = [("company", ctx.company_id)]
    try:
        rows.append(("fiscal_period", ledger.find_period(ctx, as_of)["id"]))
    except Refusal:
        pass
    _, sender, _ = email_state
    if any(p.due.sched["email"] and p.due.sched["submit"] for p in plans if p.cannot is None):
        rows.append(("plugin_install", "email"))
        rows.append(("plugin_install", "email_folder"))
        if sender is not None and sender.read_entry is not None:
            rows.append(sender.read_entry)
    seen_periods: set[str] = set()
    for plan in plans:
        r = plan.due
        rows.append(("sales_recurring", r.sched["id"]))
        rows.append(("party", r.customer["id"]))
        if plan.files:
            rows.extend(("attachment", f["id"]) for f in plan.files)
        for ln in schedule_lines(ctx, r.sched["id"]):
            rows.append(("sales_recurring_line", ln["id"]))
            rows.append(("item", ln["item_id"]))
        for rec in run_records(ctx, r.sched["id"]).values():
            rows.append(("sales_recurring_run", rec["id"]))
        for day in {r.run_day, r.post_day}:
            if day is None:
                continue
            try:
                pid = ledger.find_period(ctx, day)["id"]
            except Refusal:
                continue
            if pid not in seen_periods:
                seen_periods.add(pid)
                rows.append(("fiscal_period", pid))
        if plan.tax is not None:
            rows.extend([("tax_rate", tid) for tid in plan.tax.rate_ids])
            if plan.tax.on:  # an exemption decides if the stored tax is charged, and the words of the run
                exempt = s.exempt_row_id(ctx, r.customer["id"])
                if exempt is not None:
                    rows.append(("tax_exempt_party", exempt))
        if plan.rate_spelling is not None and r.post_day is not None:
            try:
                found = call_service(ctx, "sales", "currency.lookup_rate",
                                     {"currency": r.sched["currency"], "date": r.post_day.isoformat()})
                rid = found.get("id")
                if rid is not None:
                    rows.append(("currency_rate", rid))
            except Refusal:
                pass
        stock = getattr(plan.stock, "read_set", None)
        if stock:
            rows.extend(list(stock))
    rows.extend(("sales_order", found.order_id) for _, unbilled, _ in _second_issues(ctx, plans)
                for found in unbilled)
    # dedupe, keep order
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in rows:
        if entry not in seen:
            seen.add(entry)
            out.append(entry)
    return out


def commit_make(ctx: Ctx, inp: MakeDue, key: str) -> Result:
    as_of = _check_make_date(ctx, inp)
    due = _due_for_make(ctx, as_of, inp.schedules)
    if not due:
        raise Refusal("No recurring invoices are due.", "nothing_due")
    approved = ctx.extra.get("recurring_email")
    if approved is None:
        approved = _email_state(ctx)

    def check_email() -> None:
        if _email_state(ctx) != approved:
            from erpclaw_core.approvals import Changed
            raise Changed()

    check_email()
    plans = [_plan_run(ctx, r, approved) for r in due]
    # same choosing as the preview
    chosen: list[RunPlan] = []
    book_count, line_count = 0, 4
    for plan in plans:
        if plan.cannot is not None:
            need_lines, need_books = 1, 0
        else:
            n_lines = len(plan.priced or [])
            need_lines = 2 + n_lines + (1 if plan.due.moved else 0)
            n_post = len(plan.posting_lines or []) + len(getattr(plan.stock, "lines", []) or [])
            need_books = n_post
        n_inv = sum(1 for c in chosen if c.cannot is None) + (0 if plan.cannot is not None else 1)
        if n_inv > BATCH_LIMIT or line_count + need_lines > 95 or book_count + need_books > 48:
            break
        chosen.append(plan)
        line_count += need_lines
        book_count += need_books
    if not chosen:
        chosen = plans[:1]
    left = len(plans) - len(chosen)
    made: list[tuple[str, str, Decimal, str]] = []
    cannot = 0
    unsent = False  # an invoice was made whose mail these books cannot send
    smtp_ok, sender, _ = approved
    for plan in chosen:
        r = plan.due
        if plan.cannot is not None or r.post_day is None or plan.priced is None:
            cannot += 1
            continue
        sched = r.sched
        # items by stored id (never the owner's words at commit)
        stored = schedule_lines(ctx, sched["id"])
        item_ids = [ln["item_id"] for ln in stored]
        items = {row["id"]: dict(row) for row in ctx.conn.execute(select(m.item).where(
            m.item.c.company_id == ctx.company_id, m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
        lines: list[tuple[dict, Decimal]] = []
        rates: list[Decimal] = []
        taxes: list[list[str]] = []
        for ln in stored:
            item = items.get(ln["item_id"])
            if item is None:
                cannot += 1
                break
            lines.append((item, to_decimal(ln["quantity"])))
            rates.append(to_decimal(ln["rate"]))
            taxes.append(_tax_names(ctx, ln["taxes"], r.post_day))
        else:
            pass
        if len(lines) != len(stored):
            continue
        send = bool(plan.email_to)
        use_sender = sender if send and smtp_ok and sender is not None else None
        run_id = new_id()
        check_email()
        from . import attachments as at

        sched_files = (ctx.extra.get("recurring_files") or {}).get(sched["id"], []) \
            if sched["attach_files"] else []
        manual_mail = send and bool(sched_files)
        run_percent, run_amount = _run_discount(sched)
        created = s.create_invoice(
            ctx, r.customer, lines, r.post_day, submit=bool(sched["submit"]),
            email=(send and not manual_mail),
            operation_key=None, sender=None if manual_mail else use_sender, email_check=check_email,
            rates=rates, discount_percent=run_percent, discount_amount=run_amount,
            line_taxes=taxes, currency=sched["currency"], rate_spelling=plan.rate_spelling,
            recurring_run_id=run_id)
        copied: list = []
        if sched_files:
            copied = at.copy_files(ctx, person=ctx.actor, rows=sched_files, to_type="sales_invoice",
                                   to_id=created["id"], operation_key=key)
        if manual_mail:
            check_email()
            subject, body = s.invoice_email(r.customer, created["number"], plan.priced, created["total"],
                                            created["due"], ctx, currency=sched["currency"])
            outbox.enqueue(ctx, "send_message", plan.email_to, subject, body, None, sender=use_sender,
                           attachments=at.snapshot_attachments(at.files_snapshot(copied)))
        try:
            ctx.conn.execute(run.insert().values(
                id=run_id, company_id=ctx.company_id, recurring_id=sched["id"], run_no=r.run_no,
                run_date=r.run_day, state="made", invoice_id=created["id"], operation_key=key,
                created_at=now()))
        except Exception as exc:
            from sqlalchemy.exc import IntegrityError
            if isinstance(exc, IntegrityError) and "uq_sales_recurring_run_no" in str(exc):
                raise Refusal("No recurring invoices are due.", "nothing_due") from None
            raise
        # ending: no future run left
        records = run_records(ctx, sched["id"])
        if next_run({**sched, "state": "active"}, records) is None:
            ctx.conn.execute(recurring.update().where(recurring.c.id == sched["id"]).values(state="ended"))
        audit(ctx, "make_due_invoices", "sales_invoice", created["id"],
              detail={"number": created["number"], "schedule": sched["number"], "run_no": r.run_no})
        made.append((created["number"], sched["number"], to_decimal(created["total"]), sched["currency"]))
        unsent = unsent or plan.email_note == "not sent, no email sender"
    # result text with home totals as amounts, in card order
    sh = Shown(ctx.currency)
    figures: list[str] = []
    for inv, sched_no, total, ccy in made:
        if ccy == ctx.currency:
            figures.append(_money(sh, total, "total", inv))
        else:
            figures.append(f"{fmt(total, ccy)} {ccy}")
    if made:
        text = f"Made {len(made)} invoice{'s' if len(made) != 1 else ''}: " + ", ".join(
            f"{inv} ({fig})" for (inv, _, _, _), fig in zip(made, figures)) + "."
    else:
        text = "Made no invoice."
    if unsent:
        way = outbox.way_to_email(ctx.conn, "email the invoices")
        text += f" No email went out: these books have no email sender. {way}."
    if cannot:
        text += f" {cannot} run{'s' if cannot != 1 else ''} cannot be made."
    if left:
        text += f" {left} more due: make the next card."
    data = {"invoices": [{"invoice": inv, "schedule": s, "total": str(t), "currency": c}
                         for inv, s, t, c in made], "cannot": cannot, "left": left}
    return Result(text, data, figures, sh.amounts)


def make_by_key(ctx: Ctx, key: str) -> Result | None:
    rows = [dict(r) for r in ctx.conn.execute(select(run).where(
        run.c.operation_key == key, run.c.state == "made")).mappings()]
    if not rows:
        return None
    made: list[tuple[str, str, Decimal, str]] = []
    for r in sorted(rows, key=lambda x: (x["run_date"], x["run_no"])):
        inv = dict(ctx.conn.execute(select(t.invoice).where(
            t.invoice.c.id == r["invoice_id"])).mappings().one())
        sched = dict(ctx.conn.execute(select(recurring).where(
            recurring.c.id == r["recurring_id"])).mappings().one())
        made.append((inv["number"], sched["number"], to_decimal(inv["total"]), inv["currency"]))
    sh = Shown(ctx.currency)
    figures: list[str] = []
    for inv, _, total, ccy in made:
        if ccy == ctx.currency:
            figures.append(_money(sh, total, "total", inv))
        else:
            figures.append(f"{fmt(total, ccy)} {ccy}")
    text = f"Made {len(made)} invoice{'s' if len(made) != 1 else ''}: " + ", ".join(
        f"{inv} ({fig})" for (inv, _, _, _), fig in zip(made, figures)) + "."
    data = {"invoices": [{"invoice": inv, "schedule": s, "total": str(t), "currency": c}
                         for inv, s, t, c in made], "cannot": 0, "left": 0}
    return Result(text, data, figures, sh.amounts)


# ---------------------------------------------------------------- due_work service (for the daily timer)
class DueWorkIn(ServiceModel):
    date: dt.date | None = None


class DueWorkOut(ServiceModel):
    count: int
    summary: str


def due_work_fn(ctx: Ctx, inp: DueWorkIn) -> dict:
    """How many recurring runs are due: the daily timer's read service."""
    as_of = inp.date or ctx.today
    rows = _due_rows(ctx, as_of)
    count = len(rows)
    if count == 0:
        summary = "No recurring invoices are due."
    elif count == 1:
        summary = "1 recurring invoice is due."
    else:
        summary = f"{count} recurring invoices are due."
    return {"count": count, "summary": summary}


DUE_WORK = Service("due_work", "read", DueWorkIn, DueWorkOut, due_work_fn)


class RecurringTaxesIn(ServiceModel):
    item_ids: list[str]


class RecurringTaxRow(ServiceModel):
    number: str
    customer: str
    item_id: str
    taxes: list[str]


class RecurringTaxesOut(ServiceModel):
    rows: list[RecurringTaxRow]


def recurring_taxes_fn(ctx: Ctx, inp: RecurringTaxesIn) -> dict:
    """The lines of the repeating invoices that are not ended and bill one of the items, each with the names of
    the taxes it keeps (none: an empty list). The tax app reads this to name those that keep another tax."""
    wanted = set(inp.item_ids)
    if not wanted:
        return {"rows": []}
    rows = []
    schedules = ctx.conn.execute(select(recurring.c.id, recurring.c.number, recurring.c.customer_id).where(
        recurring.c.company_id == ctx.company_id, recurring.c.state != "ended").order_by(
        recurring.c.number)).mappings().all()
    for sched in schedules:
        for ln in schedule_lines(ctx, sched["id"]):
            if ln["item_id"] in wanted:
                rows.append({"number": sched["number"], "customer": _customer_name(ctx, sched["customer_id"]),
                             "item_id": ln["item_id"], "taxes": _tax_names(ctx, ln["taxes"], ctx.today)})
    return {"rows": rows}


RECURRING_TAXES = Service("recurring_taxes", "read", RecurringTaxesIn, RecurringTaxesOut, recurring_taxes_fn)


# ---------------------------------------------------------------- contracts
CREATE_CONTRACT = WriteContract(
    "create_recurring_invoice", "sales", "write",
    "Bill a customer again and again on a schedule.",
    CreateRecurring, preview=preview_create, commit=commit_create,
    find_by_operation_key=create_by_key, read_set=read_set_create, amounts=("total",),
    # Like a quote, the schedule stores rates and amounts and posts nothing.
    moves_money=False, policy_class="ask", no_date_reason={"en": "A schedule posts nothing until its runs are made."})

CHANGE_CONTRACT = WriteContract(
    "change_recurring_invoice", "sales", "write",
    "Change a recurring invoice's lines, end or options. Runs already made do not change.",
    ChangeRecurring, preview=preview_change, commit=commit_change,
    find_by_operation_key=change_by_key, read_set=read_set_change, amounts=("total",),
    # Like a quote change, the schedule stores rates and amounts and posts nothing.
    moves_money=False, policy_class="ask", no_date_reason={"en": "Changing a schedule posts nothing to the books."})

PAUSE_CONTRACT = WriteContract(
    "pause_recurring_invoice", "sales", "write",
    "Pause a recurring invoice: no runs are due while paused.",
    OneSchedule, preview=preview_pause, commit=commit_pause,
    find_by_operation_key=pause_by_key, read_set=read_set_one, amounts=(),
    moves_money=False, policy_class="ask", no_date_reason={"en": "Pausing a schedule posts nothing to the books."})

RESUME_CONTRACT = WriteContract(
    "resume_recurring_invoice", "sales", "write",
    "Resume a paused recurring invoice. Runs before today are skipped, not billed.",
    OneSchedule, preview=preview_resume, commit=commit_resume,
    find_by_operation_key=resume_by_key, read_set=read_set_one, amounts=(),
    moves_money=False, policy_class="ask", no_date_reason={"en": "Resuming a schedule posts nothing to the books."})

END_CONTRACT = WriteContract(
    "end_recurring_invoice", "sales", "write",
    "End a recurring invoice: no more invoices from it.",
    OneSchedule, preview=preview_end, commit=commit_end,
    find_by_operation_key=end_by_key, read_set=read_set_one, amounts=(),
    moves_money=False, policy_class="ask", no_date_reason={"en": "Ending a schedule posts nothing to the books."})

SKIP_CONTRACT = WriteContract(
    "skip_recurring_run", "sales", "write",
    "Skip one run of a recurring invoice: no invoice for that date.",
    SkipRun, preview=preview_skip, commit=commit_skip,
    find_by_operation_key=skip_by_key, read_set=read_set_skip, amounts=(),
    moves_money=False, policy_class="ask", no_date_reason={"en": "Skipping a run posts nothing to the books."})

LIST_CONTRACT = Contract(
    "list_recurring_invoices", "sales", "read",
    "List recurring invoices with their next run date and runs made.",
    ListRecurring, run=list_recurring, amounts=("total",))

DUE_CONTRACT = Contract(
    "list_due_invoices", "sales", "read",
    "List the recurring runs due on or before a date, with dates and totals.",
    ListDue, run=list_due, amounts=("total",))

MAKE_CONTRACT = WriteContract(
    "make_due_invoices", "sales", "write",
    "Make the due recurring invoices: one card lists each invoice to make.",
    MakeDue, preview=preview_make, commit=commit_make,
    find_by_operation_key=make_by_key, read_set=read_set_make, amounts=("total",),
    moves_money=True, policy_class="ask")

CONTRACTS = [CREATE_CONTRACT, CHANGE_CONTRACT, PAUSE_CONTRACT, RESUME_CONTRACT, END_CONTRACT,
             SKIP_CONTRACT, LIST_CONTRACT, DUE_CONTRACT, MAKE_CONTRACT]
SERVICES = [DUE_WORK, RECURRING_TAXES]
