"""The stock plugin: warehouses, stock items, the stock ledger and its valuation (moving average and FIFO).

Its interface is the stock contract, version stock/1: services other plugins call inside one of their own
transactions (plugin contract v1). It never posts for another plugin's document: `issue`, `return_in` and
`reverse_movements` return the stock lines and the contribution the document's owner posts, and the comparison they
register runs before the owner's commit ends. The services are never offered to the model. The fixtures in the
engine's `tests/contracts/stock/v1/` are the contract's cases, for the producer and every consumer.

Later seams are additive: stock/2 (warehouse and stock-item setup) and stock/3 (the goods-in pair `preview_receive`
and `receive_in`, the return-out pair `preview_return_out` and `return_out`, the `goods_receipts` read, the
pass-through lot, serial, expiry, unit, bin, scan, first-serial, serial-count, use-expired-lot and reservation
fields refused while not in ERPClaw yet, and the `card_rows` on the outputs that carry them back to the owner's
card). Each line `receive_in` answers names its own `entry_ids` (a line of serials has one for each unit), so the
owner pairs entries with its lines by them.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import model_serializer

from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.declarations import AreaDecl, ExportFile, OwedSource, PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.module_registry import join_modules
from erpclaw_core.plugins import Plugin

from . import numbers, service, opening_stock
from .pass_through import refuse_unfilled
from .export_files import _stock
from .tables import TABLES
from .opening_stock import CONTRACT as OPENING_STOCK
from .opening_stock import (OpeningFileInput, OpeningFileOutput, make_opening_stock as make_opening_stock_fn,
                            preview_opening_stock as preview_opening_stock_fn)
from .write_off import CONTRACT as WRITE_OFF
from .count_stock import CONTRACT as STOCK_COUNT
from .cancellation import CONTRACT as CANCEL_STOCK
from .reverse_goods_received import CONTRACT as REVERSE_GOODS_RECEIVED
from .goods_received import CONTRACT as GOODS_RECEIVED
from .stock_metric import STOCK_ON_HAND

# ---------------------------------------------------------------- the contract's models (stock/1)
# Every figure crosses as a canonical decimal string; item and warehouse are ids (the consumer resolves names).
# A quantity is text on the way in, so a bad one is refused by the service with its field and value (bad_quantity),
# never by the model's own validation.


class Omitting(ServiceModel):
    """An output whose optional fields are left out when empty, never sent as null: a choice gives `chosen` or
    `short`, and a line's `card_note` is there only when its cost is zero."""

    @model_serializer(mode="wrap")
    def _omit_empty(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}


class ItemIn(ServiceModel):
    item: str
    warehouse: str | None = None


class WarehouseOnHand(ServiceModel):
    warehouse: str
    name: str
    qty: str
    value: str
    currency: str
    reserved: str
    available: str


class OnHandOut(ServiceModel):
    warehouses: list[WarehouseOnHand]
    read_set: list[list[str]]


class StockItemsOut(ServiceModel):
    items: list[str]


class EntryMarksIn(ServiceModel):
    entry_ids: list[str]


class EntryMarks(Omitting):
    """The lot and the serial one stock entry moved, by number and by id, and the lot's expiry day; each left out
    when it has none."""

    entry: str
    lot: str | None = None
    expiry: str | None = None
    serial: str | None = None
    lot_id: str | None = None
    serial_id: str | None = None


class EntryMarksOut(ServiceModel):
    entries: list[EntryMarks]


class ChooseIn(ServiceModel):
    item: str
    qty: str
    warehouse: str | None = None
    lot: str | None = None
    serial: str | None = None


class Held(Omitting):
    warehouse: str
    qty: str
    # Why this warehouse was chosen when the caller named none: serial, only_one, item_default,
    # company_default or enough. Empty when the caller named the warehouse, and on a short answer.
    why: str | None = None


class ChooseOut(Omitting):
    chosen: Held | None = None
    short: list[Held] | None = None


class IssueLine(ServiceModel):
    item: str
    warehouse: str
    qty: str
    lot: str | None = None
    serial: str | None = None
    use_expired_lot: bool = False
    reservation: str | None = None
    from_bins: str | None = None  # the part of qty leaving bins the caller lowers in the same commit (a pick's)


class IssueIn(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    lines: list[IssueLine]


class CardFigure(ServiceModel):
    """One figure a card row shows: the exact decimal text and its kind (`quantity` for a count, the money kinds
    for money)."""

    text: str
    kind: Literal["quantity", "amount", "unit_price"]


class CardRow(Omitting):
    """One row of an owner's card, as a stock service renders it: a label, its value, and its figures. Left out
    when empty, as its figures are."""

    label: str
    value: str
    figures: list[CardFigure] | None = None


class Cost(Omitting):
    cost: str
    currency: str
    card_note: str | None = None  # a zero cost: "less than 0.01 USD", the currency's smallest unit, for the card
    card_rows: list[CardRow] | None = None


class LedgerLine(ServiceModel):
    account: str
    debit: str
    credit: str
    currency: str


class PreviewIssueOut(ServiceModel):
    lines: list[Cost]
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]


class IssueOut(ServiceModel):
    lines: list[Cost]
    ledger_lines: list[LedgerLine]
    entry_ids: list[str]


class OriginalLine(ServiceModel):
    voucher: str
    line: int


class ReturnIn(ServiceModel):
    voucher_type: str
    voucher: str
    posting_date: date
    original: OriginalLine
    qty: str
    lot: str | None = None
    serial: str | None = None


class PreviewReturnOut(Omitting):
    cost: str
    currency: str
    ledger_lines: list[LedgerLine]
    read_set: list[list[str]]
    card_rows: list[CardRow] | None = None


class ReturnOut(Omitting):
    cost: str
    currency: str
    ledger_lines: list[LedgerLine]
    entry_id: str
    card_rows: list[CardRow] | None = None


class ReturnableRow(Omitting):
    """One issue entry of a document line: what it issued and what can still come back, with the lot and the
    serial it moved when it moved any."""

    entry: str
    qty: str
    left: str
    lot: str | None = None
    lot_id: str | None = None
    expiry: str | None = None
    serial: str | None = None
    serial_id: str | None = None


class ReturnableOut(Omitting):
    item: str | None = None
    unit: str | None = None
    rows: list[ReturnableRow]


class Voucher(ServiceModel):
    voucher_type: str
    voucher: str


class PreviewReverseIn(ServiceModel):
    original: Voucher
    reversal_date: date


class ReverseIn(ServiceModel):
    original: Voucher
    reversal_date: date
    reversal: Voucher


class Mirror(ServiceModel):
    item: str
    warehouse: str
    direction: str
    qty: str
    value: str
    qty_after: str
    value_after: str
    currency: str


class Net(ServiceModel):
    account: str
    net: str
    currency: str


class ReverseBin(ServiceModel):
    """A bin a reversal's mirror puts goods back into (`in`) or takes them out of (`out`): its original's own bin."""
    item: str
    warehouse: str
    bin: str
    code: str
    qty: str
    direction: str


class PreviewReverseOut(Omitting):
    mirror_entries: list[Mirror]
    contribution: list[Net]
    read_set: list[list[str]]
    bins: list[ReverseBin] | None = None
    card_rows: list[CardRow] | None = None


class ReverseOut(ServiceModel):
    contribution: list[Net]
    entry_ids: list[str]


# ---------------------------------------------------------------- additive setup models (stock/2)

class NoInput(ServiceModel):
    pass


class WarehouseRow(ServiceModel):
    warehouse: str
    name: str
    account: str
    company_default: bool


class WarehousesOut(ServiceModel):
    warehouses: list[WarehouseRow]


class PreviewWarehouseIn(ServiceModel):
    name: str
    account: str | None = None
    company_default: bool = False


class AccountRef(ServiceModel):
    account: str
    number: str
    name: str


class PreviewWarehouseOut(ServiceModel):
    name: str
    account: AccountRef
    company_default: bool
    read_set: list[list[str]]


class WarehouseIn(ServiceModel):
    name: str
    account: str
    company_default: bool = False


class WarehouseOut(ServiceModel):
    warehouse: str
    name: str
    account: str
    company_default: bool


class PreviewStockItemIn(ServiceModel):
    item: str | None = None
    method: str
    default_warehouse: str | None = None


class Named(ServiceModel):
    warehouse: str
    name: str


class PreviewStockItemOut(Omitting):
    method: str
    default_warehouse: Named | None = None
    read_set: list[list[str]]


class StockItemIn(ServiceModel):
    item: str
    method: str
    default_warehouse: str | None = None


class StockItemOut(Omitting):
    item: str
    method: str
    default_warehouse: str | None = None
    kind: str


# ---------------------------------------------------------------- the services

def _rows(read_set) -> list[list[str]]:
    return [list(r) for r in read_set]


def stock_on_hand(ctx, inp: ItemIn) -> dict:
    return service.stock_on_hand(ctx, inp.item, inp.warehouse)


def entry_marks(ctx, inp: EntryMarksIn) -> dict:
    return {"entries": service.entry_marks(ctx, inp.entry_ids)}


def choose_warehouse(ctx, inp: ChooseIn) -> dict:
    refuse_unfilled(inp.model_dump(), ())
    return {k: v for k, v in service.choose_warehouse(ctx, inp.item, inp.qty, inp.warehouse,
                                                     serial=inp.serial).items()}


def preview_issue(ctx, inp: IssueIn) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), (), line=n)
    out = service.preview_issue(ctx, inp.posting_date, [ln.model_dump() for ln in inp.lines], inp.voucher_type)
    return {**out, "read_set": _rows(out["read_set"])}


def issue(ctx, inp: IssueIn) -> dict:
    for n, ln in enumerate(inp.lines, 1):
        refuse_unfilled(ln.model_dump(), (), line=n)
    return service.issue(ctx, inp.voucher_type, inp.voucher, inp.posting_date, [ln.model_dump() for ln in inp.lines])


def preview_return(ctx, inp: ReturnIn) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot",))
    out = service.preview_return(ctx, inp.posting_date, inp.original.voucher, inp.original.line, inp.qty,
                                 lot=inp.lot, serial=inp.serial)
    return {**out, "read_set": _rows(out["read_set"])}


def return_in(ctx, inp: ReturnIn) -> dict:
    refuse_unfilled(inp.model_dump(), ("lot",))
    return service.return_in(ctx, inp.voucher_type, inp.voucher, inp.posting_date, inp.original.voucher,
                             inp.original.line, inp.qty, lot=inp.lot, serial=inp.serial)


def returnable(ctx, inp: OriginalLine) -> dict:
    return service.returnable(ctx, inp.voucher, inp.line)


def preview_reverse(ctx, inp: PreviewReverseIn) -> dict:
    out = service.preview_reverse(ctx, inp.original.voucher_type, inp.original.voucher, inp.reversal_date)
    return {**out, "read_set": _rows(out["read_set"])}


def reverse_movements(ctx, inp: ReverseIn) -> dict:
    return service.reverse_movements(ctx, inp.original.voucher_type, inp.original.voucher, inp.reversal_date,
                                     inp.reversal.voucher_type, inp.reversal.voucher)


def _warehouse_row(row: dict) -> dict:
    return {"warehouse": row["id"], "name": row["name"], "account": row["account_id"],
            "company_default": row["is_default"]}


def stock_items(ctx, inp: NoInput) -> dict:
    """The company's stock item ids, in id order: every item the stock plugin keeps on hand."""
    from sqlalchemy import select

    from .tables import stock_item

    return {"items": list(ctx.conn.execute(select(stock_item.c.item_id).where(
        stock_item.c.company_id == ctx.company_id).order_by(stock_item.c.item_id)).scalars())}


def list_warehouses(ctx, inp: NoInput) -> dict:
    return {"warehouses": [_warehouse_row(row) for row in service.warehouses(ctx)]}


def preview_create_warehouse(ctx, inp: PreviewWarehouseIn) -> dict:
    return service.preview_create_warehouse(ctx, inp.name, inp.account, default=inp.company_default)


def create_warehouse(ctx, inp: WarehouseIn) -> dict:
    service.authorize(ctx, None, "create_warehouse")
    warehouse = service.create_warehouse(ctx, inp.name, inp.account, default=inp.company_default)
    return _warehouse_row(service.warehouse(ctx, warehouse))


def preview_make_stock_item(ctx, inp: PreviewStockItemIn) -> dict:
    return service.preview_make_stock_item(ctx, inp.item, inp.method, inp.default_warehouse)


def make_stock_item(ctx, inp: StockItemIn) -> dict:
    service.authorize(ctx, None, "make_stock_item")
    service.make_stock_item(ctx, inp.item, inp.method, inp.default_warehouse)
    result = {"item": inp.item, "method": inp.method, "kind": service.company_item(ctx, inp.item)["kind"]}
    if inp.default_warehouse is not None:
        result["default_warehouse"] = inp.default_warehouse
    return result


class OpeningInput(ServiceModel):
    lines: list[dict[str, str]]


class OpeningWriteInput(OpeningInput):
    voucher_id: str
    number: str


class OpeningOutput(ServiceModel):
    currency: str
    lines: list[dict[str, str]]
    read_set: list[list[str]]
    details: list[dict[str, str]]


class OpeningWritten(ServiceModel):
    voucher_id: str


def plan_position_stock(ctx, inp: OpeningInput) -> dict:
    plan = opening_stock.plan_opening(ctx, opening_stock.RecordOpeningStock(lines=inp.lines))
    return {"currency": ctx.currency,
            "lines": [{"account": mv.pair.account, "debit": str(mv.value)} for mv in plan.moves],
            "read_set": _rows(plan.read_set),
            "details": [{"item": item["name"], "warehouse": mv.pair.wh["name"],
                         "quantity": str(mv.qty), "rate": str(rate), "value": str(mv.value)}
                        for item, mv, rate in zip(plan.items, plan.moves, plan.rates)]}


def write_position_stock(ctx, inp: OpeningWriteInput) -> dict:
    from erpclaw_core import approvals, ledger, models
    from erpclaw_core.common import Refusal
    from sqlalchemy import select

    service.authorize(ctx, None, "write_position_stock")
    approval_id = approvals.committing(ctx)
    card = ctx.conn.execute(select(models.approval).where(models.approval.c.id == approval_id)).mappings().one()
    posting = ctx.conn.execute(select(models.posting.c.id).where(
        models.posting.c.company_id == ctx.company_id, models.posting.c.voucher_type == ledger.OPENING,
        models.posting.c.voucher_id == inp.voucher_id)).first()
    if card["contract"] != "record_opening_position" or posting is None:
        raise Refusal("Opening stock needs its approved opening position.", "not_approved")
    plan = opening_stock.plan_opening(ctx, opening_stock.RecordOpeningStock(lines=inp.lines), lock=True)
    service.check_fresh(ctx, [mv.pair for mv in plan.moves], plan.read_set)
    opening_stock.write_opening_rows(ctx, plan, inp.voucher_id, inp.number, ledger.OPENING, inp.voucher_id)
    return {"voucher_id": inp.voucher_id}


# After the shared models: the stock/3 service modules reuse the contract's output shapes (CardRow,
# LedgerLine, Omitting, OriginalLine), so they import below, once those names exist.
from . import goods_in, goods_receipts  # noqa: E402


# ---------------------------------------------------------------- registration by module
# Each module of this package that defines DECLARES joins its CONTRACTS (each name and effect into the manifest's
# contracts, the objects into the plugin's), its SERVICES (into both service lists) and its declarations into the
# manifest and the plugin below. Today's contracts, services and declarations stay as they are; a name given twice
# is an import error. Later subjects arrive as new modules; this file does not change for them.

_BASE_SERVICES = [
    Service("plan_position_stock", "read", OpeningInput, OpeningOutput, plan_position_stock),
    Service("write_position_stock", "write", OpeningWriteInput, OpeningWritten, write_position_stock),
    Service("preview_opening_stock", "read", OpeningFileInput, OpeningFileOutput, preview_opening_stock_fn),
    Service("make_opening_stock", "write", OpeningFileInput, OpeningFileOutput, make_opening_stock_fn),
    Service("stock_on_hand", "read", ItemIn, OnHandOut, stock_on_hand),
    Service("stock_items", "read", NoInput, StockItemsOut, stock_items),
    Service("entry_marks", "read", EntryMarksIn, EntryMarksOut, entry_marks),
    Service("choose_warehouse", "read", ChooseIn, ChooseOut, choose_warehouse),
    Service("preview_issue", "read", IssueIn, PreviewIssueOut, preview_issue),
    Service("issue", "write", IssueIn, IssueOut, issue),
    Service("preview_return", "read", ReturnIn, PreviewReturnOut, preview_return),
    Service("return_in", "write", ReturnIn, ReturnOut, return_in),
    Service("returnable", "read", OriginalLine, ReturnableOut, returnable),
    Service("preview_reverse", "read", PreviewReverseIn, PreviewReverseOut, preview_reverse),
    Service("reverse_movements", "write", ReverseIn, ReverseOut, reverse_movements),
    Service("list_warehouses", "read", NoInput, WarehousesOut, list_warehouses),
    Service("preview_create_warehouse", "read", PreviewWarehouseIn, PreviewWarehouseOut, preview_create_warehouse),
    Service("create_warehouse", "write", WarehouseIn, WarehouseOut, create_warehouse),
    Service("preview_make_stock_item", "read", PreviewStockItemIn, PreviewStockItemOut, preview_make_stock_item),
    Service("make_stock_item", "write", StockItemIn, StockItemOut, make_stock_item),
    numbers.SERVICE,
    goods_in.PREVIEW_RECEIVE,
    goods_in.RECEIVE_IN,
    goods_in.PREVIEW_RETURN_OUT,
    goods_in.RETURN_OUT,
    goods_receipts.GOODS_RECEIPTS,
    goods_receipts.RECEIPT_OF_VOUCHER,
]

_BASE_CONTRACTS = [OPENING_STOCK, WRITE_OFF, STOCK_COUNT, CANCEL_STOCK, REVERSE_GOODS_RECEIVED, GOODS_RECEIVED]
_BASE_AREAS = [AreaDecl(key="stock", words="goods received, stock counts and write-offs", place=70)]
_BASE_TOOL_AREAS = {
    "record_goods_received": ToolPlace(area="stock", place=10),
    "reverse_goods_received": ToolPlace(area="stock", place=20),
    "record_opening_stock": ToolPlace(area="stock", place=30),
    "record_stock_count": ToolPlace(area="stock", place=40),
    "write_off_stock": ToolPlace(area="stock", place=50),
    "cancel_stock_movement": ToolPlace(area="stock", place=60),
}
_BASE_SERIES = ["SC", "GR", "OS", "SW"]
_BASE_VOUCHER_TYPES = ["stock_receipt", "stock_opening", "stock_write_off", "stock_count", "stock_goods_received"]
_BASE_POSTING_TYPES = {
    "stock_goods_received": PostingType(
        moves="protected", label="a goods receipt", undo="reverse the goods receipt",
        undo_action="reverse_goods_received", source="that delivery"),
    "stock_opening": PostingType(moves="protected", label="a stock movement",
                                 undo="cancel the stock movement", undo_action="cancel_stock_movement"),
    "stock_count": PostingType(moves="protected", label="a stock movement",
                               undo="cancel the stock movement", undo_action="cancel_stock_movement"),
    "stock_write_off": PostingType(moves="protected", label="a stock movement",
                                   undo="cancel the stock movement", undo_action="cancel_stock_movement"),
    "stock_receipt": PostingType(moves="movable"),
}
_BASE_RIGHTS = {"cancel_stock_movement": "reverse", "reverse_goods_received": "reverse"}
_BASE_USES: list[str] = []
_BASE_APPROVAL_AMOUNTS: list[str] = ["record_goods_received", "reverse_goods_received", "record_opening_stock",
                                     "record_stock_count", "write_off_stock", "cancel_stock_movement"]
_BASE_DOCUMENTS: list = []


def _extend(key, base, declares):
    """The base list with the modules' entries; an entry given twice is an import error."""
    joined = list(base)
    for entry in declares.get(key, ()):
        if entry in joined:
            raise ImportError(f"{key} {entry} is declared a second time")
        joined.append(entry)
    return joined


def _merge(key, base, declares):
    """The base map with the modules' entries; a name given twice is an import error."""
    joined = dict(base)
    for name, value in declares.get(key, {}).items():
        if name in joined:
            raise ImportError(f"{key} {name} is declared a second time")
        joined[name] = value
    return joined


def _collect(gathered=None):
    """Today's contracts, services and declarations, joined with each declaring module's own.

    The modules' CONTRACTS join the contracts, their SERVICES join both service lists, and their DECLARES join
    key by key: areas, tool_areas, series, voucher_types, posting_types, rights, approval_amounts, uses,
    documents and due_work. The manifest takes the keys it offers; every other joined key stays readable in the
    returned declares.
    """
    joined = gathered if gathered is not None else join_modules("erpclaw_stock")
    contracts = list(_BASE_CONTRACTS)
    known = {c.name for c in contracts}
    for contract in joined.contracts:
        if contract.name in known:
            raise ImportError(f"contract {contract.name} is registered a second time")
        known.add(contract.name)
        contracts.append(contract)
    services = list(_BASE_SERVICES)
    offered = {s.name for s in services}
    for candidate in joined.services:
        if candidate.name in offered:
            raise ImportError(f"service {candidate.name} is registered a second time")
        offered.add(candidate.name)
        services.append(candidate)
    declares = joined.declares
    areas = list(_BASE_AREAS)
    placed = {a.key for a in areas}
    for area in declares.get("areas", ()):
        if area.key in placed:
            raise ImportError(f"area {area.key} is declared a second time")
        placed.add(area.key)
        areas.append(area)
    documents = list(_BASE_DOCUMENTS)
    kinds = {d.kind for d in documents}
    for document in declares.get("documents", ()):
        if document.kind in kinds:
            raise ImportError(f"document kind {document.kind} is declared a second time")
        kinds.add(document.kind)
        documents.append(document)
    return {"contracts": contracts, "services": services, "areas": areas,
            "tool_areas": _merge("tool_areas", _BASE_TOOL_AREAS, declares),
            "series": _extend("series", _BASE_SERIES, declares),
            "voucher_types": _extend("voucher_types", _BASE_VOUCHER_TYPES, declares),
            "posting_types": _merge("posting_types", _BASE_POSTING_TYPES, declares),
            "rights": _merge("rights", _BASE_RIGHTS, declares),
            "uses": _extend("uses", _BASE_USES, declares),
            "approval_amounts": _extend("approval_amounts", _BASE_APPROVAL_AMOUNTS, declares),
            "documents": documents, "declares": declares}


_COLLECTED = _collect()
SERVICES = _COLLECTED["services"]

MANIFEST = Manifest(
    name="stock", version="0.1.5", publisher=PUBLISHER, distribution="erpclaw-stock", licence="GPL-3.0-only",
    source=Source(repository="workspace", commit="workspace"), engine=">=0.0.2", after_core_revision="0015",
    depends={}, conflicts=[], owned_tables=[tbl.name for tbl in TABLES],
    contracts={c.name: c.effect for c in _COLLECTED["contracts"]}, calls=[],
    slots={}, voucher_types=_COLLECTED["voucher_types"],
    capabilities=Capabilities(network=[], files=[]), metrics=["stock_on_hand"],
    # landed_costs_of_bill gives the numbers of landed costs that name one bill.
    # Reversed landed costs are left out of numbers.
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in SERVICES],
    plugin_contract="plugin/6", tier="default", series=_COLLECTED["series"],
    areas=_COLLECTED["areas"], tool_areas=_COLLECTED["tool_areas"],
    posting_types=_COLLECTED["posting_types"], rights=_COLLECTED["rights"],
    uses=_COLLECTED["uses"], approval_amounts=_COLLECTED["approval_amounts"],
    documents=_COLLECTED["documents"], export_files=["stock.csv"],
    owed_sources=[OwedSource("stock_goods_received", "payable", item=True),
                  OwedSource("stock_goods_received:reversal", "payable")],
)

PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=_COLLECTED["contracts"], metrics=[STOCK_ON_HAND], services=SERVICES, exports=[ExportFile("stock", "stock.csv", 90, _stock)])
PLUGIN.title, PLUGIN.adds, PLUGIN.sends = "Stock", "Goods in stock: receipts, counts, write-offs and what each item cost.", ""
