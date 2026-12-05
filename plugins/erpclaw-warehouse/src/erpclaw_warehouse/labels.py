"""Labels by chat: the label rows of a goods receipt or of one item, and the label definition the documents hub
renders.

A label is a named read, not a numbered document: nothing declares it on a series and nothing stores it. Each row
names the item, the code to print (the item's first piece code, else its first code, else none), the bin and how many
labels: a receipt gives one label for each piece of each line, times the copies; an item alone gives the copies. The
receipt's lines come through stock's goods-receipt service, and the codes through stock's item-codes service; this
module reads no stock table. The rows render through the hub's one document model, as a table with no money in it.
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import Field

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.documents import DocumentModel, branding, render_text
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty, to_decimal

from .bins import CALLER, _stock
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
    copies: int = Field(default=1, ge=1, le=100,
                        description="How many labels for each piece, only if the owner said; otherwise one.")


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


def label_rows(ctx: Ctx, inp: GetLabels) -> tuple[list[dict], str | None]:
    """The label rows (item, barcode, bin, quantity) in receipt line order, and the receipt's number."""
    if inp.receipt is None and inp.item is None:
        raise Refusal("Name the goods receipt or the item to print labels for.", "labels_need_receipt_or_item")
    item = find_item(ctx, inp.item) if inp.item is not None else None
    copies = Decimal(inp.copies)
    if inp.receipt is None:
        return [{"item": item["name"], "barcode": _code(ctx, item["id"]), "bin": "", "quantity": copies}], None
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
    return rows, receipt["number"]


def label_document(ctx: Ctx, rows: list[dict], receipt: str | None) -> DocumentModel:
    """The label definition: the rows as the hub's document model, one table row for each label row."""
    reference = f"Labels for goods receipt {receipt}." if receipt else "Labels for one item."
    return DocumentModel.model_validate({
        "kind": KIND, "template": TEMPLATE, "title": "Labels", "number": receipt or NUMBER, "date": ctx.today,
        "currency": ctx.currency, "file_word": FILE_WORD, "parties": [], "references": [reference],
        "currency_line": False, "closing": False,
        "table": {"columns": COLUMNS, "rows": [{**r, "quantity": fmt_qty(r["quantity"])} for r in rows]}})


def run_get_labels(ctx: Ctx, inp: GetLabels) -> Result:
    """The label rows, rendered through the label definition on the hub; each row an amount `label` of
    "<item> | <barcode> | <bin>" with its number of labels."""
    rows, receipt = label_rows(ctx, inp)
    sh = Shown(ctx.currency)
    for r in rows:
        sh.quantity(fmt_qty(r["quantity"]), "label", f"{r['item']} | {r['barcode']} | {r['bin']}")
    text = render_text(label_document(ctx, rows, receipt), branding(ctx))
    data = {"count": len(rows), "copies": inp.copies, **({"receipt": receipt} if receipt else {})}
    return Result(text, data, amounts=sh.amounts)


GET_LABELS = Contract(
    "get_labels", CALLER, "read",
    "Show the labels to print for a goods receipt or an item: each item with its barcode, bin and how many labels.",
    GetLabels, run=run_get_labels, amounts=("label",))

CONTRACTS = [GET_LABELS]

DECLARES = {"tool_areas": {"get_labels": ToolPlace(area="warehouse", place=110)},
            "uses": ["stock.goods_receipts", "stock.item_barcodes"]}
