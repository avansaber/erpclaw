"""The year-end close gates, shared by the checklist read and the close preview.

Each gate mirrors one check of the engine's `ledger.close_year`, plus the
stock gate (the stock accounts agree with the stock value, exact decimals, no tolerance).
The checklist shows every gate as a pass/fail line; the preview refuses on
the first failing gate. The gates never refuse, except `no_year` for a label
that is not in these books; they report, and the callers decide.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
# The engine's refusal sentences, from `ledger` where `close_year` raises them: the preview refuses with the
# same code and the same sentence the books would refuse with.
from erpclaw_core.ledger import (CHAIN_BROKEN, EARLIER_YEAR_OPEN, NO_NEXT_YEAR, NO_YEAR, RETAINED_EARNINGS_BAD,
                                 RETAINED_EARNINGS_NONE, TRIAL_BALANCE, periods_not_locked_words,
                                 year_closed_words)
from erpclaw_core.money import fmt, to_decimal
from erpclaw_core.periods import fiscal_year_bounds
from erpclaw_core.plugins import call_service


def _draft_invoices(ctx: Ctx, start: date, end: date) -> list[dict] | None:
    """The year's draft invoices through the sales plugin's read, each at its books total; None when sales is off."""
    try:
        out = call_service(ctx, "year_end", "sales.draft_invoices", {"start": start.isoformat(),
                                                                     "end": end.isoformat()})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None
    return [{"id": r["id"], "number": r["number"], "total": to_decimal(r["total"]),
             "posting_date": date.fromisoformat(r["posting_date"])} for r in out["rows"]]


def _stock_items(ctx: Ctx) -> list[str] | None:
    """The company's stock item ids through the stock plugin's read. None when stock is installed but off: its items
    cannot be read, so they cannot be valued. With no stock install row at all (no stock package in these books),
    there are no stock items."""
    try:
        return list(call_service(ctx, "year_end", "stock.stock_items", {})["items"])
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
    status = ctx.conn.execute(select(m.plugin_install.c.status).where(
        m.plugin_install.c.name == "stock")).scalar_one_or_none()
    return [] if status is None else None

# The stock gate's own refusal: the engine's close has no stock check.
STOCK_OFF = "Cannot check the stock value: the stock app is off; switch it on, then close."


def due_depreciation(ctx, cutoff):
    try:
        return call_service(ctx, "year_end", "fixed_assets.due_lines", {"date": cutoff.isoformat()})["lines"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return None


@dataclass
class Balance:
    """One non-zero income or expense balance to the year's end, in books
    money and the ledger's sign: debit minus credit (a credit balance is negative)."""
    account_id: str
    number: str
    name: str
    balance: Decimal
    frozen: bool


@dataclass
class State:
    """Everything the nine gates found for one fiscal year label."""
    label: int
    fy: dict
    periods: list
    locked: int
    first_unlocked: dict | None
    earlier_open: list
    next_label: int | None
    re_rows: list
    re_account: dict | None
    chain_bad_seq: int | None
    trial_diff: Decimal
    drafts: list
    drafts_total: Decimal  # in books money: each draft at its functional total
    stock_item_ids: list
    stock_off: bool
    stock_value: Decimal | None
    inventory_balance: Decimal | None
    inventory_accounts: list  # (number, name) of every stock-role leaf read, in number order, frozen included
    stock_read_set: list
    balances: list
    frozen_nonzero: list  # always empty: the close posts its own line on a frozen income or expense account
    net: Decimal  # books debit minus credit over the year's income and expense; negative is a profit
    sales_off: bool = False  # the drafts could not be read: the sales plugin is off

    depreciation: list | None = None


@dataclass(frozen=True)
class Item:
    """One checklist item: its machine name, whether it passed, its figure."""
    name: str
    passed: bool
    figure: str


def load_year(ctx: Ctx, label: int) -> dict:
    fy = ctx.conn.execute(select(m.fiscal_year).where(
        m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).mappings().first()
    if fy is None:
        raise Refusal(NO_YEAR, "no_year")
    return dict(fy)


def _stock_on_hand(ctx: Ctx, item_id: str) -> tuple[Decimal, list]:
    """One stock item's on-hand value over every warehouse, with the read set
    the service returns. `plugin_not_enabled` (stock off) is the caller's."""
    out = call_service(ctx, "year_end", "stock.stock_on_hand", {"item": item_id})
    total = sum((to_decimal(w["value"]) for w in out["warehouses"]), Decimal("0"))
    return total, [(t, k) for t, k in out["read_set"]]


def evaluate(ctx: Ctx, label: int) -> State:
    """Run every gate for the fiscal year `label`. Raises `no_year` only."""
    fy = load_year(ctx, label)
    fy_t, fp = m.fiscal_year, m.fiscal_period

    earlier_open = [r for r in ctx.conn.execute(select(fy_t.c.label).where(
        fy_t.c.company_id == ctx.company_id, fy_t.c.status != "closed",
        fy_t.c.start_date < fy["start_date"]).order_by(fy_t.c.start_date)).scalars().all()]

    periods = [dict(r) for r in ctx.conn.execute(select(fp).where(
        fp.c.fiscal_year_id == fy["id"]).order_by(fp.c.start_date)).mappings()]
    locked = sum(1 for p in periods if p["status"] == "locked")
    first_unlocked = next((p for p in periods if p["status"] != "locked"), None)

    next_label = ctx.conn.execute(select(fy_t.c.label).where(
        fy_t.c.company_id == ctx.company_id, fy_t.c.start_date > fy["end_date"]
    ).order_by(fy_t.c.start_date).limit(1)).scalar_one_or_none()

    re_rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.account_type == "retained_earnings")).mappings()]
    re_account = None
    if len(re_rows) == 1:
        only = re_rows[0]
        if only["root_type"] == "equity" and not only["is_group"] and not only["frozen"]:
            re_account = only

    chain_bad_seq = ledger.verify_chain(ctx.conn, ctx.company_id)
    trial_diff = ledger.trial_balance_difference(ctx)

    start_month = ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()
    start, end = fiscal_year_bounds(label, start_month)
    # A draft in another currency counts at its books amount, so the drafts figure is one currency: the books'.
    found = _draft_invoices(ctx, start, end)
    sales_off = found is None
    drafts = found or []
    drafts_total = sum((d["total"] for d in drafts), Decimal("0"))

    listed = _stock_items(ctx)
    stock_item_ids = listed or []
    stock_off, stock_value, inventory_balance, stock_read_set = listed is None, None, None, []
    inventory_accounts: list = []
    if stock_item_ids:
        try:
            total = Decimal("0")
            for item_id in stock_item_ids:
                value, read_set = _stock_on_hand(ctx, item_id)
                total += value
                stock_read_set += read_set
            stock_value = total
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            stock_off = True
        # Every stock-role leaf, frozen included: `account_by_type` refuses on
        # these very books and leaves frozen accounts out, so it is not used.
        stock_rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.account_type == "stock",
            m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings()]
        inventory_balance = sum((ledger.balance(ctx, r["id"], date.max) for r in stock_rows), Decimal("0"))
        inventory_accounts = [(r["number"], r["name"]) for r in stock_rows]

    # The books amounts (the functional columns), as `ledger.close_year` sums and posts them: the card the owner
    # approves shows the closing lines the books will get, a foreign line at its books amount.
    le, p, acc = m.ledger_entry, m.posting, m.account
    rows = ctx.conn.execute(select(acc.c.id, acc.c.number, acc.c.name, acc.c.frozen, le.c.functional_debit,
                                   le.c.functional_credit)
                            .join(le, le.c.account_id == acc.c.id).join(p, p.c.id == le.c.posting_id)
                            .where(acc.c.company_id == ctx.company_id, acc.c.root_type.in_(("income", "expense")),
                                   p.c.posting_date <= fy["end_date"])).all()
    sums: dict[str, Decimal] = {}
    names: dict[str, tuple] = {}
    for r in rows:
        sums[r.id] = sums.get(r.id, Decimal("0")) + r.functional_debit - r.functional_credit
        names[r.id] = (r.number, r.name, r.frozen)
    net = sum(sums.values(), Decimal("0"))
    balances = [Balance(aid, names[aid][0], names[aid][1], bal, names[aid][2])
                for aid, bal in sorted(sums.items(), key=lambda kv: names[kv[0]][0]) if bal != 0]

    return State(label, fy, periods, locked, first_unlocked, earlier_open, next_label, re_rows, re_account,
                 chain_bad_seq, trial_diff, drafts, drafts_total, stock_item_ids, stock_off, stock_value,
                 inventory_balance, inventory_accounts, stock_read_set, balances, [], net, sales_off)


def _retained_figure(state: State) -> str:
    if len(state.re_rows) != 1:
        return "none" if not state.re_rows else f"{len(state.re_rows)} accounts"
    only = state.re_rows[0]
    if only["root_type"] != "equity":
        return f"{only['number']} is not equity"
    if only["is_group"]:
        return f"{only['number']} is a group"
    if only["frozen"]:
        return f"{only['number']} is frozen"
    return only["number"]


def _drafts_figure(state: State, currency: str) -> str:
    if state.sales_off:
        return "cannot check: sales is off"
    if not state.drafts:
        return "none"
    numbers = ", ".join(d["number"] for d in state.drafts)
    word = "document" if len(state.drafts) == 1 else "documents"
    return (f"{len(state.drafts)} draft {word} dated in {state.label}: {numbers}, "
            f"{fmt(state.drafts_total, currency)}")


def _stock_figure(state: State, currency: str) -> str:
    if state.stock_off:
        return "cannot check: stock is off"
    if not state.stock_item_ids:
        return "no stock items"
    assert state.stock_value is not None and state.inventory_balance is not None
    left, right = fmt(state.stock_value, currency), fmt(state.inventory_balance, currency)
    return f"{left} = {right}" if state.stock_value == state.inventory_balance else f"{left} vs {right}"


def _net_figure(state: State, currency: str) -> str:
    target = state.re_rows[0]["number"] if len(state.re_rows) == 1 else None
    if state.net == 0:
        return "nil" if target is None else f"nil to {target}"
    side = "profit" if state.net < 0 else "loss"
    figure = f"{side} {fmt(abs(state.net), currency)}"
    return figure if target is None else f"{figure} to {target}"


def items(state: State, currency: str) -> list[Item]:
    """The nine checklist items in order, each with its figure."""
    found = [
        Item("earlier_years", not state.earlier_open,
             "all closed" if not state.earlier_open else f"{', '.join(map(str, state.earlier_open))} still open"),
        Item("periods", state.first_unlocked is None, f"{state.locked} of {len(state.periods)}"),
        Item("next_year", state.next_label is not None,
             str(state.next_label) if state.next_label is not None else f"no year after {state.label}"),
        Item("retained_earnings", state.re_account is not None, _retained_figure(state)),
        Item("chain", state.chain_bad_seq is None,
             "verified" if state.chain_bad_seq is None else f"broken at seq {state.chain_bad_seq}"),
        Item("trial_balance", state.trial_diff == 0, fmt(state.trial_diff, currency)),
        Item("drafts", not state.drafts, _drafts_figure(state, currency)),
        Item("stock", not state.stock_off and (
            not state.stock_item_ids or state.stock_value == state.inventory_balance),
            _stock_figure(state, currency)),
        # the close posts its own line on a frozen (archived or merged) income or expense account too
        Item("balances", True, _net_figure(state, currency)),
    ]
    if state.depreciation is not None:
        figure = (f"{len(state.depreciation)} lines up to {state.fy['end_date']} are not posted"
                  if state.depreciation else "nothing is due")
        found.append(Item("depreciation", not state.depreciation, figure))
    return found


def refusal_for(state: State, currency: str) -> Refusal | None:
    """The first preview refusal in close order (the engine's checks, then
    stock); None when the year would close. Drafts are not refused: they are
    an advisory checklist line, and the engine's close does not check them."""
    if state.fy["status"] != "open":
        return Refusal(year_closed_words(state.label), "year_closed")
    if state.earlier_open:
        return Refusal(EARLIER_YEAR_OPEN, "earlier_year_open")
    if state.first_unlocked is not None:
        r = state.first_unlocked
        return Refusal(periods_not_locked_words(r["start_date"], r["status"]), "periods_not_locked",
                       next_action="lock_periods",
                       next_fields={"through": state.fy["end_date"].isoformat()})
    if state.next_label is None:
        return Refusal(NO_NEXT_YEAR, "no_next_year", next_action="open_fiscal_year")
    if len(state.re_rows) != 1:
        return Refusal(RETAINED_EARNINGS_NONE, "retained_earnings")
    only = state.re_rows[0]
    if only["root_type"] != "equity" or only["is_group"] or only["frozen"]:
        return Refusal(RETAINED_EARNINGS_BAD, "retained_earnings")
    if state.chain_bad_seq is not None:
        return Refusal(CHAIN_BROKEN, "chain_broken")
    if state.trial_diff != 0:
        return Refusal(TRIAL_BALANCE, "trial_balance")
    if state.stock_off or (state.stock_item_ids and state.stock_value != state.inventory_balance):
        if state.stock_off:
            return Refusal(STOCK_OFF, "stock_mismatch")
        assert state.stock_value is not None and state.inventory_balance is not None
        worth = fmt(state.stock_value, currency)
        if not state.inventory_accounts:
            return Refusal(f"Stock on hand is worth {worth} but no account holds the inventory role; "
                           f"give your inventory account that role, then close.", "stock_mismatch")
        names = [f"{number} {name}" for number, name in state.inventory_accounts]
        if len(names) == 1:
            who, verb = names[0], "says"
        elif len(names) == 2:
            who, verb = f"the inventory accounts {names[0]} and {names[1]}", "say"
        else:
            who, verb = f"the inventory accounts {', '.join(names[:-1])} and {names[-1]}", "say"
        return Refusal(f"Stock on hand is worth {worth} but {who} {verb} "
                       f"{fmt(state.inventory_balance, currency)}; resolve the difference, then close.",
                       "stock_mismatch")
    return None
