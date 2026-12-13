"""Labels by chat: the label rows of a goods receipt or of one item, or of the bins of a warehouse, and the label
definition the documents hub renders.

A label is a named read, not a numbered document: nothing declares it on a series and nothing stores it. Each row
names the item, the code to print (the item's first piece code, else its first code, else none), the bin and how many
labels: a receipt gives one label for each piece of each line, times the copies; an item alone gives the copies. The
receipt's lines come through stock's goods-receipt service, and the codes through stock's item-codes service; this
module reads no stock table. The bins of a warehouse come through stock's warehouse-bins service, each with the code
its label prints: the first of its barcodes the bin lookup reads back to that bin, else its own code. The rows render
through the hub's one document model, as a table with no money in it.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.documents import DocumentModel, branding, render_text
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty, to_decimal

from .bins import CALLER, _stock, _warehouse
from .picks import _items

KIND = "labels"
TEMPLATE = "labels-pdf/1"
FILE_WORD = "Labels"
NUMBER = "LABELS"  # the document number of an item's labels, which no receipt numbers
COLUMNS = [
    {"key": "item", "title": "Item", "width": 4, "align": "left"},
    {"key": "barcode", "title": "Barcode", "width": 4, "align": "left"},
    {"key": "bin", "title": "Bin", "width": 2, "align": "left"},
    {"key": "quantity", "title": "Labels", "width": 2, "align": "right"},
]


class GetLabels(Input):
    receipt: str | None = Field(default=None, min_length=1, max_length=40,
                                description="The goods receipt number as the owner said it: a label for each piece "
                                            "received.")
    item: str | None = Field(default=None, min_length=1, max_length=200,
                             description="The item name exactly as said: only its labels.")
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse name as the owner said it, only for labels of its "
                                              "bins.")
    bins: list[Annotated[str, Field(min_length=1, max_length=40)]] | None = Field(
        default=None, min_length=1, max_length=100,
        description="Only the bins the owner named, each by its code or barcode as said; left out, every active "
                    "bin of the warehouse.")
    copies: int = Field(default=1, ge=1, le=100,
                        description="How many labels for each piece or bin, only if the owner said; otherwise one.")


def _code(ctx: Ctx, item_id: str) -> str:
    """The code a label prints for the item: its first piece code, else its first code, else none."""
    codes = _stock(ctx, "item_barcodes", item=item_id)["codes"]
    piece = next((c for c in codes if c["unit"] is None), codes[0] if codes else None)
    return piece["code"] if piece is not None else ""


def _bin_code(ctx: Ctx, line: dict) -> str:
    """The receipt line's put-away bin by its code, or nothing when the line put its goods in no bin."""
    if not line.get("bin"):
        return ""
    bins = _stock(ctx, "bin_quantities", item=line["item"], warehouse=line["warehouse"])["bins"]
    return next((b["code"] for b in bins if line["bin"] in (b["bin"], b["code"])), "")


def _check_mode(inp: GetLabels) -> None:
    """The one kind of labels a call prints: a goods receipt or an item, or the bins of a warehouse."""
    if inp.warehouse is not None and (inp.receipt is not None or inp.item is not None):
        raise Refusal("Print labels for a goods receipt or an item, or for the bins of a warehouse, not both.",
                      "labels_one_kind", field="warehouse")
    if inp.bins is not None and inp.warehouse is None:
        raise Refusal("Name the warehouse the bins are in.", "labels_need_warehouse", field="warehouse")
    if inp.receipt is None and inp.item is None and inp.warehouse is None:
        raise Refusal("Name the goods receipt, the item or the warehouse to print labels for.",
                      "labels_need_receipt_or_item")


def _bin_rows(ctx: Ctx, inp: GetLabels) -> tuple[list[dict], str, list[str]]:
    """The label rows of a warehouse's bins, the warehouse's name, and the codes of the bins whose label prints
    the bin's own code because no barcode of theirs reads back to them."""
    wh = _warehouse(ctx, inp.warehouse)
    found = _stock(ctx, "warehouse_bins", warehouse=wh["id"])["bins"]
    by_bin = {b["bin"]: b for b in found}
    if inp.bins is None:
        chosen = [b for b in found if b["active"]]
        if not chosen:
            words = "has no bins yet." if not found else "has no active bins."
            raise Refusal(f"{wh['name']} {words}", "labels_no_bins")
    else:
        chosen, seen = [], set()
        for said in inp.bins:
            hit = _stock(ctx, "find_bin", warehouse=wh["id"], code=said)
            if hit["bin"] not in seen:
                seen.add(hit["bin"])
                chosen.append(by_bin[hit["bin"]])
    copies = Decimal(inp.copies)
    rows = [{"item": "", "barcode": b["label_code"], "bin": b["code"], "quantity": copies} for b in chosen]
    printed_code = [b["code"] for b in chosen if b["label_code"] == b["code"] and b["code"] not in b["barcodes"]]
    return rows, wh["name"], printed_code


def _label_rows(ctx: Ctx, inp: GetLabels) -> tuple[list[dict], str | None, str | None, list[str]]:
    """The label rows, the receipt's number or the warehouse's name, and the bins printing their own code."""
    _check_mode(inp)
    if inp.warehouse is not None:
        rows, name, printed_code = _bin_rows(ctx, inp)
        return rows, None, name, printed_code
    item = find_item(ctx, inp.item) if inp.item is not None else None
    copies = Decimal(inp.copies)
    if inp.receipt is None:
        return [{"item": item["name"], "barcode": _code(ctx, item["id"]), "bin": "", "quantity": copies}], None, \
            None, []
    receipt = _stock(ctx, "goods_receipts", number=inp.receipt.strip().upper())["receipts"][0]
    lines = [ln for ln in receipt["lines"] if item is None or ln["item"] == item["id"]]
    if not lines:
        raise Refusal(f"Goods receipt {receipt['number']} holds no {item['name']}.", "labels_item_not_on_receipt",
                      receipt=receipt["number"], item=item["name"])
    names = _items(ctx, {ln["item"] for ln in lines})
    codes: dict[str, str] = {}
    rows = []
    for ln in lines:
        if ln["item"] not in codes:
            codes[ln["item"]] = _code(ctx, ln["item"])
        rows.append({"item": names[ln["item"]]["name"], "barcode": codes[ln["item"]], "bin": _bin_code(ctx, ln),
                     "quantity": to_decimal(ln["qty"]) * copies})
    return rows, receipt["number"], None, []


def label_rows(ctx: Ctx, inp: GetLabels) -> tuple[list[dict], str | None]:
    """The label rows (item, barcode, bin, quantity) in receipt line order, and the receipt's number; none for an
    item's labels or for a warehouse's bin labels."""
    rows, receipt, _name, _printed_code = _label_rows(ctx, inp)
    return rows, receipt


def label_document(ctx: Ctx, rows: list[dict], receipt: str | None,
                   warehouse: str | None = None) -> DocumentModel:
    """The label definition: the rows as the hub's document model, one table row for each label row."""
    if receipt:
        reference = f"Labels for goods receipt {receipt}."
    elif warehouse:
        reference = f"Labels for the bins of {warehouse}."
    else:
        reference = "Labels for one item."
    return DocumentModel.model_validate({
        "kind": KIND, "template": TEMPLATE, "title": "Labels", "number": receipt or NUMBER, "date": ctx.today,
        "currency": ctx.currency, "file_word": FILE_WORD, "parties": [], "references": [reference],
        "currency_line": False, "closing": False,
        "table": {"columns": COLUMNS, "rows": [{**r, "quantity": fmt_qty(r["quantity"])} for r in rows]}})


def run_get_labels(ctx: Ctx, inp: GetLabels) -> Result:
    """The label rows, rendered through the label definition on the hub; each row an amount `label` of
    "<item> | <barcode> | <bin>" with its number of labels. A bin whose label prints its own code is named after
    the table, so its printed code is not taken for a barcode."""
    rows, receipt, warehouse, printed_code = _label_rows(ctx, inp)
    sh = Shown(ctx.currency)
    for r in rows:
        sh.quantity(fmt_qty(r["quantity"]), "label", f"{r['item']} | {r['barcode']} | {r['bin']}")
    text = render_text(label_document(ctx, rows, receipt, warehouse=warehouse), branding(ctx))
    for code in printed_code:
        text += (f" {code} has no barcode, so its label prints its code: a bin field reads it, a pick or pack "
                 "scan does not.")
    data = {"count": len(rows), "copies": inp.copies}
    if receipt:
        data["receipt"] = receipt
    if warehouse:
        data["warehouse"] = warehouse
    return Result(text, data, amounts=sh.amounts)


GET_LABELS = Contract(
    "get_labels", CALLER, "read",
    "Show the labels to print for a goods receipt or an item, or for the bins of a warehouse: each row with its "
    "barcode, bin and how many labels.",
    GetLabels, run=run_get_labels, amounts=("label",))

CONTRACTS = [GET_LABELS]

DECLARES = {"tool_areas": {"get_labels": ToolPlace(area="warehouse", place=110)},
            "uses": ["stock.goods_receipts", "stock.item_barcodes", "stock.warehouse_bins"]}
