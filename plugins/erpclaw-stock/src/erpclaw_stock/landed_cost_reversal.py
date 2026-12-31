"""Reverse a landed cost: its money goes back to the freight account from wherever it is now.

While its goods are still there (no issue drew on a place it valued after it: under moving average any issue of
the item in that warehouse; under FIFO a take from the cost group it valued; a document that was cancelled since
counts as nothing), the reversal is the exact mirror of its value entries and of its posting. Goods that left
before the landed cost never stand in the way: their share is in cost of goods, and the mirror takes it out there.

When goods left since, the stock entries are read again to follow the money (`replay.follow_money`): what is
still in a cost group or a place comes out there by a `cut` entry, against the entry that brought the goods
there; what left with an issue (a sale, a write-off, a return to the supplier) comes out of cost of goods, and
each such issue keeps what was taken back from it (`stock_landed_cost_undone`), so goods of it that come back
later come back without it. The posting is reversed exactly, and one more posting of its own type
(`stock_landed_cost_moved`, the same voucher id) moves the difference between the stock accounts and cost of
goods. Refused while money of the landed cost lies in a product that a build made with it: the text names the
build to take apart (a kit) or to cancel (a work order), or, when the product was sold, says that it stays.
The landed cost and its lines stay as they are; a reversal row marks it reversed. A reversed landed cost frees
its bill.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import integration, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt_qty
from erpclaw_core.outcomes import committed_result

from . import service as s
from . import tables as t
from .landed_cost import _sold_share_in_freight
from .replay import Money, Spot, follow_money, fraction_to_money, fraction_to_qty
from .traces import SALE_OUTS, document_numbers

NAME = "reverse_landed_cost"
VOUCHER = "stock_landed_cost"
REVERSAL = VOUCHER + ":reversal"
MOVED = "stock_landed_cost_moved"
KIT_BUILD = "mfg_kit_build"  # a kit build has no undo: it is taken apart
# The visits the card names one by one; the rest are counted, as a card has bounds and the visits grow with the books.
VISITS_NAMED = 5
VISIT = "maint_visit_issue"  # a visit has no way on once its freight was undone, so the card warns
NOTHING_POSTS = "Nothing posts: the landed cost put nothing into stock."
ZERO = Decimal(0)


class ReverseLandedCost(Input):
    landed_cost: str = Field(min_length=1, max_length=30, description=(
        "The landed cost's number, e.g. LC-2026-00001."))
    date: dt.date | None = Field(default=None, description=(
        "The reversal date; left out, today, or the landed cost's own day when that is after today."))


@dataclass
class LineBack:
    """One line of the landed cost: its receipt entry, what it stored, and what is on hand now."""

    receipt: str
    ordinal: int
    item: dict
    warehouse: dict
    entry: dict
    stored_qty: Decimal
    on_hand_share: Decimal
    sold_share: Decimal = ZERO


@dataclass
class Cut:
    """Money that comes out of one place: the entry it goes against, the place's names and stock account, the amount."""

    against: str
    item: dict
    warehouse: dict
    account: str
    value: Decimal


@dataclass
class TakenBack:
    """Money that comes out of cost of goods for one issue that took goods with it."""

    issue: dict
    rest: Decimal
    value: Decimal


@dataclass
class ReversalPlan:
    landed: dict
    when: dt.date
    lines: list[LineBack]
    total: Decimal
    posting_id: str | None
    mirror: list
    accounts: dict[str, dict]
    read_set: list[tuple[str, str]]
    mode: str
    external: str | None
    codes: dict[str, str] = field(default_factory=dict)
    full: bool = False  # goods left since: the money is taken from where it is now
    cuts: list[Cut] = field(default_factory=list)
    taken_back: list[TakenBack] = field(default_factory=list)
    from_cost: Decimal = ZERO  # what comes out of cost of goods
    moved: list = field(default_factory=list)  # the posting beside the reversal: stock accounts against cost of goods
    visits: list[str] = field(default_factory=list)  # visits that can no longer be cancelled after this


def _live_choices(ctx: Ctx) -> list[str]:
    """The newest landed-cost numbers not reversed, for the question when a number fits nothing."""
    lc, rev = t.landed_cost, t.landed_cost_reversal
    reversed_ = select(rev.c.id).where(rev.c.landed_cost_id == lc.c.id).exists()
    return list(ctx.conn.execute(select(lc.c.number).where(lc.c.company_id == ctx.company_id, ~reversed_).order_by(
        lc.c.created_at.desc(), lc.c.number.desc()).limit(10)).scalars())


def _find(ctx: Ctx, said: str) -> dict:
    """The landed cost the number names, in its issued form, by plain equality."""
    number = said.strip().upper()
    row = ctx.conn.execute(select(t.landed_cost).where(
        t.landed_cost.c.company_id == ctx.company_id, t.landed_cost.c.number == number)).mappings().first()
    if row is not None:
        return dict(row)
    labels = _live_choices(ctx)
    if not labels:
        raise Refusal(f"I can't find landed cost '{said.strip()}': the books hold no landed cost to reverse.",
                      "landed_cost_unknown", landed_cost=said.strip())
    raise Refusal(f"I can't find landed cost '{said.strip()}'. The newest landed costs are: {'; '.join(labels)}. "
                  "Which one?", "landed_cost_unknown", options=labels, field="landed_cost",
                  choices=[{"label": name, "ref": name} for name in labels])


def _value_entries(ctx: Ctx, landed_id: str) -> list[dict]:
    """The landed cost's value entries, in line order."""
    e = t.entry
    return [dict(r) for r in ctx.conn.execute(select(e).where(
        e.c.company_id == ctx.company_id, e.c.voucher_type == VOUCHER, e.c.voucher_id == landed_id,
        e.c.direction == "adj", e.c.reverses_entry_id.is_(None)).order_by(e.c.line_no)).mappings()]


def _standing(ctx: Ctx, rows: list[dict]) -> list[dict]:
    """The rows that still stand: neither a mirror nor mirrored by one."""
    e = t.entry
    ids = [r["id"] for r in rows]
    mirrored = set(ctx.conn.execute(select(e.c.reverses_entry_id).where(
        e.c.reverses_entry_id.in_(ids))).scalars()) if ids else set()
    return [r for r in rows if r["reverses_entry_id"] is None and r["id"] not in mirrored]


def _taken_after(ctx: Ctx, value: dict, method: str) -> list[tuple[dict, Decimal]]:
    """The standing outgoing entries after the value entry that drew on the stock it valued, oldest first, with
    the quantity each took from it: under moving average any issue of the pair, under FIFO a take from the cost
    group of the entry it valued."""
    e = t.entry
    if method == "fifo":
        group = ctx.conn.execute(select(t.layer.c.group_id).where(
            t.layer.c.entry_id == value["against_entry_id"])).scalar_one()
        rows = [dict(r) for r in ctx.conn.execute(select(e, t.take.c.qty.label("taken")).join(
            t.take, t.take.c.entry_id == e.c.id).where(
            t.take.c.company_id == ctx.company_id, t.take.c.group_id == group, t.take.c.kind == "take",
            e.c.seq > value["seq"]).order_by(e.c.seq)).mappings()]
    else:
        rows = [dict(r) for r in ctx.conn.execute(select(e, e.c.qty.label("taken")).where(
            e.c.company_id == ctx.company_id, e.c.item_id == value["item_id"],
            e.c.warehouse_id == value["warehouse_id"], e.c.direction == "out",
            e.c.seq > value["seq"]).order_by(e.c.seq)).mappings()]
    return [(r, r["taken"]) for r in _standing(ctx, rows)]


def _moved_since(ctx: Ctx, values: list[dict]) -> bool:
    """Whether goods left a place that a value entry raised, after it: then the exact mirror would take the money
    out of the wrong place."""
    for value in values:
        method = s.stock_item(ctx, value["item_id"])["method"]
        if _taken_after(ctx, value, method):
            return True
    return False


def _place_name(ctx: Ctx, item: dict, warehouse: dict, items: set[str]) -> str:
    """A place by its warehouse, and by its item when the goods are now in a product."""
    if item["id"] in items:
        return warehouse["name"]
    return f"{item['name']} in {warehouse['name']}"


def _refuse_in_product(ctx: Ctx, landed: dict, money: Money) -> None:
    """Refuse while money of the freight lies in a product that a build made with it, or left with such a product.
    The text names the build that must be taken apart (a kit) or cancelled (a work order) first; when the product
    was sold (or left another way: a write-off, a return to the supplier), the freight stays."""
    number = landed["number"]
    sold = [(key, pot) for key, pot in money.gone.items() if pot.built > 0]
    held = [spot for spot in money.held if spot.pot.built > 0]
    if not sold and not held:
        return
    if sold:
        issue = money.entries[sold[0][0]]
        pair = (issue["voucher_type"], issue["voucher_id"])
        document = document_numbers(ctx, [pair])[pair]
        item = s.company_item(ctx, issue["item_id"])
        went = "were sold on" if issue["voucher_type"] in SALE_OUTS else "left on"
        raise Refusal(f"{fmt_qty(issue['qty'])} {item['name']} with this freight {went} {document}, so "
                      f"{number} stays.", "landed_cost_in_product", landed_cost=number, document=document)
    builds = []
    for voucher, made in money.builds.items():
        left = ZERO
        for entry_id in made:
            entry = money.entries[entry_id]
            left += entry["qty"] - s.returned_against(ctx, entry_id)[0]
        if left > 0:
            builds.append((max(money.entries[key]["seq"] for key in made), voucher, made, left))
    if not builds:
        raise Refusal(f"{number} is in the cost of goods that a build made with it, so it cannot be undone.",
                      "landed_cost_in_product", landed_cost=number)
    _, voucher, made, left = sorted(builds, key=lambda b: (b[0], b[1]))[-1]
    entry = money.entries[made[0]]
    pair = (entry["voucher_type"], voucher)
    document = document_numbers(ctx, [pair])[pair]
    item = s.company_item(ctx, entry["item_id"])
    if entry["voucher_type"] == KIT_BUILD:
        way, points = f"Take {document} apart first.", f"take {document} apart"
    else:
        way, points = f"Cancel the completion of {document} first.", f"cancel {document}"
    raise Refusal(f"{number} is in the cost of {fmt_qty(left)} {item['name']} from {document}. {way}",
                  "landed_cost_in_product", landed_cost=number, document=document, points_to=points)


def _place_value(ctx: Ctx, spot: Spot) -> Decimal:
    """What the place holds now: its cost group's value under FIFO, its head's value under moving average."""
    if spot.group is not None:
        return next((g.value for g in s.fifo_groups(ctx, spot.item_id, spot.warehouse_id) if g.id == spot.group),
                    ZERO)
    return s.on_hand(ctx, spot.item_id, spot.warehouse_id)[1]


def _plan_full(ctx: Ctx, landed: dict, values: list[dict]) -> tuple[list[Cut], list[TakenBack], Money]:
    """Where the money of the freight is now, in cents: each place by running totals first, then each issue, so
    no cent is lost; a place gives at most what it holds, and the rest comes out of cost of goods."""
    money = follow_money(ctx, landed["id"], {value["item_id"] for value in values})
    _refuse_in_product(ctx, landed, money)
    spots: list[tuple[str, object, Fraction]] = [("place", spot, spot.pot.whole) for spot in money.held]
    for key in sorted(money.gone, key=lambda k: (money.entries[k]["item_id"], money.entries[k]["seq"], k)):
        spots.append(("issue", key, money.gone[key].whole))
    run, given = Fraction(0), ZERO
    cuts: list[Cut] = []
    taken: list[TakenBack] = []
    for kind, where, exact in spots:
        run += exact
        amount = fraction_to_money(run, ctx.currency) - given
        if amount <= 0:
            continue
        if kind == "place":
            amount = min(amount, _place_value(ctx, where))
            if amount <= 0:
                continue
            wh = s.warehouse(ctx, where.warehouse_id)
            cuts.append(Cut(where.against, s.company_item(ctx, where.item_id), wh, s.inventory_account(ctx, wh),
                            amount))
        else:
            rest = fraction_to_qty(money.rest.get(where, Fraction(0)))
            if rest > 0:
                taken.append(TakenBack(money.entries[where], rest, amount))
        given += amount
    return cuts, taken, money


def plan_reversal(ctx: Ctx, inp: ReverseLandedCost) -> ReversalPlan:
    """Check the whole reversal without writing."""
    landed = _find(ctx, inp.landed_cost)
    number = landed["number"]
    if ctx.conn.execute(select(t.landed_cost_reversal.c.id).where(
            t.landed_cost_reversal.c.landed_cost_id == landed["id"])).first() is not None:
        raise Refusal(f"{number} has already been reversed.", "already_reversed", landed_cost=number)
    when = s.undo_day(ctx, inp.date, landed["posting_date"])
    posting = ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == VOUCHER,
        m.posting.c.voucher_id == landed["id"], m.posting.c.reverses_posting_id.is_(None))).scalar()
    mirror: list = []
    if posting is not None:
        mirror = ledger.check_reverse(ctx, posting, when)
    else:
        if when < landed["posting_date"]:
            raise Refusal("A reversal cannot be dated before the entry it reverses.", "reversal_before_original")
        ledger.open_period(ctx, when)
    period = dict(ledger.open_period(ctx, when))
    rows = [dict(r) for r in ctx.conn.execute(select(t.landed_cost_line).where(
        t.landed_cost_line.c.company_id == ctx.company_id,
        t.landed_cost_line.c.landed_cost_id == landed["id"]).order_by(t.landed_cost_line.c.line_no)).mappings()]
    entries = {r["id"]: dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id,
        t.entry.c.id.in_([r["receipt_entry_id"] for r in rows]))).mappings()}
    numbers = document_numbers(ctx, [(x["voucher_type"], x["voucher_id"]) for x in entries.values()])
    sold_back = number not in _sold_share_in_freight(ctx)
    lines = []
    for row in rows:
        entry = entries[row["receipt_entry_id"]]
        lines.append(LineBack(numbers[(entry["voucher_type"], entry["voucher_id"])], entry["line_no"],
                              s.company_item(ctx, entry["item_id"]), s.warehouse(ctx, entry["warehouse_id"]),
                              entry, row["on_hand_qty"], row["on_hand_share"],
                              row["sold_share"] if sold_back else ZERO))
    values = _value_entries(ctx, landed["id"])
    full = _moved_since(ctx, values)
    methods = {}
    read: set[tuple[str, str]] = {("company", ctx.company_id), ("fiscal_year", period["fiscal_year_id"]),
                                  ("fiscal_period", period["id"]), ("stock_landed_cost", landed["id"])}
    read |= {("stock_landed_cost_line", r["id"]) for r in rows}
    read |= {("stock_ledger_entry", key) for key in entries}
    for value in values:
        item, wh = s.company_item(ctx, value["item_id"]), s.warehouse(ctx, value["warehouse_id"])
        stock_row = s.stock_item(ctx, value["item_id"])
        methods[value["item_id"]] = stock_row["method"]
        heads = s.stock_heads(ctx, value["item_id"], value["warehouse_id"])
        s.check_date(ctx, when, heads[0] if heads else None, undoes=value["posting_date"])
        if heads:
            read.add(("stock_head", heads[0]["id"]))
        read.add(("stock_ledger_entry", value["id"]))
        if stock_row["method"] == "fifo":
            group = ctx.conn.execute(select(t.layer.c.group_id).where(
                t.layer.c.entry_id == value["against_entry_id"])).scalar_one()
            read |= {("stock_layer_take", key) for key in ctx.conn.execute(select(t.take.c.id).where(
                t.take.c.company_id == ctx.company_id, t.take.c.group_id == group)).scalars()}
    total = sum((line.on_hand_share + line.sold_share for line in lines), ZERO)
    cuts: list[Cut] = []
    taken: list[TakenBack] = []
    moved: list[ledger.Line] = []
    visits: list[str] = []
    if full:
        cuts, taken, money = _plan_full(ctx, landed, values)
        for cut in cuts:
            heads = s.stock_heads(ctx, cut.item["id"], cut.warehouse["id"])
            s.check_date(ctx, when, heads[0] if heads else None)
        for item_id, warehouse_id in {(r["item_id"], r["warehouse_id"]) for r in money.entries.values()}:
            heads = s.stock_heads(ctx, item_id, warehouse_id)
            if heads:
                read.add(("stock_head", heads[0]["id"]))
        read |= {("stock_ledger_entry", cut.against) for cut in cuts}
        read |= {("stock_ledger_entry", back.issue["id"]) for back in taken}
        net: dict[str, Decimal] = {}
        for value in values:
            account = s.inventory_account(ctx, s.warehouse(ctx, value["warehouse_id"]))
            net[account] = net.get(account, ZERO) + value["value"]
        for cut in cuts:
            net[cut.account] = net.get(cut.account, ZERO) - cut.value
        cost = s.role_account(ctx, "cost_of_goods_sold")
        net[cost] = net.get(cost, ZERO) - sum(net.values(), ZERO)
        moved = [ledger.Line(account, debit=value) if value > 0 else ledger.Line(account, credit=-value)
                 for account, value in net.items() if value != 0]
        if moved:
            ledger.check_post(ctx, when, MOVED, None, moved)
        pairs = [(back.issue["voucher_type"], back.issue["voucher_id"]) for back in taken
                 if back.issue["voucher_type"] == VISIT]
        names = document_numbers(ctx, pairs) if pairs else {}
        visits = list(dict.fromkeys(names[pair] for pair in pairs))
    accounts: dict[str, dict] = {}
    if posting is not None:
        read.add(("posting", posting))
        read |= {("ledger_entry", key) for key in ctx.conn.execute(select(m.ledger_entry.c.id).where(
            m.ledger_entry.c.posting_id == posting)).scalars()}
        for line in mirror:
            accounts[line.account_id] = dict(ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.id == line.account_id)).mappings().one())
    for line in moved:
        if line.account_id not in accounts:
            accounts[line.account_id] = dict(ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.id == line.account_id)).mappings().one())
    read |= {("account", key) for key in accounts}
    mode, external = integration.system_of_record(ctx, "accounting")
    codes: dict[str, str] = {}
    if mode == "external" and mirror:
        ids = list(accounts)
        codes = integration.account_codes(ctx, external, ids)
        read.update(("account_map", key) for key in ctx.conn.execute(select(m.account_map.c.id).where(
            m.account_map.c.company_id == ctx.company_id, m.account_map.c.external_system == external,
            m.account_map.c.account_id.in_(ids))).scalars())
    from_cost = total - sum((cut.value for cut in cuts), ZERO)
    return ReversalPlan(landed, when, lines, total, posting, mirror, accounts, sorted(read), mode, external, codes,
                        full, cuts, taken, from_cost, moved, visits)


def _cut_places(ctx: Ctx, plan: ReversalPlan) -> list[tuple[str, Decimal]]:
    """What comes out of each place, by its name, in the order of the cuts."""
    items = {line.item["id"] for line in plan.lines}
    out: dict[str, Decimal] = {}
    for cut in plan.cuts:
        name = _place_name(ctx, cut.item, cut.warehouse, items)
        out[name] = out.get(name, ZERO) + cut.value
    return list(out.items())


def _parts_said(ctx: Ctx, sh: Shown, plan: ReversalPlan, named: bool = False) -> tuple[str, list[str]]:
    """'10.00 USD: 6.00 from Main, 1.00 from Second, 3.00 from cost of goods', each figure in the list of amounts
    (named for a result), and the figures in order."""
    number = plan.landed["number"]
    figures = [sh.amount(plan.total, "back_to_freight", number) if named else sh.amount(plan.total)]
    parts = []
    for place, value in _cut_places(ctx, plan):
        figures.append(sh.amount(value, "from_stock", place) if named else sh.amount(value))
        parts.append(f"{figures[-1]} from {place}")
    if plan.from_cost:
        figures.append(sh.amount(plan.from_cost, "from_cost_of_goods", number) if named
                       else sh.amount(plan.from_cost))
        parts.append(f"{figures[-1]} from cost of goods")
    said = f"{figures[0]} {ctx.currency}" + (": " + ", ".join(parts) if parts else "")
    return said, figures


def _joined(lines: list) -> list:
    """The reversal and the posting beside it as the books end up: one line for each account, debit or credit."""
    net: dict[str, Decimal] = {}
    for line in lines:
        net[line.account_id] = net.get(line.account_id, ZERO) + line.debit - line.credit
    return [ledger.Line(account, debit=value) if value > 0 else ledger.Line(account, credit=-value)
            for account, value in net.items() if value != 0]


def preview_reversal(ctx: Ctx, inp: ReverseLandedCost) -> Preview:
    plan = plan_reversal(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title(f"Reverse landed cost {plan.landed['number']}")
    original = plan.landed["posting_date"]
    sh.line("Original date", f"{original.day} {original:%b %Y}")
    sh.line("Reversal date", f"{plan.when.day} {plan.when:%b %Y}")
    sh.line("Bill", plan.landed["bill_number"])
    if plan.full:
        sh.line("Back to freight", _parts_said(ctx, sh, plan)[0])
        for visit in plan.visits[:VISITS_NAMED]:
            sh.warning(f"After this, {visit} can no longer be cancelled: it used parts with this freight.")
        if len(plan.visits) > VISITS_NAMED:
            sh.warning(f"After this, {len(plan.visits) - VISITS_NAMED} more visits can no longer be cancelled: "
                       "they used parts with this freight.")
    else:
        for line in plan.lines:
            stored, from_stock = sh.quantity(fmt_qty(line.stored_qty)), sh.amount(line.on_hand_share)
            said = f"{stored} on hand when added; {from_stock} back from stock"
            if line.sold_share:
                said += f", {sh.amount(line.sold_share)} back from cost of goods"
            sh.line(f"{line.item['name']} ({line.receipt} line {line.ordinal})", said)
        sh.line("Back to freight", f"{sh.amount(plan.total)} {ctx.currency}")
    if not plan.mirror:
        sh.book(NOTHING_POSTS)
    else:
        sh.line("Accounting destination", "ERPClaw general ledger" if plan.mode == "native" else
                f"{plan.external}: ERPClaw sub-ledger, with the journal staged for this system")
        for posting_line in _joined(plan.mirror + plan.moved):
            account = plan.accounts[posting_line.account_id]
            side, value = (("debit", posting_line.debit) if posting_line.debit
                           else ("credit", posting_line.credit))
            mapped = f" (external account {plan.codes[posting_line.account_id]})" \
                if plan.mode == "external" else ""
            sh.book(f"{account['number']} {account['name']}{mapped}: {side} {sh.amount(value)} {ctx.currency}")
    if inp.date is None:
        iso = plan.when.isoformat()
        if plan.when > ctx.today:
            sh.filled("date", iso, "original_day", s.undo_day_words(iso, plan.landed["number"]))
        else:
            sh.filled("date", iso, "today", f"{iso}: you did not send date, so today is used.")
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=ApprovalNeeds(amount=plan.total))


def reversal_read_set(ctx: Ctx, inp: ReverseLandedCost) -> list[tuple[str, str]]:
    return plan_reversal(ctx, inp).read_set


def _other_net(ctx: Ctx, plan: ReversalPlan) -> dict[str, Decimal]:
    """The mirror's net on the accounts that are not the stock lines of the value entries: the cost of goods part
    and the freight account, so the reversal's posting must carry exactly those too."""
    if plan.posting_id is None:
        return {}
    stock = {s.warehouse(ctx, value["warehouse_id"])["account_id"] for value in _value_entries(ctx, plan.landed["id"])}
    return {account: -value for account, value in s._posting_net(ctx, plan.posting_id).items()
            if account not in stock and value != 0}


def commit_reversal(ctx: Ctx, inp: ReverseLandedCost, key: str) -> Result:
    s.authorize(ctx, None, NAME)
    plan = plan_reversal(ctx, inp)
    landed = plan.landed
    ctx.conn.execute(t.landed_cost_reversal.insert().values(
        id=new_id(), company_id=ctx.company_id, landed_cost_id=landed["id"], posting_date=plan.when,
        operation_key=key, created_by=ctx.actor, created_at=now()))
    sh = Shown(ctx.currency)
    number = landed["number"]
    if plan.full:
        stock = {cut.account for cut in plan.cuts}
        other: dict[str, Decimal] = {}
        for line in _joined(plan.mirror + plan.moved):
            if line.account_id not in stock:
                other[line.account_id] = other.get(line.account_id, ZERO) + line.debit - line.credit
        s.take_back_value(ctx, VOUCHER, landed["id"], plan.when, other_net=other,
                          cuts=[(cut.against, cut.value) for cut in plan.cuts], beside=MOVED)
        for back in plan.taken_back:
            ctx.conn.execute(t.landed_cost_undone.insert().values(
                id=new_id(), company_id=ctx.company_id, landed_cost_id=landed["id"],
                issue_entry_id=back.issue["id"], currency=ctx.currency, qty=s.qty_text(back.rest),
                value=back.value))
        if plan.posting_id is not None:
            ledger.reverse(ctx, plan.posting_id, plan.when)
        if plan.moved:
            ledger.post(ctx, plan.when, MOVED, landed["id"], plan.moved)
        said, figures = _parts_said(ctx, sh, plan, named=True)
        return Result(f"Reversed {number}: back to freight {said}.",
                      {"voucher_type": REVERSAL, "voucher_id": landed["id"], "number": number,
                       "posting_date": plan.when.isoformat()}, figures, sh.amounts)
    other = _other_net(ctx, plan)
    if _value_entries(ctx, landed["id"]):
        s.take_back_value(ctx, VOUCHER, landed["id"], plan.when, other_net=other)
    elif plan.posting_id is not None:
        s.contribute(ctx, ("reversal", VOUCHER, landed["id"], REVERSAL, landed["id"]), other)
    if plan.posting_id is not None:
        ledger.reverse(ctx, plan.posting_id, plan.when)
    back = sh.amount(plan.total, "back_to_freight", number)
    if plan.mirror:
        text = f"Reversed {number}: {back} {ctx.currency} goes back to freight."
    else:
        text = f"Reversed {number}. {NOTHING_POSTS}"
    return Result(text, {"voucher_type": REVERSAL, "voucher_id": landed["id"], "number": number,
                         "posting_date": plan.when.isoformat()}, [back], sh.amounts)


REVERSE_LANDED_COST = WriteContract(
    NAME, "stock", "write",
    "Reverse a landed cost: its money goes back to the freight expense account from where it is now, the stock "
    "places that hold its goods and cost of goods. Refused while it is in the cost of a product that a build made "
    "with it. Its bill is then free again.",
    ReverseLandedCost, preview=preview_reversal, commit=commit_reversal,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=NAME),
    read_set=reversal_read_set, planned=None, amounts=("back_to_freight", "from_stock", "from_cost_of_goods"),
    moves_money=True, policy_class="ask")

CONTRACTS = [REVERSE_LANDED_COST]

DECLARES = {
    "tool_areas": {NAME: ToolPlace(area="stock", place=1220)},
    "rights": {NAME: "reverse"},
    "approval_amounts": [NAME],
    # the numbers of the builds and the visits that the undo names (a build that holds the freight, a visit that
    # can no longer be cancelled after it)
    "uses": ["manufacturing.voucher_numbers?", "maintenance.voucher_numbers?"],
}
