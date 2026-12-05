"""Import the staged feed lines of one bank account into a draft statement.

The person names the bank account and, optionally, the lines to leave
out by their date, signed amount and text. Every staged line, the left
out ones too, is shown to the bank's feed seam in code, so the card
flags each line that may repeat one already in the books. A flagged
line that the card imports carries a warning; a left out line is marked
skipped. Approval stores the imported lines in a new draft feed
statement and posts nothing.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import MoneyError, to_amount
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service
from erpclaw_core.text import same_text

from . import tables as t

NAME = "import_feed_lines"
CALLER = "bank_feeds"

LINE_CAP = 20
_EARLIER = re.compile(r"line (\d+)")


class SkipEntry(Input):
    date: dt.date = Field(description="The line's date, e.g. 2026-11-05.")
    amount: str = Field(min_length=1, max_length=40,
                        description="The line's signed amount, e.g. -45.50.")
    description: str = Field(max_length=500,
                             description="The line's text as the provider gives it.")


class ImportFeedLines(Input):
    bank_account: str = Field(min_length=1, max_length=200,
                              description="The bank account to import into, by name or number.")
    skip: list[SkipEntry] | None = Field(
        default=None, max_length=50,
        description="Lines to leave out, each by its date, signed amount and text.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Importing feed lines posts nothing, so it takes no date."""
        return True


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _plain_zero(value: Decimal) -> Decimal:
    return value.copy_abs() if value == 0 else value


@dataclass
class ImportPlan:
    bank: dict
    connection: dict
    maps: list[dict]
    staged: list[dict]
    skipped: set[str]
    preview: dict
    flags: dict[str, dict]


def _resolve_bank(ctx: Ctx, said: str) -> dict:
    found = paying_account(ctx, said, field="bank_account")
    if found.get("frozen") or found["is_group"] or found["account_type"] != "bank":
        raise Refusal(f"{found['number']} {found['name']} is not a bank account.",
                      "account_not_bank", field="bank_account")
    return found


def _bound_maps(ctx: Ctx, bank_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(t.account_map).where(
        t.account_map.c.company_id == ctx.company_id,
        t.account_map.c.bank_account_id == bank_id).order_by(
        t.account_map.c.provider_account_id)).mappings()]


def _staged(ctx: Ctx, maps: list[dict]) -> list[dict]:
    pairs = {(row["connection_id"], row["provider_account_id"]) for row in maps}
    if not pairs:
        return []
    rows = [dict(r) for r in ctx.conn.execute(select(t.staged_line).where(
        t.staged_line.c.company_id == ctx.company_id,
        t.staged_line.c.state == "staged")).mappings()]
    kept = [r for r in rows
            if (r["connection_id"], r["provider_account_id"]) in pairs]
    kept.sort(key=lambda r: (r["line_date"], r["fetched_at"],
                             r["provider_line_id"], r["id"]))
    return kept


def _service_lines(ctx: Ctx, staged: list[dict]) -> list[dict]:
    return [{"line_id": row["provider_line_id"],
             "date": row["line_date"].isoformat(),
             "amount": {"value": format(row["amount"], "f"), "currency": row["currency"]},
             "description": row["description"], "reference": None}
            for row in staged]


def _skip_matches(ctx: Ctx, staged: list[dict],
                  entries: list[SkipEntry]) -> set[str]:
    taken: set[str] = set()
    for pos, entry in enumerate(entries, 1):
        try:
            wanted = to_amount(entry.amount, ctx.currency, allow_negative=True)
        except MoneyError:
            raise Refusal(f"Skip entry {pos} amount '{entry.amount}' is not a plain "
                          f"amount in {ctx.currency}.", "bad_amount",
                          field="skip") from None
        hits = [r for r in staged
                if r["line_date"] == entry.date
                and r["amount"] == wanted
                and same_text(entry.description, r["description"])]
        if not hits:
            text = entry.description.strip()
            named = f"{entry.date.isoformat()} {format(wanted, 'f')}"
            if text:
                named += f" {text}"
            raise Refusal(f"No staged line is {named}.", "skip_unknown",
                          field="skip")
        taken.update(r["id"] for r in hits)
    return taken


def _plan(ctx: Ctx, inp: ImportFeedLines) -> ImportPlan:
    bank = _resolve_bank(ctx, inp.bank_account)
    maps = _bound_maps(ctx, bank["id"])
    staged = _staged(ctx, maps)
    if not staged:
        raise Refusal(f"No staged feed lines for {bank['number']} {bank['name']}.",
                      "nothing_to_import", field="bank_account")
    skipped = _skip_matches(ctx, staged, list(inp.skip or []))
    connection_id = maps[0]["connection_id"]
    connection = dict(ctx.conn.execute(select(t.connection).where(
        t.connection.c.company_id == ctx.company_id,
        t.connection.c.id == connection_id)).mappings().one())
    preview = call_service(ctx, CALLER, "bank.preview_fed_lines", {
        "account_id": bank["id"], "source": connection["label"],
        "card_key": "preview", "lines": _service_lines(ctx, staged)})
    flags = {}
    for row, line in zip(staged, preview["lines"]):
        flags[row["id"]] = {"repeat_of": line["repeat_of"], "skipped": bool(line["skipped"])}
    return ImportPlan(bank, connection, maps, staged, skipped, preview, flags)


def _label(row: dict) -> str:
    base = f"{row['line_date'].isoformat()} {format(row['amount'], 'f')}"
    text = (row["description"] or "").strip()
    return f"{base} {text}" if text else base


def _repeated(plan: ImportPlan, repeat: str) -> tuple[str, bool]:
    """The line a flagged line may repeat, in the card's words, and whether it is already stored.

    The bank names a stored line by its statement and line number, and an earlier line of
    the same call by its place in the call, which this card shows by its date, amount and text.
    """
    earlier = _EARLIER.fullmatch(repeat)
    if earlier is not None and 1 <= int(earlier.group(1)) <= len(plan.staged):
        return f"{_label(plan.staged[int(earlier.group(1)) - 1])}, another line of this import", False
    return repeat, True


def preview_import_feed_lines(ctx: Ctx, inp: ImportFeedLines) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    statement = plan.preview["statement"]
    sh.line("Statement", f"{statement} ({'new' if plan.preview['new_statement'] else 'open'})")
    if "Read_as" in plan.bank:
        sh.filled("bank_account", f"{plan.bank['number']} {plan.bank['name']}",
                  "read_as", plan.bank["Read_as"])
    to_import = [r for r in plan.staged if r["id"] not in plan.skipped]
    fresh = [r for r in to_import if not plan.flags[r["id"]]["skipped"]]
    for row in fresh[:LINE_CAP]:
        sh.line(_label(row), f"{sh.amount(row['amount'])} {ctx.currency}")
    if len(fresh) > LINE_CAP:
        sh.line("More", f"…and {len(fresh) - LINE_CAP} more")
    total = _plain_zero(sum((r["amount"] for r in fresh), Decimal(0)))
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    for row in plan.staged:
        repeat = plan.flags[row["id"]]["repeat_of"]
        if repeat is None:
            continue
        if row["id"] in plan.skipped:
            suffix = "skipped"
        elif plan.flags[row["id"]]["skipped"]:
            suffix = "already in the books"
        else:
            suffix = "it will be imported"
        sh.line("Possible repeat",
                f"{_label(row)} may repeat {_repeated(plan, repeat)[0]}: {suffix}. "
                f"{sh.amount(row['amount'])} {ctx.currency}")
    for row in plan.staged:
        if row["id"] in plan.skipped:
            sh.line("Skipped", f"{_label(row)} {sh.amount(row['amount'])} {ctx.currency}")
    for row in plan.staged:
        if plan.flags[row["id"]]["skipped"]:
            sh.line("Already in the books",
                    f"{_label(row)} is already in the books. "
                    f"{sh.amount(row['amount'])} {ctx.currency}")
    for row in fresh:
        repeat = plan.flags[row["id"]]["repeat_of"]
        if repeat is None:
            continue
        words, stored = _repeated(plan, repeat)
        if stored:
            sh.warning(f"{_label(row)} may repeat a booked line and will import ({words}).")
        else:
            sh.warning(f"{_label(row)} may repeat {words}, and will import.")
    sh.book("Nothing is posted; the lines go into the statement as draft lines.")
    sh.title("Import feed lines")
    skip_text = json.dumps([{"date": e.date.isoformat(), "amount": e.amount,
                             "description": e.description} for e in (inp.skip or [])],
                           sort_keys=True)
    return Preview(sh.card(), _token(
        plan.bank["id"], [(r["id"], str(r["state"])) for r in plan.staged],
        skip_text, statement, [(r["id"], plan.flags[r["id"]]["repeat_of"],
                                plan.flags[r["id"]]["skipped"]) for r in plan.staged],
        total))


def read_set_import_feed_lines(ctx: Ctx, inp: ImportFeedLines) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id),
                                   ("account", plan.bank["id"])]
    rows += [("feed_account_map", row["id"]) for row in plan.maps]
    rows += [("feed_staged_line", row["id"]) for row in plan.staged]
    for entry in plan.preview.get("read_set", []):
        if isinstance(entry, dict):
            rows.append((entry["table"], entry["key"]))
        else:
            rows.append((entry[0], entry[1]))
    return list(dict.fromkeys(rows))


def _set_line_state(ctx: Ctx, staged_id: str, state: str, statement: str | None) -> None:
    if t.set_staged_line_state(ctx.conn, ctx.company_id, staged_id, state, statement) != 1:
        raise Refusal("Those staged lines changed while the card was waiting; "
                      "nothing was saved.", "conflict")


def commit_import_feed_lines(ctx: Ctx, inp: ImportFeedLines, key: str) -> Result:
    plan = _plan(ctx, inp)
    to_import = [r for r in plan.staged if r["id"] not in plan.skipped]
    fresh = [r for r in to_import if not plan.flags[r["id"]]["skipped"]]
    stored = [r for r in to_import if plan.flags[r["id"]]["skipped"]]
    if fresh:
        lines = _service_lines(ctx, fresh)
        taken = call_service(ctx, CALLER, "bank.take_fed_lines", {
            "account_id": plan.bank["id"], "source": plan.connection["label"],
            "card_key": key, "lines": lines})
        if int(taken["skipped"]):
            # The preview left out every line already in the books, so a line
            # the bank skips now was stored after the card was made.
            raise Refusal("The bank account's statements changed while the card was "
                          "waiting; nothing was saved. Ask for a fresh card.", "stale")
        statement = taken["statement"]
        added = int(taken["added"])
        for row in fresh:
            _set_line_state(ctx, row["id"], "imported", statement)
    else:
        statement = plan.preview["statement"]
        added = 0
    for row in plan.staged:
        if row["id"] in plan.skipped:
            _set_line_state(ctx, row["id"], "skipped", None)
    for row in stored:
        if row["id"] not in plan.skipped:
            _set_line_state(ctx, row["id"], "skipped", None)
    skipped = len(plan.skipped)
    audit(ctx, NAME, None, None, detail={"statement": statement, "added": added,
                                         "skipped": skipped})
    return Result(f"Imported {added} lines into {statement}; skipped {skipped}.",
                  {"statement": statement, "added": added, "skipped": skipped})


def import_feed_lines_by_key(ctx: Ctx, key: str) -> Result | None:
    found = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if found is None:
        return None
    stored = json.loads(found["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


IMPORT_FEED_LINES_CONTRACT = WriteContract(
    NAME, CALLER, "write",
    "Import the staged feed lines of one bank account into a draft statement, "
    "leaving out the lines named by date, signed amount and text. "
    "Approval stores a draft statement; nothing posts.",
    ImportFeedLines, preview=preview_import_feed_lines, commit=commit_import_feed_lines,
    find_by_operation_key=import_feed_lines_by_key, read_set=read_set_import_feed_lines,
    moves_money=False,
    no_date_reason={"en": "Importing feed lines posts nothing."},
    amounts=())

CONTRACTS = [IMPORT_FEED_LINES_CONTRACT]
SERVICES = []

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="bank_feeds", place=30)},
    "uses": ["bank.preview_fed_lines", "bank.take_fed_lines"],
}
