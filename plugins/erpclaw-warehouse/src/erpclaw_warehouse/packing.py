"""Packing a picked list by chat, and reading its packing slip.

`pack_pick` puts picked goods into one new package of the pick list: a box, a pallet or an envelope, with the
package's own barcode when the owner gives one, closed when the packer says the goods are in. A package holds items
only, one level deep. It takes the picked quantities of the list only, never more than what is picked and not yet
packed. Packing moves no stock and posts nothing; it is no gate either: the delivery that carries the pick goes out
packed or not, and the delivered delivery with its packages is the dispatch record. A package's barcode is unique in
the books: no other package holds it, and stock's lookup knows it for no item or bin. Scans are checked as at confirm.

`get_packing_slip` reads a pick list's packages with what each holds. It is the dispatch check: the dispatcher scans
each package's barcode against it before the goods leave.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.outcomes import committed_result
from erpclaw_core.text import same_text

from . import tables as t
from .bins import CALLER, Quantity, _stock
from .confirm import Scan, _pick_lines, _refuse_closed, _resolved, _scan_field, check_scans
from .picks import ZERO, _find_pick, _items, _warehouse_name

NOTHING_POSTS = "Nothing posts to the books: packing moves no stock."
KIND = "box"  # the package a pack fills when the owner names no kind


def _lot_numbers(ctx: Ctx, pick: dict, items: dict[str, dict]) -> dict[str, str]:
    """The lot numbers of the pick's lot-tracked items in its warehouse, by lot id, through stock's service."""
    out: dict[str, str] = {}
    for iid, item in items.items():
        if item["lot_tracked"]:
            rows = _stock(ctx, "lots_on_hand", item=iid, warehouse=pick["warehouse_id"])["lots"]
            out.update({r["lot"]: r["number"] for r in rows})
    return out


def _packed(ctx: Ctx, pick: dict) -> list[dict]:
    """Every packed line of the pick's packages, with its package: in package number order, then pick line order."""
    pkg, ln, pl = t.package, t.package_line, t.pick_line
    rows = ctx.conn.execute(select(
        pkg.c.id.label("package_id"), pkg.c.number, pkg.c.kind, pkg.c.barcode, pkg.c.status, ln.c.id,
        ln.c.pick_line_id, ln.c.item_id, ln.c.lot_id, ln.c.qty).join(
        ln, (ln.c.company_id == pkg.c.company_id) & (ln.c.package_id == pkg.c.id)).join(
        pl, (pl.c.company_id == ln.c.company_id) & (pl.c.id == ln.c.pick_line_id)).where(
        pkg.c.company_id == ctx.company_id, pkg.c.pick_id == pick["id"]).order_by(
        pkg.c.number, pl.c.line_no, ln.c.id)).mappings()
    return [{**r, "qty": to_decimal(r["qty"])} for r in rows]


def _packages(ctx: Ctx, pick: dict) -> list[dict]:
    """The pick's packages in number order, those with no line yet too."""
    rows = ctx.conn.execute(select(t.package).where(
        t.package.c.company_id == ctx.company_id, t.package.c.pick_id == pick["id"]).order_by(
        t.package.c.number)).mappings()
    return [dict(r) for r in rows]


class PackLine(Input):
    item: str = Field(min_length=1, max_length=200, description="The item name exactly as said.")
    quantity: Quantity = Field(description="How many of it go into the package, in the item's stock unit.")
    lot: str | None = Field(default=None, max_length=60,
                            description="The lot number, only if the owner named one; left out, code takes the "
                                        "item's picked lines in pick order.")


class PackPick(Input):
    pick: str = Field(min_length=1, max_length=40, description="The pick list number as the owner said it.")
    lines: list[PackLine] = Field(min_length=1, max_length=50,
                                  description="What goes into the package: each item and how many of it, from "
                                              "what was picked.")
    kind: Literal["box", "pallet", "envelope"] | None = Field(
        default=None, description="The package, only if the owner said: box, pallet or envelope; otherwise a box.")
    barcode: str | None = Field(default=None, min_length=1, max_length=64,
                                description="The package's own barcode exactly as printed, only if the owner gave "
                                            "one.")
    close: bool | None = Field(default=None,
                               description="True only if the owner said the package is closed: the goods are in "
                                           "it.")
    scans: list[Scan] | None = _scan_field()

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


@dataclass
class PackPlan:
    pick: dict
    warehouse: str
    kind: str
    barcode: str | None
    closed: bool
    lines: list[dict]  # pick line id, item, lot id and number, the quantity packed now
    shown: list[dict]  # each item and lot packed now, in the order said, with what stays to pack after
    read_set: list
    scans: list[str]  # what each scan named on the list, in scan order


def _over(pick: dict, item: dict, rest: Decimal, asked: Decimal, where: str) -> Refusal:
    if pick["status"] == "open":
        return Refusal(f"Pick list {pick['number']} is not confirmed yet, so nothing on it is picked to pack: "
                       f"confirm what was picked first.", "pack_exceeds_pick", pick=pick["number"],
                       item=item["name"], rest="0", asked=fmt_qty(asked))
    return Refusal(f"Pick list {pick['number']} has only {fmt_qty(rest)} {item['unit']} of {item['name']}{where} "
                   f"picked and not packed yet; {fmt_qty(asked)} can't be packed.", "pack_exceeds_pick",
                   pick=pick["number"], item=item["name"], rest=fmt_qty(rest), asked=fmt_qty(asked))


def _package_number(ctx: Ctx, code: str) -> str | None:
    """The number of the package whose barcode is the code, exactly, once its spaces at either end are gone; an
    empty code names no package."""
    text = code.strip()
    if not text:
        return None
    return ctx.conn.execute(select(t.package.c.number).where(
        t.package.c.company_id == ctx.company_id, t.package.c.barcode == text)).scalar_one_or_none()


def _barcode(ctx: Ctx, said: str | None) -> str | None:
    """The package barcode exactly as given, once its spaces at either end are gone; one used by another package of
    the books is refused."""
    if said is None:
        return None
    code = said.strip()
    if not code:
        raise Refusal("A package barcode needs at least one character.", "barcode_empty", field="barcode")
    owner = _package_number(ctx, code)
    if owner is not None:
        raise Refusal(f"{code} is already the barcode of package {owner}.", "barcode_exists", field="barcode",
                      barcode=code, package=owner)
    found = _resolved(ctx, code)
    if found is not None:
        what = found["item"]["name"] if found["item"] is not None else f"bin {found['bin']['code']}"
        raise Refusal(f"{code} is already the barcode of {what}.", "barcode_exists", field="barcode", barcode=code)
    return code


def _pack_plan(ctx: Ctx, inp: PackPick) -> PackPlan:
    pick = _find_pick(ctx, inp.pick)
    _refuse_closed(pick, picked_ok=True)
    rows = _pick_lines(ctx, pick)
    items = _items(ctx, {r["item_id"] for r in rows})
    lots = _lot_numbers(ctx, pick, items)
    packed = _packed(ctx, pick)
    before: dict[str, Decimal] = {}
    for p in packed:
        before[p["pick_line_id"]] = before.get(p["pick_line_id"], ZERO) + p["qty"]
    rest = {r["id"]: to_decimal(r["picked"]) - before.get(r["id"], ZERO) for r in rows}
    scans = check_scans(ctx, pick, rows, items, lots, inp.scans)
    lines: list[dict] = []
    shown: list[dict] = []
    for said in inp.lines:
        item = find_item(ctx, said.item)
        mine = [r for r in rows if r["item_id"] == item["id"]]
        where = ""
        if mine and said.lot:
            mine = [r for r in mine if r["lot_id"] in lots and same_text(lots[r["lot_id"]], said.lot)]
            where = f" in lot {lots[mine[0]['lot_id']] if mine else said.lot.strip()}"
        if not mine:
            raise Refusal(f"Pick list {pick['number']} has no {item['name']}{where} to pack.", "pack_not_on_pick",
                          pick=pick["number"], item=item["name"])
        have = sum((rest[r["id"]] for r in mine), ZERO)
        if said.quantity > have:
            raise _over(pick, item, have, said.quantity, where)
        left = said.quantity
        for r in mine:
            part = min(rest[r["id"]], left)
            if part <= 0:
                continue
            rest[r["id"]] -= part
            left -= part
            lot = lots.get(r["lot_id"]) if r["lot_id"] else None
            same = next((x for x in lines if x["pick_line"] == r["id"]), None)
            if same is not None:
                same["qty"] += part
            else:
                lines.append({"pick_line": r["id"], "item": item, "lot": r["lot_id"], "qty": part})
            row = next((x for x in shown if (x["item"]["id"], x["lot_number"]) == (item["id"], lot)), None)
            if row is None:
                shown.append({"item": item, "lot_number": lot, "qty": part})
            else:
                row["qty"] += part
    for row in shown:
        row["left"] = sum((rest[r["id"]] for r in rows if r["item_id"] == row["item"]["id"]), ZERO)
    read_set = sorted({("company", ctx.company_id), ("warehouse_pick", pick["id"]),
                       *(("warehouse_pick_line", r["id"]) for r in rows),
                       *(("warehouse_package", p["package_id"]) for p in packed),
                       *(("warehouse_package_line", p["id"]) for p in packed)})
    return PackPlan(pick, _warehouse_name(ctx, pick["warehouse_id"]), inp.kind or KIND, _barcode(ctx, inp.barcode),
                    bool(inp.close), lines, shown, read_set, scans)


def _package_words(plan: PackPlan) -> str:
    code = f" with barcode {plan.barcode}" if plan.barcode else ""
    state = "closed: the goods are in it" if plan.closed else "left open"
    return f"a new {plan.kind}{code}, {state}"


def preview_pack_pick(ctx: Ctx, inp: PackPick) -> Preview:
    plan = _pack_plan(ctx, inp)
    pick = plan.pick
    sh = Shown(ctx.currency)
    sh.title("Pack a pick")
    sh.line("Pick list", f"{pick['number']} for sales order {pick['order_number']} in {plan.warehouse}")
    sh.line("Package", _package_words(plan))
    for row in plan.shown:
        item = row["item"]
        lot = f", lot {row['lot_number']}" if row["lot_number"] else ""
        after = (f"{fmt_qty(row['left'])} picked still to pack" if row["left"] > 0
                 else "nothing picked is left to pack")
        sh.line(item["name"], f"{sh.quantity(fmt_qty(row['qty']))} {item['unit']} into this {plan.kind}{lot}; "
                              f"{after}")
    if plan.scans:
        sh.line("Scans", "; ".join(plan.scans))
    sh.book(NOTHING_POSTS)
    if inp.kind is None:
        sh.filled("kind", KIND, "default", f"{KIND}: you did not name a package, so the goods go in a {KIND}.")
    card = sh.card()
    return Preview(card, state_token(json.dumps({"card": card.as_dict(), "rows": plan.read_set}, sort_keys=True, default=str)))


def read_set_pack_pick(ctx: Ctx, inp: PackPick) -> list[tuple[str, str]]:
    return _pack_plan(ctx, inp).read_set


def commit_pack_pick(ctx: Ctx, inp: PackPick, key: str) -> Result:
    plan = _pack_plan(ctx, inp)
    pick = plan.pick
    number = next_number(ctx, "PKG", ctx.today)
    package_id = new_id()
    made = ctx.conn.execute(dialect.insert_on_conflict_do_nothing(
        ctx, t.package, constraint="uq_warehouse_package_barcode").values(
        id=package_id, company_id=ctx.company_id, number=number, pick_id=pick["id"], kind=plan.kind,
        barcode=plan.barcode, status="closed" if plan.closed else "open", created_at=now(),
    ).returning(t.package.c.id)).first()
    if made is None:  # another approval gave a package this barcode since the card was made
        raise Refusal(f"{plan.barcode} is already the barcode of another package.", "barcode_exists",
                      field="barcode", barcode=plan.barcode)
    for line in plan.lines:
        ctx.conn.execute(t.package_line.insert().values(
            id=new_id(), company_id=ctx.company_id, package_id=package_id, pick_line_id=line["pick_line"],
            item_id=line["item"]["id"], lot_id=line["lot"], qty=fmt_qty(line["qty"])))
    said = "; ".join(f"{fmt_qty(row['qty'])} x {row['item']['name']}"
                     + (f", lot {row['lot_number']}" if row["lot_number"] else "") for row in plan.shown)
    closed = ", closed" if plan.closed else ""
    return Result(f"Packed {said} into {plan.kind} {number}{closed} for pick list {pick['number']}. Nothing posted: "
                  f"packing moves no stock.", {"number": number}, [], [])


class GetPackingSlip(Input):
    pick: str = Field(min_length=1, max_length=40, description="The pick list number as the owner said it.")


def run_get_packing_slip(ctx: Ctx, inp: GetPackingSlip) -> Result:
    """The pick list's packages in number order, each with its kind, barcode and state, and what it holds: by
    item and lot, in pick line order."""
    pick = _find_pick(ctx, inp.pick)
    packages = _packages(ctx, pick)
    packed = _packed(ctx, pick)
    items = _items(ctx, {p["item_id"] for p in packed})
    lots = _lot_numbers(ctx, pick, items)
    held: dict[str, dict[str, list]] = {p["id"]: {} for p in packages}
    for p in packed:
        item = items[p["item_id"]]
        lot = f"lot {lots.get(p['lot_id'], 'no longer on hand')}" if p["lot_id"] else ""
        of = " | ".join(x for x in (p["number"], item["name"], lot) if x)
        got = held[p["package_id"]].setdefault(of, [item, lot, ZERO])
        got[2] += p["qty"]
    sh = Shown(ctx.currency)
    said = []
    for package in packages:
        code = f", barcode {package['barcode']}" if package["barcode"] else ""
        what = "; ".join(f"{sh.quantity(qty, 'packed', of)} {item['unit']} of {item['name']}"
                         + (f", {lot}" if lot else "")
                         for of, (item, lot, qty) in held[package["id"]].items()) or "nothing"
        said.append(f"{package['number']} ({package['kind']}{code}, {package['status']}): {what}")
    wh = _warehouse_name(ctx, pick["warehouse_id"])
    head = (f"Packing slip of pick list {pick['number']} for sales order {pick['order_number']} in {wh}, "
            f"{pick['status']}.")
    text = "\n".join([head, *said]) if said else f"{head}\nNothing is packed yet."
    return Result(text, {"pick": pick["number"], "count": len(packages)}, amounts=sh.amounts)


PACK_PICK = WriteContract(
    "pack_pick", CALLER, "write",
    "Pack picked goods of a pick list into a new box, pallet or envelope, with its own barcode, the scans checked, "
    "and closed if the owner says; only what is picked and not packed yet. It moves no stock and posts nothing.",
    PackPick, preview=preview_pack_pick, commit=commit_pack_pick,
    find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="pack_pick"),
    read_set=read_set_pack_pick, moves_money=False, policy_class="routine",
    no_date_reason={"en": "packing moves no stock and posts nothing."}, amounts=())

GET_PACKING_SLIP = Contract(
    "get_packing_slip", CALLER, "read",
    "Show a pick list's packing slip: each package with its kind, barcode and state, and what it holds.",
    GetPackingSlip, run=run_get_packing_slip, amounts=("packed",))


class PackageByBarcodeIn(ServiceModel):
    code: str  # the barcode text as read; its spaces at either end are trimmed here


class PackageByBarcodeOut(ServiceModel):
    package: str | None  # the number of the package whose barcode is the code, or none


def package_by_barcode_fn(ctx: Ctx, inp: PackageByBarcodeIn) -> dict:
    """The number of the package whose barcode is the code, exactly after trimming, or none when no package
    holds it. An empty code names no package."""
    return {"package": _package_number(ctx, inp.code)}


SERVICES = [Service("package_by_barcode", "read", PackageByBarcodeIn, PackageByBarcodeOut, package_by_barcode_fn)]

CONTRACTS = [PACK_PICK, GET_PACKING_SLIP]

DECLARES = {"tool_areas": {"pack_pick": ToolPlace(area="warehouse", place=90),
                           "get_packing_slip": ToolPlace(area="warehouse", place=100)}}
