"""Two reads over the stock on hand: the stock list, and stock value against the ledger.

`list_stock` shows one row for each item and warehouse that holds stock, with on hand, reserved, available and
value; with a lot filter it shows one row for each lot held instead, and when a single item is shown it ends with
a total. `stock_vs_books` sets each warehouse's stock value beside the balance of its inventory account.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from fractions import Fraction

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import accounts, ledger, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Amount, Contract, Input, Result, Shown
from erpclaw_core.dates import display_day
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import fmt, fmt_qty
from erpclaw_core.units import company_units, own_units_words

from . import serials, service as s
from .lots import find_lot, lots_on_hand, normalize
from .reservations import free_quantity, order_holds
from .service import money_text

PAGE_SIZE = 50
ZERO = Decimal(0)
QUANTITY = "quantity"


class ListStock(Input):
    item: str | None = Field(default=None, min_length=1, max_length=200,
                             description="Only items whose code or name matches this text.")
    warehouse: str | None = Field(default=None, max_length=140,
                                  description="Only this warehouse.")
    lot: str | None = Field(default=None, min_length=1, max_length=60,
                            description="Only this lot number.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number; the first page is 1.")


class StockVsBooks(Input):
    pass


def _items(ctx: Ctx) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()}


def _matching_items(items: dict[str, dict], text: str) -> set[str]:
    """The items whose code holds the text or whose name matches it, as the item list matches its query."""
    return {iid for iid, row in items.items()
            if masters.filter_matches(text, name=row["name"], code=row.get("code"))}


def _head_rows(ctx: Ctx, items: dict[str, dict], by_warehouse: dict[str, dict],
               wanted_items: set[str] | None, wanted_warehouse: str | None) -> list[dict]:
    rows = []
    for h in s.stock_heads(ctx):
        if h["qty"] <= 0 or h["warehouse_id"] not in by_warehouse or h["item_id"] not in items:
            continue
        if wanted_warehouse is not None and h["warehouse_id"] != wanted_warehouse:
            continue
        if wanted_items is not None and h["item_id"] not in wanted_items:
            continue
        item = items[h["item_id"]]
        rows.append({"item_id": h["item_id"], "item_name": item["name"], "unit": item["unit"],
                     "warehouse_id": h["warehouse_id"], "warehouse_name": by_warehouse[h["warehouse_id"]]["name"],
                     "lot": None, "on_hand": h["qty"], "value": h["value"]})
    return rows


def _lot_rows(ctx: Ctx, items: dict[str, dict], by_warehouse: dict[str, dict],
              wanted_items: set[str] | None, wanted_warehouse: str | None, lot_text: str) -> list[dict]:
    """One row for each item, warehouse and lot held under the named lot: quantities and values come from the
    lots on hand of each pair; only lots still held are shown."""
    want_items = [iid for iid in items if wanted_items is None or iid in wanted_items]
    want_warehouses = [wid for wid in by_warehouse if wanted_warehouse is None or wid == wanted_warehouse]
    rows = []
    for item_id in want_items:
        try:
            lot_row = find_lot(ctx, item_id, lot_text)
        except Refusal as exc:
            if exc.code == "lot_unknown":
                continue
            if exc.code != "lot_ambiguous":
                raise
            want = normalize(lot_text)
            for warehouse_id in want_warehouses:
                for hand in lots_on_hand(ctx, item_id, warehouse_id):
                    if normalize(hand.number) != want or hand.qty <= 0:
                        continue
                    item = items[item_id]
                    rows.append({"item_id": item_id, "item_name": item["name"], "unit": item["unit"],
                                 "warehouse_id": warehouse_id,
                                 "warehouse_name": by_warehouse[warehouse_id]["name"],
                                 "lot": hand.number, "on_hand": hand.qty, "value": hand.value})
            continue
        for warehouse_id in want_warehouses:
            for hand in lots_on_hand(ctx, item_id, warehouse_id):
                if hand.lot_id != lot_row["id"] or hand.qty <= 0:
                    continue
                item = items[item_id]
                rows.append({"item_id": item_id, "item_name": item["name"], "unit": item["unit"],
                             "warehouse_id": warehouse_id,
                             "warehouse_name": by_warehouse[warehouse_id]["name"],
                             "lot": hand.number, "on_hand": hand.qty, "value": hand.value})
    return rows


def _free_map(ctx: Ctx, item_ids: set[str]) -> dict[tuple[str, str], dict]:
    """The free-stock rows by item and warehouse, from the one free-stock figure."""
    out = {}
    for item_id in item_ids:
        for row in free_quantity(ctx, item_id)["warehouses"]:
            out[(item_id, row["warehouse_id"])] = row
    return out


def _row_text(row: dict, currency: str, reserved: Decimal, available: Decimal) -> tuple[str, str, str, str]:
    """A row's four shown figures: on hand, reserved and available as exact quantities, value at money scale."""
    return fmt_qty(row["on_hand"]), fmt_qty(reserved), fmt_qty(available), fmt(row["value"], currency)


SERIALS_SHOWN = 20


def _serial_words(ctx: Ctx, row: dict) -> str:
    """For an item with serial numbers, the numbers on hand in the row's warehouse: the first twenty, then the count."""
    if not serials.tracked(ctx, row["item_id"]):
        return ""
    held = sorted(v["number"] for v in serials.on_hand(ctx, row["item_id"], row["warehouse_id"]).values())
    if not held:
        return ""
    more = f" and {len(held) - SERIALS_SHOWN} more" if len(held) > SERIALS_SHOWN else ""
    return f"; serial numbers {', '.join(held[:SERIALS_SHOWN])}{more}"


LOTS_SHOWN = 20


def _lot_parts(ctx: Ctx, items: dict[str, dict], row: dict, several_items: bool) -> tuple[str, list[Amount]]:
    """For an item with lots, the lots its row's warehouse holds. One item in the answer: up to twenty lots in the
    order the lot service gives them, then the count of the others, then what is held with no lot. More than one
    item: the count of lots only. The quantities come back as amounts, in the order of the text."""
    if not items[row["item_id"]].get("lot_tracked"):
        return "", []
    hands = lots_on_hand(ctx, row["item_id"], row["warehouse_id"], valued=False)
    if not hands:
        return "", []
    if several_items:
        return f"; {len(hands)} lot{'' if len(hands) == 1 else 's'}", []
    where = f"{row['item_name']} @ {row['warehouse_name']}"
    words, amounts = [], []
    for hand in hands[:LOTS_SHOWN]:
        qty = fmt_qty(hand.qty)
        day = f" (expires {display_day(hand.expiry)})" if hand.expiry is not None else ""
        words.append(f"{hand.number} {qty}{day}")
        amounts.append(Amount("lot_on_hand", where, qty, ctx.currency, kind=QUANTITY))
    text = "; lots " + ", ".join(words)
    if len(hands) > LOTS_SHOWN:
        text += f", and {len(hands) - LOTS_SHOWN} more"
    rest = row["on_hand"] - sum((h.qty for h in hands), ZERO)
    if rest > 0:
        qty = fmt_qty(rest)
        text += f", and {qty} with no lot"
        amounts.append(Amount("no_lot_on_hand", where, qty, ctx.currency, kind=QUANTITY))
    return text, amounts


def _average_cost(ctx: Ctx, value: Decimal, qty: Decimal) -> tuple[str, Amount] | None:
    """The cost of one stock unit on average: the value over the quantity, at four places, half up. The words
    for the figure and the figure as an amount of the answer."""
    if qty <= 0:
        return None
    exact = abs(Fraction(value) / Fraction(qty)) * 10000
    whole, rest = divmod(exact.numerator, exact.denominator)
    if rest * 2 >= exact.denominator:
        whole += 1
    cost = Decimal(whole).scaleb(-4) * (-1 if value < 0 else 1)
    sh = Shown(ctx.currency)
    text = sh.unit_price(cost, "average_cost", "TOTAL")
    return text, sh.amounts[0]


def list_stock(ctx: Ctx, inp: ListStock) -> Result:
    warehouses = s.warehouses(ctx)
    by_warehouse = {w["id"]: w for w in warehouses}
    items = _items(ctx)
    wanted_warehouse = (masters.match(warehouses, inp.warehouse, "warehouse")["id"]
                        if inp.warehouse is not None else None)
    wanted_items = _matching_items(items, inp.item) if inp.item is not None else None
    if inp.lot is not None:
        rows = _lot_rows(ctx, items, by_warehouse, wanted_items, wanted_warehouse, inp.lot)
        held: dict[tuple[str, str], dict] = {}
        promised: dict[tuple[str, str], Decimal] = {}
    else:
        rows = _head_rows(ctx, items, by_warehouse, wanted_items, wanted_warehouse)
        held = _free_map(ctx, {r["item_id"] for r in rows})
        promised = order_holds(ctx)
    rows.sort(key=lambda r: (r["item_name"], by_warehouse[r["warehouse_id"]]["position"], r["lot"] or ""))
    count = len(rows)
    if count == 0:
        return Result("No stock on hand.", {"count": 0, "page": inp.page})
    currency = ctx.currency
    several_items = len({r["item_id"] for r in rows}) > 1
    other_units: dict[str, str] = {}
    all_units = company_units(ctx)
    lines, figures, amounts = [], [], []
    for row in rows[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]:
        # A reservation names an item and a warehouse, never a lot: a lot row keeps reserved zero with
        # its own on hand free, and the pair's own row carries the pair's figures.
        pair = held.get((row["item_id"], row["warehouse_id"]))
        kept, free = (pair["reserved"], pair["free"]) if pair is not None else (ZERO, row["on_hand"])
        on_hand, reserved, available, value = _row_text(row, currency, kept, free)
        where = f"{row['item_name']} @ {row['warehouse_name']}"
        if row["lot"] is not None:
            where += f" lot {row['lot']}"
        ordered = promised.get((row["item_id"], row["warehouse_id"]))
        orders_text = held_text = free_text = ""
        if ordered is not None:
            # Open customer orders hold stock that no reservation covers: say it, and what is free after them.
            held_text = fmt_qty(ordered)
            free_text = fmt_qty(max(ZERO, free - ordered))
            orders_text = f", {held_text} due on open orders, {free_text} free after them"
        lot_text, lot_amounts = _lot_parts(ctx, items, row, several_items) if inp.lot is None else ("", [])
        if row["item_id"] not in other_units:
            other_units[row["item_id"]] = own_units_words(ctx, items[row["item_id"]], all_units)
        shown_where = where.replace(row["item_name"], row["item_name"] + other_units[row["item_id"]], 1)
        lines.append(f"{shown_where}: {on_hand} {row['unit']} on hand, {reserved} reserved, "
                     f"{available} available{orders_text}, {value} {currency}"
                     f"{_serial_words(ctx, row) if inp.lot is None else ''}{lot_text}")
        # The figures stand in the order of the line's text: the order check reads them in that order.
        figures += [on_hand, reserved, available]
        amounts += [Amount("on_hand", where, on_hand, currency, kind=QUANTITY),
                    Amount("reserved", where, reserved, currency, kind=QUANTITY),
                    Amount("available", where, available, currency, kind=QUANTITY)]
        if ordered is not None:
            figures += [held_text, free_text]
            amounts += [Amount("on_orders", where, held_text, currency, kind=QUANTITY),
                        Amount("free_after_orders", where, free_text, currency, kind=QUANTITY)]
        figures.append(value)
        amounts.append(Amount("value", where, money_text(row["value"], currency), currency))
        amounts += lot_amounts
        figures += [a.value for a in lot_amounts]
    if inp.page * PAGE_SIZE < count:
        lines.append(f"Page {inp.page} of {(count + PAGE_SIZE - 1) // PAGE_SIZE}; ask for page {inp.page + 1} "
                     "to see more")
    elif not lines:
        lines.append(f"Page {inp.page} is past the last page")
    if inp.lot is None and len({r["item_id"] for r in rows}) == 1:
        total_qty = sum((r["on_hand"] for r in rows), ZERO)
        total_value = sum((r["value"] for r in rows), ZERO)
        shown_qty, shown_value = fmt_qty(total_qty), fmt(total_value, currency)
        total_line = f"TOTAL: {shown_qty} {rows[0]['unit']} on hand, {shown_value} {currency}"
        figures += [shown_qty, shown_value]
        amounts += [Amount("on_hand", "TOTAL", shown_qty, currency, kind=QUANTITY),
                    Amount("value", "TOTAL", money_text(total_value, currency), currency)]
        cost = _average_cost(ctx, total_value, total_qty)
        if cost is not None:
            total_line += f". Cost of one on average: {cost[0]}"
            figures.append(cost[0])
            amounts.append(cost[1])
        lines.append(total_line)
    return Result("\n".join(lines), {"count": count, "page": inp.page}, figures, amounts)


def _followed_balance(ctx: Ctx, account_id: str) -> Decimal:
    """The account's balance with every account merged into it."""
    return sum((ledger.balance(ctx, aid, date.max) for aid in accounts.merged_ids(ctx, account_id)), ZERO)


def stock_vs_books(ctx: Ctx, inp: StockVsBooks) -> Result:
    warehouses = s.warehouses(ctx)
    if not warehouses:
        return Result("No warehouses.", {"count": 0})
    currency = ctx.currency
    worth: dict[str, Decimal] = {}
    for h in s.stock_heads(ctx):
        worth[h["warehouse_id"]] = worth.get(h["warehouse_id"], ZERO) + h["value"]
    # One comparison for each account: its ledger balance against the stock value of all its places.
    by_account: dict[str, list[dict]] = {}
    for w in warehouses:
        by_account.setdefault(w["account_id"], []).append(w)
    lines, figures, amounts = [], [], []
    for account_id, group in by_account.items():
        balance = _followed_balance(ctx, account_id)
        stock_value = sum((worth.get(w["id"], ZERO) for w in group), ZERO)
        gap = balance - stock_value
        shown_ledger, shown_value, shown_gap = (fmt(balance, currency), fmt(stock_value, currency),
                                               fmt(gap, currency))
        if len(group) == 1:
            # A place that stands alone on its account keeps its line and its names.
            name = group[0]["name"]
            lines.append(f"{name}: ledger {shown_ledger} {currency}, stock value {shown_value} {currency}, "
                         f"gap {shown_gap} {currency}")
        else:
            account = dict(ctx.conn.execute(select(m.account).where(
                m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().one())
            name = f"{account['number']} {account['name']}"
            lines.append(f"{name}: ledger {shown_ledger}, stock value {shown_value}, gap {shown_gap}")
        figures += [shown_ledger, shown_value, shown_gap]
        amounts += [Amount("ledger", name, money_text(balance, currency), currency),
                    Amount("stock_value", name, money_text(stock_value, currency), currency),
                    Amount("gap", name, money_text(gap, currency), currency)]
        if len(group) == 1:
            continue
        for w in group:
            place_value = worth.get(w["id"], ZERO)
            shown_place = fmt(place_value, currency)
            lines.append(f"{w['name']} {shown_place}")
            figures.append(shown_place)
            amounts.append(Amount("stock_value", w["name"], money_text(place_value, currency), currency))
    return Result("\n".join(lines), {"count": len(warehouses)}, figures, amounts)


LIST_STOCK = Contract(
    "list_stock", "stock", "read",
    "Show stock on hand by item and warehouse, with reserved, available (the free quantity: on hand less "
    "what is reserved), what open customer orders still hold, and value. Check the free quantity here "
    "before you offer stock to a customer. The value and the cost of one hold the freight and other costs that "
    "were added to the goods. Filter by item text, warehouse or lot.",
    ListStock, run=list_stock,
    amounts=("on_hand", "reserved", "available", "on_orders", "free_after_orders", "value", "lot_on_hand",
             "no_lot_on_hand", "average_cost"))

STOCK_VS_BOOKS = Contract(
    "stock_vs_books", "stock", "read",
    "Set the stock value of each inventory account beside its balance. When more than one warehouse "
    "holds an account, the account has one line and each warehouse's stock value stands under it.",
    StockVsBooks, run=stock_vs_books, amounts=("ledger", "stock_value", "gap"))

CONTRACTS = [LIST_STOCK, STOCK_VS_BOOKS]

DECLARES = {"tool_areas": {"list_stock": ToolPlace(area="stock_setup", place=40),
                           "stock_vs_books": ToolPlace(area="stock_counts", place=40)}}
