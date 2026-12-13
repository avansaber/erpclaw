"""The payments check: settle pay links, read each provider, stage new findings.

The connector's poll runs in the daily tick and when asked, never on a
page load. For each provider in scope it settles unconfirmed links from
the provider's link list, reads every resource from its saved cursor,
and stages new findings in the connector's state tables. It posts
nothing and makes no card.

One object the books cannot take never stops the check: the read names
it, the check holds it apart (`held`) and reads that list again without
it, and every other object stages as usual. A fee taken in another
currency than its result's is kept apart too, never staged in the
result's currency. A payment taken through a pay link the owner closed
is held for the owner's check, never staged. A provider whose answers
cannot be read, or whose host or key refuses, ends its own check with
words; the other providers are checked, and the daily line says which
check could not finish.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.accounts import merged_ids
from erpclaw_core.common import Ctx, Refusal, company_now, new_id
from erpclaw_core.contracts import Contract, Input, Result
from erpclaw_core.dates import day_of_timestamp
from erpclaw_core.declarations import Poll, ToolPlace
from erpclaw_core import models as m
from erpclaw_core.money import canonical, to_decimal

from . import held as kept
from . import payouts
from . import providers
from . import settings as pay_settings
from . import tables as t
from .findings import Watch
from .staged import result_amount, result_text


class CheckInput(Input):
    provider: Literal["stripe", "paypal"] | None = Field(
        default=None,
        description=("Which provider to check: stripe or paypal. Leave empty to check "
                     "each provider that has settings or a pay link."))


_RUN_END = ("outside_budget", "outside_time")
# What ends one provider's check with its words: its key, its limit, its host that did not answer, or an answer that
# cannot be read and names no one object to hold. The other providers are still checked.
_PROVIDER_END = ("key_refused", "rate_limited", "provider_answer_bad", "provider_refused", "outside_unavailable",
                 "no_key")
_LINK_STATES_OPEN = ("unknown", "made")
_LINK_CLOSED = "closed"

def _zone_name(ctx: Ctx) -> str:
    return ctx.extra.get("time_zone") or "UTC"


def _day_start(day, zone: ZoneInfo) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=zone).timestamp())


def _link_day(ctx: Ctx, value):
    """The company day a link was made, through the shared day rule."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return day_of_timestamp(ctx, int(value.timestamp()))


def _matches(updates: list[dict], row: dict) -> list[dict]:
    """The link updates for one link row: by its idempotency key first,
    else by its provider id, else by its invoice number."""
    keyed = [u for u in updates if u.get("key") and u.get("key") == row["idempotency_key"]]
    if keyed:
        return keyed
    mine = row.get("provider_link_id")
    if mine:
        by_id = [u for u in updates if u.get("provider_link_id") == mine]
        if by_id:
            return by_id
    return [u for u in updates if u.get("invoice") and u.get("invoice") == row["invoice_number"]]


def _usable(update: dict) -> bool:
    found = update.get("provider_link_id")
    return isinstance(found, str) and bool(found)


class _Check:
    """One run of the check over the providers in scope."""

    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.zone = ZoneInfo(_zone_name(ctx))
        self.day_start = _day_start(ctx.today, self.zone)
        self.now = company_now(_zone_name(ctx))
        self.over = False
        self.retried: set[tuple[str, str]] = set()
        self.fees_held: list[dict] = []
        self.links_held: list[dict] = []

    def scope(self, want: str | None) -> list[str]:
        """The providers this run checks: the named one, or each available
        provider that has settings or a link."""
        if want is not None:
            if not providers.available(want):
                raise Refusal(f"{providers.title(want)} is not available in these books.",
                              "provider_unavailable")
            return [want]
        out = []
        for name in providers.PROVIDERS:
            if not providers.available(name):
                continue
            if self.setting(name) is not None or self.has_link(name):
                out.append(name)
        return out

    def setting(self, provider: str) -> dict | None:
        """The provider's set-up row, or None when it is not set up."""
        try:
            row = pay_settings.setting(self.ctx, provider)
        except Refusal as exc:
            if exc.code == "payments_not_set_up":
                return None
            raise
        return dict(row)

    def has_link(self, provider: str) -> bool:
        return self.ctx.conn.execute(select(t.link.c.id).where(
            t.link.c.company_id == self.ctx.company_id,
            t.link.c.provider == provider).limit(1)).first() is not None

    def links(self, provider: str) -> list[dict]:
        rows = self.ctx.conn.execute(select(t.link).where(
            t.link.c.company_id == self.ctx.company_id,
            t.link.c.provider == provider).order_by(
                t.link.c.created_at, t.link.c.id)).mappings().all()
        return [dict(row) for row in rows]

    def unsettled(self, provider: str) -> list[dict]:
        """The links a read can still settle: unknown rows, and rows
        switched off without confirmation."""
        return [row for row in self.links(provider)
                if row["state"] == "unknown"
                or (row["state"] == "off" and row["off_confirmed"] is False)]

    def watch(self, provider: str) -> Watch:
        """What the reads match against: the invoice numbers of the
        provider's links in any state but failed, the charge ids of its
        paid findings, and its unsettled links."""
        links = self.links(provider)
        invoices: list[str] = []
        for row in links:
            if row["state"] != "failed" and row["invoice_number"] not in invoices:
                invoices.append(row["invoice_number"])
        charges: list[str] = []
        for (charge,) in self.ctx.conn.execute(select(t.finding.c.charge_id).where(
                t.finding.c.company_id == self.ctx.company_id,
                t.finding.c.provider == provider,
                t.finding.c.kind == "paid",
                t.finding.c.charge_id.is_not(None))).all():
            if charge and charge not in charges:
                charges.append(charge)
        open_rows = tuple((row["invoice_number"], row["provider_link_id"], row["state"])
                           for row in links
                           if row["state"] in _LINK_STATES_OPEN
                           or (row["state"] == "off" and row["off_confirmed"] is False))
        return Watch(invoices=tuple(invoices), charges=tuple(charges), links=open_rows,
                     held=kept.held_ids(self.ctx, provider))

    def start(self, provider: str) -> str:
        """The first cursor of a resource with none: 00:00 in the
        company's time zone of the earliest of the books' today and the
        day each unknown or made link of the provider was made."""
        day = self.ctx.today
        for row in self.links(provider):
            if row["state"] not in _LINK_STATES_OPEN:
                continue
            made = _link_day(self.ctx, row["created_at"])
            if made is not None and made < day:
                day = made
        return str(_day_start(day, self.zone))

    def state(self, provider: str, resource: str) -> dict | None:
        row = self.ctx.conn.execute(select(t.provider_state).where(
            t.provider_state.c.company_id == self.ctx.company_id,
            t.provider_state.c.provider == provider,
            t.provider_state.c.resource == resource)).mappings().first()
        return dict(row) if row is not None else None

    def save_state(self, provider: str, resource: str, cursor: str, balance: dict | None) -> None:
        """Keep a completed read's cursor and time, and the balance read's
        balance by currency."""
        held = json.dumps(balance, sort_keys=True) if balance is not None else None
        saved = self.state(provider, resource)
        if saved is None:
            self.ctx.conn.execute(t.provider_state.insert().values(
                id=new_id(), company_id=self.ctx.company_id, provider=provider,
                resource=resource, cursor=cursor, complete_at=self.now, balance_json=held))
        else:
            t.set_provider_state(self.ctx.conn, saved["id"], cursor, self.now,
                                 held if held is not None else saved["balance_json"])

    def touch(self, row: dict, **values) -> None:
        """Change a link row's state and provider answer."""
        new = {**row, **values}
        t.set_link(self.ctx.conn, row["id"], new["provider_link_id"], new["url"], new["state"],
                   new["off_confirmed"], self.now)

    def refresh(self, row: dict, **values) -> None:
        """Change a finding row's kind, amounts or state."""
        new = {**row, **values}
        t.set_finding(self.ctx.conn, row["id"], new["kind"], new["amount"], new["fee"],
                      new["arrival_on"], new["state"], new["posted_ref"], new["posted_at"],
                      new["link_id"], new["invoice_number"])

    def settle(self, provider: str, links, updates: list[dict], unsettled: list[str]) -> None:
        """Settle each unsettled link from the provider's link updates. An
        unknown row with one live match becomes made; with none, failed;
        with two or more it stays unknown and is named. An off row whose
        match is still live gets the approved switch-off again; an idle or
        missing match confirms it."""
        for row in self.unsettled(provider):
            found = _matches(updates, row)
            live = [u for u in found if u.get("active")]
            if row["state"] == "unknown":
                usable = [u for u in live if _usable(u)]
                if len(usable) == 1:
                    self.make(row, usable[0])
                elif not live:
                    self.touch(row, state="failed")
                elif row["invoice_number"] not in unsettled:
                    unsettled.append(row["invoice_number"])
            elif not live:
                self.touch(row, off_confirmed=True)
            elif (provider, row["id"]) not in self.retried:
                self.retried.add((provider, row["id"]))
                target = row.get("provider_link_id") or live[0].get("provider_link_id")
                if isinstance(target, str) and target and links.switch_off(self.ctx, target):
                    self.touch(row, off_confirmed=True)

    def make(self, row: dict, update: dict) -> None:
        url = update.get("url")
        self.touch(row, provider_link_id=update["provider_link_id"], state="made",
                   url=url if isinstance(url, str) and url.startswith("https://") else None)

    def existing(self, provider: str, object_id: str) -> dict | None:
        row = self.ctx.conn.execute(select(t.finding).where(
            t.finding.c.company_id == self.ctx.company_id,
            t.finding.c.provider == provider,
            t.finding.c.object_id == object_id)).mappings().first()
        return dict(row) if row is not None else None

    def paid_by_charge(self, provider: str, charge: str) -> dict | None:
        row = self.ctx.conn.execute(select(t.finding).where(
            t.finding.c.company_id == self.ctx.company_id,
            t.finding.c.provider == provider,
            t.finding.c.kind == "paid",
            t.finding.c.charge_id == charge).order_by(
                t.finding.c.staged_at, t.finding.c.id)).mappings().first()
        return dict(row) if row is not None else None

    def link_for(self, provider: str, invoice: str) -> dict | None:
        rows = [row for row in self.links(provider)
                if row["invoice_number"] == invoice and row["state"] != "failed"]
        if not rows:
            return None
        live = [row for row in rows if row["state"] in _LINK_STATES_OPEN]
        return live[0] if live else rows[-1]

    def mark_paid(self, link_id: str) -> None:
        """A paid finding pays its link when the link is made or unknown;
        a link switched off stays off. A paid link stays paid, also when
        the owner undoes its payment's posting later: the payment happened
        at the provider, and a reopened link could take it a second time
        (`posting_undone` says so where the link shows)."""
        row = self.ctx.conn.execute(select(t.link).where(
            t.link.c.company_id == self.ctx.company_id,
            t.link.c.id == link_id)).mappings().first()
        if row is not None and row["state"] in _LINK_STATES_OPEN:
            self.touch(dict(row), state="paid")

    def stage(self, provider: str, finding) -> dict | None:
        """Stage one finding. A new object is inserted staged; an object
        whose kind changed is updated, staged again and counts as new; a
        won dispute closes its opened row; a failed payout closes its staged
        row, or stages the reversal of its posted one (`payout_failed`); an
        unchanged object is not new. A fee in another currency than the result's is kept apart, never
        in the staged row (`held.keep_fee`); its held entry, when it is
        held, goes to `fees_held`. Returns the staged entry, or None when
        nothing counts."""
        entry = self._stage(provider, finding)
        if entry is not None:
            fee_held = kept.keep_fee(self.ctx, provider, finding, entry["invoice_number"], self.now)
            if fee_held is not None:
                self.fees_held.append(fee_held)
        return entry

    def closed_link(self, provider: str, finding) -> dict | None:
        """The pay link a new payment came through, when these books closed it (`close_link`); else None."""
        if finding.kind != "paid" or not finding.payment_link:
            return None
        row = self.ctx.conn.execute(select(t.link).where(
            t.link.c.company_id == self.ctx.company_id, t.link.c.provider == provider,
            t.link.c.provider_link_id == finding.payment_link)).mappings().first()
        return dict(row) if row is not None and row["state"] == _LINK_CLOSED else None

    def hold_closed(self, provider: str, finding, link: dict) -> None:
        """Hold a payment taken through a closed link for the owner's check, with words: it is never staged, so no
        card posts it as the invoice's payment by itself. A later check skips its id."""
        invoice = finding.invoice or link["invoice_number"]
        words = kept.closed_link_words(provider, finding.object_id, finding.amount, finding.currency,
                                       finding.payment_link, invoice)
        entry = kept.keep_held(self.ctx, provider, finding.object_id, "payment", invoice, words, self.now,
                               link=finding.payment_link)
        if entry is not None:
            self.links_held.append(entry)

    def _stage(self, provider: str, finding) -> dict | None:
        fee = finding.fee if finding.fee_currency in (None, finding.currency) else None
        row = self.existing(provider, finding.object_id)
        if row is None:
            if finding.kind in ("dispute_won", "payout_failed"):
                return None
            closed = self.closed_link(provider, finding)
            if closed is not None:
                self.hold_closed(provider, finding, closed)
                return None
            invoice, link_id = finding.invoice, None
            if invoice is None and finding.charge_id is not None:
                paid = self.paid_by_charge(provider, finding.charge_id)
                if paid is not None:
                    invoice, link_id = paid["invoice_number"], paid["link_id"]
            if invoice is not None and link_id is None:
                link = self.link_for(provider, invoice)
                link_id = link["id"] if link is not None else None
            self.ctx.conn.execute(t.finding.insert().values(
                id=new_id(), company_id=self.ctx.company_id, provider=provider,
                kind=finding.kind, object_id=finding.object_id, charge_id=finding.charge_id,
                link_id=link_id, invoice_number=invoice, currency=finding.currency,
                amount=finding.amount, fee=fee, occurred_on=finding.occurred_on,
                arrival_on=finding.arrival_on, state="staged", staged_at=self.now))
            if finding.kind == "paid" and link_id is not None:
                self.mark_paid(link_id)
            return {"kind": finding.kind, "invoice_number": invoice, "amount": finding.amount,
                    "currency": finding.currency, "arrival_on": finding.arrival_on,
                    "object_id": finding.object_id}
        if finding.kind == "dispute_won":
            if row["state"] != "closed":
                self.refresh(row, state="closed")
            return None
        if finding.kind == "payout_failed":
            return self.payout_failed(row, finding)
        if row["kind"] == finding.kind:
            return None
        self.refresh(row, kind=finding.kind, amount=finding.amount, fee=fee,
                     arrival_on=finding.arrival_on, state="staged")
        return {"kind": finding.kind, "invoice_number": row["invoice_number"], "amount": finding.amount,
                "currency": finding.currency, "arrival_on": finding.arrival_on, "object_id": finding.object_id}

    def payout_failed(self, row: dict, finding) -> dict | None:
        """A payout the provider shows failed or canceled. Staged, it closes and never posts. Posted, it is staged
        again as a failed payout, which the results card reverses; its posting reference stays the transfer it
        went out as. A transfer the owner already reversed leaves nothing to reverse: the row closes. Returns
        the staged entry, or None when nothing counts."""
        if row["kind"] != "payout":
            return None
        if row["state"] == "staged":
            self.refresh(row, state="closed")
            return None
        if row["state"] != "posted":
            return None
        if payouts.posted_transfer(self.ctx, row["posted_ref"]) is None:
            self.refresh(row, kind="payout_failed", state="closed")
            return None
        self.refresh(row, kind="payout_failed", state="staged")
        return {"kind": "payout_failed", "invoice_number": None, "amount": row["amount"],
                "currency": row["currency"], "arrival_on": row["arrival_on"], "object_id": row["object_id"]}

    def hold(self, provider: str, refused: Refusal) -> dict | None:
        """Hold the one object a read named in its refusal; its held entry when it is new, else None."""
        return kept.hold(self.ctx, provider, refused.data["object_id"], refused.data.get("what") or "result",
                         refused.data.get("invoice"), refused.data.get("why") or "its answer could not be read",
                         self.now)

    def read(self, provider: str, reads, resource: str, cursor: str, watch: Watch, held: list[dict]):
        """One resource's page and the watch it was read with. When the read names one object it cannot take,
        that object is held and the resource is read again without it; each object is held once, so the reads
        end."""
        while True:
            try:
                return reads.read(self.ctx, resource, cursor, self.day_start, watch), watch
            except Refusal as exc:
                named = exc.data.get("object_id")
                if exc.code != "provider_answer_bad" or not isinstance(named, str) or named in watch.held:
                    raise
                entry = self.hold(provider, exc)
                if entry is not None:
                    held.append(entry)
                watch = replace(watch, held=(*watch.held, named))

    def check_provider(self, provider: str) -> tuple[dict, list[dict]]:
        """Check one provider: settle its links, read each resource from
        its cursor, stage the findings. Returns its answer and the new
        entries in read order. A check that could not finish is noted for
        the daily line; one that finished clears the note."""
        links = providers.links_module(provider)
        reads = providers.reads_module(provider)
        resources = list(reads.RESOURCES)
        new: list[dict] = []
        held: list[dict] = []
        unshown: list[str] = []
        self.fees_held = []
        self.links_held = []
        seen: dict[str, int] = {}
        balance: dict[str, str] = {}
        unsettled: list[str] = []
        incomplete: list[str] = []
        error = ""
        if self.over:
            return self.answer(provider, new, balance, seen, unsettled, resources, error), new
        if self.unsettled(provider) and hasattr(links, "find_links"):
            try:
                updates = links.find_links(self.ctx)
            except Refusal as exc:
                if exc.code in _RUN_END:
                    self.over = True
                    return self.answer(provider, new, balance, seen, unsettled, resources, error), new
                if exc.code in _PROVIDER_END:
                    kept.note_check(self.ctx, provider, exc.message, self.now)
                    return self.answer(provider, new, balance, seen, unsettled, resources,
                                       exc.message), new
                raise
            self.settle(provider, links, list(updates or []), unsettled)
        watch = self.watch(provider)
        for index, resource in enumerate(resources):
            if self.over:
                incomplete.extend(resources[index:])
                break
            state = self.state(provider, resource)
            cursor = (state or {}).get("cursor") or self.start(provider)
            try:
                page, watch = self.read(provider, reads, resource, cursor, watch, held)
            except Refusal as exc:
                if exc.code in _RUN_END:
                    self.over = True
                    incomplete.extend(resources[index:])
                    break
                if exc.code in _PROVIDER_END:
                    error = exc.message
                    incomplete.extend(resources[index:])
                    break
                raise
            for finding in page.findings or ():
                entry = self.stage(provider, finding)
                if entry is not None:
                    new.append(entry)
            shown = None
            if page.balance is not None:
                shown = {code: canonical(total, code) for code, total in page.balance.items()}
                balance = shown
            unshown.extend(page.unshown or ())
            self.save_state(provider, resource, page.cursor, shown)
            seen.update(page.seen or {})
            if page.link_updates:
                self.settle(provider, links, list(page.link_updates), unsettled)
        if error or not incomplete:
            kept.note_check(self.ctx, provider, error or None, self.now)
        return self.answer(provider, new, balance, seen, unsettled, incomplete, error,
                           held + self.fees_held + self.links_held, unshown), new

    def answer(self, provider: str, new: list[dict], balance: dict[str, str],
               seen: dict[str, int], unsettled: list[str], incomplete: list[str],
               error: str, held: list[dict] | None = None, unshown: list[str] | None = None) -> dict:
        return {
            "provider": provider,
            "staged": len(new),
            "findings": [{"kind": entry["kind"], "invoice": entry["invoice_number"],
                          "amount": canonical(entry["amount"], entry["currency"]),
                          "currency": entry["currency"]} for entry in new],
            "held": list(held or []),
            "unshown": list(unshown or []),
            "balance": dict(balance),
            "seen": dict(seen),
            "clearing": self.clearing(provider, balance),
            "unsettled": list(unsettled),
            "incomplete": list(incomplete),
            "error": error,
        }

    def account_balances(self, account_id: str) -> dict[str, Decimal]:
        """The books' balance of one account by currency, debits less credits, with every account merged into it."""
        out: dict[str, Decimal] = {}
        for currency, debit, credit in self.ctx.conn.execute(select(
                m.ledger_entry.c.currency, m.ledger_entry.c.debit,
                m.ledger_entry.c.credit).where(
                    m.ledger_entry.c.company_id == self.ctx.company_id,
                    m.ledger_entry.c.account_id.in_(merged_ids(self.ctx, account_id)))).all():
            out[currency] = out.get(currency, Decimal(0)) + to_decimal(debit) - to_decimal(credit)
        return out

    def saved_balance(self, provider: str) -> dict[str, str]:
        """The provider's last saved balance by currency, or nothing. Only the balance read saves one; the rows
        the check keeps apart (`held`) are no balance."""
        rows = self.ctx.conn.execute(select(t.provider_state.c.balance_json).where(
            t.provider_state.c.company_id == self.ctx.company_id,
            t.provider_state.c.provider == provider,
            t.provider_state.c.resource == "balance").order_by(
                t.provider_state.c.resource)).scalars().all()
        for raw in rows:
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(data, dict) or not all(
                    isinstance(code, str) and isinstance(text, str)
                    for code, text in data.items()):
                continue
            try:
                {code: to_decimal(text) for code, text in data.items()}
            except ValueError:
                continue
            return dict(data)
        return {}

    def clearing(self, provider: str, balance: dict[str, str]) -> dict:
        """The clearing account's balance in the books against the
        provider's balance, by currency. Empty when the provider is not
        set up."""
        setting = self.setting(provider)
        if setting is None:
            return {}
        books = self.account_balances(setting["clearing_account_id"])
        held = dict(balance) or self.saved_balance(provider)
        out = {}
        for code in sorted(set(books) | set(held)):
            mine = books.get(code, Decimal(0))
            theirs = to_decimal(held[code]) if code in held else Decimal(0)
            out[code] = {"books": canonical(mine, code), "provider": canonical(theirs, code),
                         "difference": canonical(mine - theirs, code)}
        return out


def _provider_text(provider: str, answer: dict, rows: list[dict]) -> str:
    title = providers.title(provider)
    bits: list[str] = []
    if answer["staged"] == 1:
        bits.append(f"1 new result: {result_text(rows[0])}")
    elif answer["staged"]:
        bits.append(f"{answer['staged']} new results: "
                    + "; ".join(result_text(row) for row in rows))
    elif (not answer["incomplete"] and not answer["error"] and not answer["unsettled"]
          and not answer["held"]):
        bits.append("nothing new")
    if answer["balance"]:
        bits.append("balance " + ", ".join(f"{text} {code}"
                                           for code, text in answer["balance"].items()))
    if answer["unsettled"]:
        bits.append("unconfirmed links: " + ", ".join(answer["unsettled"]))
    if answer["incomplete"]:
        bits.append("not read yet: " + ", ".join(answer["incomplete"]))
    text = f"{title} payments: " + ". ".join(bits) + "." if bits else f"{title} payments:"
    for entry in answer["held"]:
        text += f" {entry['invoice']}: {entry['words']}" if entry["invoice"] else f" {entry['words']}"
    if answer["unshown"]:
        text += " Balance not shown: " + "; ".join(answer["unshown"]) + "."
    if answer["error"]:
        text += f" {answer['error']}"
    return text


def run_check(ctx: Ctx, inp: CheckInput) -> Result:
    """Run the check for the named provider, or for each provider with
    settings or a link."""
    check = _Check(ctx)
    if inp.provider is not None:
        check.scope(inp.provider)
        answer, rows = check.check_provider(inp.provider)
        return Result(text=_provider_text(inp.provider, answer, rows),
                      data=answer, amounts=[result_amount(row) for row in rows])
    parts = [(name, *check.check_provider(name)) for name in check.scope(None)]
    total = sum(answer["staged"] for _, answer, _ in parts)
    if total == 0:
        head = "No new payment results."
    elif total == 1:
        head = "1 new payment result."
    else:
        head = f"{total} new payment results."
    texts = [_provider_text(name, answer, rows) for name, answer, rows in parts]
    amounts = [result_amount(row) for _, _, rows in parts for row in rows]
    return Result(text=" ".join([head, *texts]) if texts else head,
                  data={"providers": [answer for _, answer, _ in parts], "staged": total},
                  amounts=amounts)


CHECK_CONTRACT = Contract(
    "check_payments", "payments", "read",
    ("Check Stripe for new payments, refunds, disputes and payouts, and PayPal for new payments, and stage them "
     "for posting. Confirms unsettled pay links first. Posts nothing; "
     "post what it staged with post_provider_results."),
    CheckInput, run=run_check, amounts=("value", "payout"))

CONTRACTS = [CHECK_CONTRACT]
DECLARES = {"tool_areas": {"check_payments": ToolPlace(area="payments", place=30)},
            "poll": Poll(read="check_payments", calls=20, seconds=120)}
