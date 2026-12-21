"""Record and close a non-conformance on an inspection or an owner document."""
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import is_enabled
from erpclaw_core.textkey import text_key

from .. import tables as t
from . import APP, RECORDS_ONLY, committed, token
from .inspection import (
    LINK_WORDS, QUARANTINE_WARNING, Source, _kept, _mismatch, _on_hand, _read, _warehouse, completion_tracking,
    find_inspection,
)
from .template import resolve_item

RAISE = "raise_non_conformance"
RESOLVE = "resolve_non_conformance"
CANCEL = "cancel_non_conformance"
NCStatus = Literal["open", "resolved", "cancelled"]
DocumentKind = Literal["purchase_receipt", "stock_receipt", "work_order", "delivery"]
LinkKind = Literal["purchase_receipt", "stock_receipt", "work_order", "delivery", "lot", "serial"]
WORDS = {**LINK_WORDS, "delivery": "Delivery"}
ALL_RETURNED = "all returned, no longer on hand"
DOCUMENT_SERVICES = {"purchase_receipt": "purchases.purchase_receipts", "stock_receipt": "stock.goods_receipts",
            "work_order": "manufacturing.work_order", "delivery": "sales.delivery"}
PIN_FIELDS = ("link_kind", "target_id", "target_number", "source_line_id", "source_line_no",
              "item_id", "item", "warehouse_id", "warehouse", "lot_id", "lot", "serial_id", "serial")


class RaiseNonConformance(Input):
    subject: str = Field(min_length=1, max_length=200)
    details: str = Field(min_length=1, max_length=4000)
    inspection: str | None = Field(default=None, min_length=1, max_length=40)
    link_kind: DocumentKind | None = None
    target: str | None = Field(default=None, min_length=1, max_length=40, description="The owner document's number.")
    line: int | None = Field(default=None, ge=1, description="Line position on the receipt or delivery.")
    item: str | None = Field(default=None, min_length=1, max_length=200)
    warehouse: str | None = Field(default=None, min_length=1, max_length=140)
    lot: str | None = Field(default=None, min_length=1, max_length=140)
    serial: str | None = Field(default=None, min_length=1, max_length=140)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class NonConformanceNumber(Input):
    non_conformance: str = Field(min_length=1, max_length=40, description="The issued NC number.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ListNonConformances(Input):
    status: NCStatus | None = None
    link_kind: LinkKind | None = None
    subject: str | None = Field(default=None, min_length=1, max_length=200)


def find_nc(ctx: Ctx, number: str) -> dict:
    table = t.non_conformance
    number = number.upper()
    query = select(table).where(table.c.company_id == ctx.company_id, table.c.number == number)
    row = ctx.conn.execute(query).mappings().first()
    if row is None:
        raise Refusal(f"There is no non-conformance {number}.", "quality_unknown_nc")
    return dict(row)


def require_open(row: dict) -> None:
    if row["status"] != t.NC_OPEN:
        raise Refusal(f"Non-conformance {row['number']} is {row['status']}; it cannot change.", "quality_nc_closed")


def action_groups(ctx: Ctx, parents: list[str]) -> dict[str, list[tuple[dict, list[dict]]]]:
    groups = {key: [] for key in parents}
    if not groups:
        return groups
    actions = ctx.conn.execute(select(t.action).where(
        t.action.c.company_id == ctx.company_id, t.action.c.non_conformance_id.in_(groups)
    ).order_by(t.action.c.created_at, t.action.c.number)).mappings()
    by_action = {}
    for action in actions:
        row = dict(action)
        resolutions = []
        groups[row["non_conformance_id"]].append((row, resolutions))
        by_action[row["id"]] = resolutions
    if by_action:
        rows = ctx.conn.execute(select(t.resolution).where(
            t.resolution.c.company_id == ctx.company_id, t.resolution.c.action_id.in_(by_action)
        ).order_by(t.resolution.c.position)).mappings()
        for row in rows:
            by_action[row["action_id"]].append(dict(row))
    return groups


def action_status(rows: list[dict]) -> str:
    return "completed" if rows and all(row["status"] == "complete" for row in rows) else "open"


def grouped_read_set(groups: list[tuple[dict, list[dict]]]) -> list[tuple[str, str]]:
    return [(table.name, row["id"]) for action, rows in groups
            for table, records in ((t.action, [action]), (t.resolution, rows)) for row in records]


def action_data(action: dict, rows: list[dict], number: str) -> dict:
    return {"number": action["number"], "non_conformance": number, "kind": action["kind"],
            "status": action_status(rows), "resolutions": [
                {**{key: row[key] for key in ("position", "problem", "who", "status", "resolution")},
                 "due_date": row["due_date"].isoformat(),
                 "completed_date": row["completed_date"].isoformat() if row["completed_date"] else None}
                for row in rows]}


def show_action(shown: Shown, action: dict) -> None:
    shown.line("Action", f"{action['number']} · {action['kind']} · {action['status']}")
    for row in action["resolutions"]:
        description = f"{row['problem']} · {row['who']} · due {row['due_date']} · {row['status']}"
        if row["completed_date"]:
            description += f" on {row['completed_date']} · {row['resolution']}"
        shown.line(f"Resolution {row['position']}", description)


def _document(ctx: Ctx, kind: str, number: str) -> tuple[dict, Source]:
    data = _read(ctx, DOCUMENT_SERVICES[kind], number=number.upper())
    if kind == "stock_receipt":
        receipt, = data["receipts"]
        data = {**receipt, "id": receipt["voucher"], "lines": [
            {**line, "id": line["entry"], "item_id": line["item"], "warehouse_id": line["warehouse"]}
            for line in receipt["lines"]]}
        rows = [("stock_voucher", data["id"]), *(("stock_ledger_entry", line["id"]) for line in data["lines"])]
        state = "reversed" if data["reversed"] else "open"
    else:
        rows = [tuple(row) for row in data["read_set"]]
        state = data.get("state", data.get("status", ""))
    return data, Source(state, {"document": data}, rows, state not in ("reversed", "cancelled"))


def _note_returned(kind: str, data: dict, source: Source) -> None:
    """A receipt stays open when its goods go back, so the pinned line says when all of them are gone."""
    line = source.facts.get("line")
    if line is None or source.state != "open":
        return
    if kind == "purchase_receipt":
        gone = 0 < Decimal(line["accepted"]) <= Decimal(line["returned"])
    else:  # a line of serials has one entry for each unit
        gone = kind == "stock_receipt" and not any(
            _kept(entry) for entry in data["lines"] if entry["line"] == line["line"])
    if gone:
        source.facts["goods_state"] = ALL_RETURNED


def _stock_track(ctx: Ctx, row: dict, source: Source, *, fresh=False) -> None:
    for kind in ("lot", "serial"):
        if not row.get(kind):
            continue
        held = _on_hand(ctx, kind, row["item_id"], row["warehouse_id"], row[kind], pinned=row.get(f"{kind}_id"))
        if fresh:
            if not held.present:
                raise _mismatch(kind, row["warehouse"])
            row.update({f"{kind}_id": held.facts[kind], kind: held.facts["number"]})
        source.facts[kind] = held.facts
        source.rows.extend(held.rows)
        if not held.present:
            source.facts["tracking_state"] = held.state
    if any(row.get(mark) for mark in ("lot", "serial")):
        source.facts.setdefault("tracking_state", "on hand")


def _fresh_work_order(inp: RaiseNonConformance, row: dict, order: dict) -> None:
    if inp.line is not None or row.get("item_id") not in (None, order["item_id"]):
        raise _mismatch("item or line", order["number"])
    row.update({key: order[key] for key in ("item_id", "item", "warehouse_id", "warehouse")})
    marks = {kind: number for kind in ("lot", "serial") if (number := getattr(inp, kind))}
    if not marks:
        return
    part = completion_tracking(order, marks)
    for kind in marks:
        row.update({kind: part[kind], f"{kind}_id": part[f"{kind}_id"]})


def _fresh_document_pin(ctx: Ctx, inp: RaiseNonConformance) -> tuple[dict, Source]:
    if inp.link_kind is None or inp.target is None:
        raise Refusal("Name an inspection or one owner document.", "quality_bad_link")
    kind = inp.link_kind
    data, source = _document(ctx, kind, inp.target)
    row = {"link_kind": kind, "target_id": data["id"], "target_number": data["number"]}
    if inp.item is not None:
        row["item_id"] = resolve_item(ctx, inp.item)["id"]
        source.rows.append(("item", row["item_id"]))
    if kind == "work_order":
        _fresh_work_order(inp, row, data)
        if inp.warehouse and _warehouse(ctx, inp.warehouse)["warehouse"] != row["warehouse_id"]:
            raise _mismatch("warehouse", data["number"])
        if source.present:
            _stock_track(ctx, row, source)
        return row, source

    if inp.line is None and inp.lot is None and inp.serial is None:
        raise Refusal("Name the line, lot or serial the non-conformance is about.", "quality_pin_missing")
    tracking = bool(inp.lot or inp.serial)
    if tracking and (inp.item is None or inp.warehouse is None):
        raise Refusal("Name the item and warehouse for the lot or serial.", "quality_pin_missing")
    wh = _warehouse(ctx, inp.warehouse) if inp.warehouse else None
    candidates = [line for line in data["lines"] if
                  (inp.line is None or line["line"] == inp.line)
                  and (inp.item is None or line["item_id"] == row["item_id"])
                  and (wh is None or line.get("warehouse_id", data.get("warehouse_id")) == wh["warehouse"])]
    if kind == "stock_receipt" and tracking:
        candidates = [line for line in candidates if all(
            not getattr(inp, mark) or (line.get(mark) and
                                       line[mark].casefold() == getattr(inp, mark).casefold())
            for mark in ("lot", "serial"))]
    if not candidates:
        raise _mismatch("line" if inp.line is not None else "item and warehouse", data["number"])
    line = candidates[0]
    warehouse_id = line.get("warehouse_id", data.get("warehouse_id"))
    warehouse = line.get("warehouse", data.get("warehouse"))
    if warehouse_id and kind == "stock_receipt":
        warehouse = _warehouse(ctx, warehouse_id)["name"]
        source.rows.append(("stock_warehouse", warehouse_id))
    item = resolve_item(ctx, line["item_id"])
    source.rows.append(("item", item["id"]))
    row.update(item_id=item["id"], item=item["name"], warehouse_id=warehouse_id, warehouse=warehouse,
               lot=inp.lot, serial=inp.serial)
    if inp.line is not None:
        row.update(source_line_id=line["id"], source_line_no=line["line"])
        source.facts["line"] = line
        _note_returned(kind, data, source)
    if tracking:
        row.update(warehouse_id=wh["warehouse"], warehouse=wh["name"])
        _stock_track(ctx, row, source, fresh=True)
    return row, source


def _current_source(ctx: Ctx, row: dict, *, allow_off: bool) -> Source:
    kind = row["link_kind"]
    source = None
    try:
        if kind in ("lot", "serial"):
            return _on_hand(ctx, kind, row["item_id"], row["warehouse_id"], row[kind], pinned=row[f"{kind}_id"])
        data, source = _document(ctx, kind, row["target_number"])
        if data["id"] != row["target_id"]:
            raise _mismatch(WORDS[kind].lower(), row["target_number"])
        if row.get("source_line_id"):
            line = next((line for line in data["lines"] if line["id"] == row["source_line_id"]), None)
            if line is None:
                raise _mismatch("line", row["target_number"])
            source.facts["line"] = line
            _note_returned(kind, data, source)
        if source.present:
            _stock_track(ctx, row, source)
        return source
    except Refusal as exc:
        if not allow_off or exc.code != "plugin_not_enabled":
            raise
        return Source(str(exc), source.facts if source else {}, source.rows if source else [], False)


def _from_inspection(ctx: Ctx, inp: RaiseNonConformance) -> tuple[dict, Source]:
    if any(getattr(inp, key) is not None for key in ("link_kind", "target", "item", "line", "lot", "serial", "warehouse")):
        raise Refusal("Name either the inspection or the owner document and its pin.", "quality_bad_link")
    inspection = find_inspection(ctx, inp.inspection)
    row = {key: inspection.get(key) for key in PIN_FIELDS}
    row["inspection_id"] = inspection["id"]
    if inspection["link_kind"] == "work_order":
        row.update(source_line_id=None, source_line_no=None)
    if inspection["pin_kind"]:
        kind = inspection["pin_kind"]
        row.update({kind: inspection["pin_number"], f"{kind}_id": inspection["pin_id"]})
    source = _current_source(ctx, row, allow_off=False)
    source.rows.append(("quality_inspection", inspection["id"]))
    source.facts["inspection"] = inspection
    return row, source


def _duplicate(ctx: Ctx, row: dict) -> dict | None:
    table = t.non_conformance
    return ctx.conn.execute(select(table).where(
        table.c.status == t.NC_OPEN, *(table.c[key] == row.get(key) for key in t.OPEN_PIN))).mappings().first()


def _pin_text(row: dict) -> str:
    text = f"{WORDS[row['link_kind']]} {row['target_number']}"
    if row.get("source_line_no") is not None:
        text += f", line {row['source_line_no']}"
    for kind in ("lot", "serial"):
        if row.get(kind) and row["link_kind"] != kind:
            text += f", {kind} {row[kind]}"
    return text


def _open_exists(row: dict) -> Refusal:
    return Refusal(f"Non-conformance {row['number']} is already open for this {_pin_text(row)}. "
                   "Add an action to it, or resolve or cancel it first.", "quality_nc_open_exists")


def _raise_plan(ctx: Ctx, inp: RaiseNonConformance) -> tuple[dict, Source]:
    row, source = _from_inspection(ctx, inp) if inp.inspection else _fresh_document_pin(ctx, inp)
    row.update(company_id=ctx.company_id, subject=inp.subject, details=inp.details,
               status=t.NC_OPEN, raised_state=source.state or None)
    if existing := _duplicate(ctx, row):
        raise _open_exists(existing)
    return row, source


def _offers(ctx: Ctx, row: dict, source: Source) -> list[dict]:
    if not source.present:
        return []
    kind, line = row["link_kind"], source.facts.get("line")
    result = []
    if kind == "purchase_receipt" and line and Decimal(line["accepted"]) > Decimal(line["returned"]):
        result.append({"action": "return_to_supplier", "fields": {
            "receipt": row["target_number"], "lines": [{"line": line["line"], "item": line["item"]}]}})
    if kind == "delivery" and line:
        if line["warehouse_id"] and Decimal(line["uninvoiced"]) > 0 and is_enabled(ctx.conn, "stock"):
            result.append({"action": "record_sales_return", "fields": {"delivery": row["target_number"]}})
        result.extend({"action": "create_credit_note", "fields": {"invoice": invoice}}
                      for invoice in line["credit_invoices"])
    tracked = row.get("lot") or row.get("serial")
    if tracked and source.facts.get("tracking_state", "on hand") == "on hand" and is_enabled(ctx.conn, "warehouse"):
        wh = _warehouse(ctx, row["warehouse_id"])
        item = resolve_item(ctx, row["item_id"])
        result.append({"action": "move_between_bins", "fields": {"warehouse": wh["name"], "item": item["name"]}})
    return result


def _offer_rows(row: dict, offers: list[dict]) -> list[tuple[str, str]]:
    if any(offer["action"] == "move_between_bins" for offer in offers):
        return [("item", row["item_id"]), ("stock_warehouse", row["warehouse_id"])]
    return []


def _show(shown: Shown, row: dict, source: Source, offers: list[dict]) -> None:
    if row.get("number"):
        shown.line("Non-conformance", row["number"])
    if inspection := source.facts.get("inspection"):
        shown.line("Inspection", inspection["number"])
    shown.line("Subject", row["subject"])
    shown.line("Details", row["details"])
    shown.line("Status", row["status"])
    shown.line("Item", row["item"])
    shown.line("Link", _pin_text(row))
    if row.get("warehouse"):
        shown.line("Warehouse", row["warehouse"])
    if source.state:
        shown.line("Linked state", source.state)
    if "goods_state" in source.facts:
        shown.line("Goods", source.facts["goods_state"])
    if "tracking_state" in source.facts:
        shown.line("Tracking state", source.facts["tracking_state"])
    if row["link_kind"] == "purchase_receipt" and (line := source.facts.get("line")):
        shown.line("Rejected on arrival", shown.quantity(line["rejected"]))
        shown.line("Arrival reject reason", line["reason"] or "None recorded")
    for offer in offers:
        action, fields = offer["action"], offer["fields"]
        if action == "move_between_bins":
            words = f"{action} to quarantine in {fields['warehouse']} for {fields['item']}"
            shown.warning(QUARANTINE_WARNING)
        elif action == "create_credit_note":
            words = f"{action} for {fields['invoice']} and {row['item']}"
        else:
            words = f"{action} for {_pin_text(row)}, {row['item']}"
        shown.line("Next card", words)


def preview_raise(ctx: Ctx, inp: RaiseNonConformance) -> Preview:
    row, source = _raise_plan(ctx, inp)
    offers = _offers(ctx, row, source)
    shown = Shown(ctx.currency)
    shown.title("Raise a non-conformance")
    _show(shown, row, source, offers)
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row, source.facts, offers))


def raise_read_set(ctx: Ctx, inp: RaiseNonConformance) -> list[tuple[str, str]]:
    row, source = _raise_plan(ctx, inp)
    return [*source.rows, *_offer_rows(row, _offers(ctx, row, source))]


def commit_raise(ctx: Ctx, inp: RaiseNonConformance, key: str) -> Result:
    row, source = _raise_plan(ctx, inp)
    table = t.non_conformance
    offers = _offers(ctx, row, source)
    with ctx.conn.begin_nested():
        number = next_number(ctx, "NC", ctx.today)
        stored = ctx.conn.execute(dialect.insert_on_conflict_do_nothing(
            ctx, table, index_elements=list(t.OPEN_PIN), index_where=t.OPEN_PIN_WHERE)
            .values(**row, id=new_id(), number=number, created_at=now())
            .returning(table.c.id)).scalar_one_or_none()
        if stored is None:
            raise _open_exists(_duplicate(ctx, row))
    return Result(f"Raised non-conformance {number}. {RECORDS_ONLY}",
                  {"number": number, "status": t.NC_OPEN, "next_cards": offers})


def _close_plan(ctx: Ctx, inp: NonConformanceNumber, status: str):
    row = find_nc(ctx, inp.non_conformance)
    require_open(row)
    actions = action_groups(ctx, [row["id"]])[row["id"]]
    if status == "resolved" and any(action_status(resolutions) == "open" for _, resolutions in actions):
        raise Refusal(f"Non-conformance {row['number']} still has an open action; it cannot be resolved yet.",
                      "quality_action_open")
    source = _current_source(ctx, row, allow_off=True)
    return row, actions, source, _offers(ctx, row, source)


def preview_close(ctx: Ctx, inp: NonConformanceNumber, status: str) -> Preview:
    row, actions, source, offers = _close_plan(ctx, inp, status)
    shown = Shown(ctx.currency)
    shown.title("Resolve the non-conformance" if status == "resolved" else "Cancel the non-conformance")
    _show(shown, row, source, offers)
    for action, resolutions in actions:
        show_action(shown, action_data(action, resolutions, row["number"]))
    shown.line("Changes to", status)
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row, actions, source.facts, offers, ctx.today))


def close_read_set(ctx: Ctx, inp: NonConformanceNumber, status: str) -> list[tuple[str, str]]:
    # Approvals lock the parent here and on its action cards before rechecking and committing either.
    row, actions, source, offers = _close_plan(ctx, inp, status)
    return [(t.non_conformance.name, row["id"]), *grouped_read_set(actions), *source.rows, *_offer_rows(row, offers)]


def commit_close(ctx: Ctx, inp: NonConformanceNumber, key: str, status: str) -> Result:
    row, _, _, offers = _close_plan(ctx, inp, status)
    table = t.non_conformance
    ctx.conn.execute(table.update().where(table.c.company_id == ctx.company_id, table.c.id == row["id"])
                     .values(status=status, closed_by=ctx.actor, closed_date=ctx.today))
    return Result(f"Non-conformance {row['number']} is {status}. {RECORDS_ONLY}",
                  {"number": row["number"], "status": status, "closed_by": ctx.actor,
                   "closed_date": ctx.today.isoformat(), "next_cards": offers})


def _summary(row: dict) -> dict:
    return {key: row[key] for key in ("number", "subject", "status", *PIN_FIELDS)}


def list_non_conformances(ctx: Ctx, inp: ListNonConformances) -> Result:
    table = t.non_conformance
    query = select(table).where(table.c.company_id == ctx.company_id)
    if inp.status:
        query = query.where(table.c.status == inp.status)
    if inp.link_kind:
        query = query.where(table.c.link_kind == inp.link_kind)
    rows = list(ctx.conn.execute(query.order_by(table.c.created_at.desc(), table.c.number.desc())).mappings())
    if inp.subject:
        key = text_key(inp.subject)
        rows = [row for row in rows if key in text_key(row["subject"])]
    groups = action_groups(ctx, [row["id"] for row in rows])
    result = []
    for row in rows:
        actions = groups[row["id"]]
        status = "none" if not actions else (
            "open" if any(action_status(resolutions) == "open" for _, resolutions in actions) else "completed")
        result.append({**_summary(row), "action_status": status})
    text = [f"{row['number']} · {row['subject']} · {row['status']} · {_pin_text(row)} · actions: {row['action_status']}"
            for row in result]
    return Result("\n".join(text) or "No non-conformances match.", {"non_conformances": result})


def get_non_conformance(ctx: Ctx, inp: NonConformanceNumber) -> Result:
    row = find_nc(ctx, inp.non_conformance)
    source = _current_source(ctx, row, allow_off=True)
    if row["inspection_id"]:
        source.facts["inspection"] = ctx.conn.execute(select(t.inspection.c.number).where(
            t.inspection.c.company_id == ctx.company_id, t.inspection.c.id == row["inspection_id"])).mappings().one()
    offers = _offers(ctx, row, source)
    shown = Shown(ctx.currency)
    _show(shown, row, source, offers)
    groups = action_groups(ctx, [row["id"]])[row["id"]]
    actions = [action_data(action, resolutions, row["number"]) for action, resolutions in groups]
    for action in actions:
        show_action(shown, action)
    data = {**_summary(row), "details": row["details"], "raised_state": row["raised_state"],
            "linked_state": source.state or None, "inspection": source.facts.get("inspection", {}).get("number"),
            "closed_by": row["closed_by"], "closed_date": row["closed_date"].isoformat() if row["closed_date"] else None,
            "actions": actions, "next_cards": offers}
    for key in ("goods_state", "tracking_state"):
        if key in source.facts:
            data[key] = source.facts[key]
    if row["link_kind"] == "purchase_receipt" and (line := source.facts.get("line")):
        data.update(rejected=line["rejected"], reason=line["reason"])
    card = shown.card()
    return Result("\n".join([*(f"{label} · {value}" for label, value in card.lines), *card.warnings]), data)


def _close_contract(name: str, status: str, description: str) -> WriteContract:
    return WriteContract(
        name, APP, "write", description, NonConformanceNumber,
        preview=lambda ctx, inp: preview_close(ctx, inp, status),
        commit=lambda ctx, inp, key: commit_close(ctx, inp, key, status),
        read_set=lambda ctx, inp: close_read_set(ctx, inp, status),
        find_by_operation_key=lambda ctx, key: committed(ctx, key, name), moves_money=False, amounts=(),
        policy_class="ask", no_date_reason={"en": "Closing a non-conformance posts nothing."})


CONTRACTS = [
    WriteContract(RAISE, APP, "write", "Raise a non-conformance on an inspection or an owner document.",
                  RaiseNonConformance, preview=preview_raise, commit=commit_raise, read_set=raise_read_set,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, RAISE), moves_money=False, amounts=(),
                  policy_class="ask", no_date_reason={"en": "Raising a non-conformance posts nothing."}),
    _close_contract(RESOLVE, "resolved", "Resolve an open non-conformance when all its actions are complete."),
    _close_contract(CANCEL, "cancelled", "Cancel an open non-conformance and freeze its actions."),
    Contract("list_non_conformances", APP, "read", "List non-conformances by status, link or subject.",
             ListNonConformances, run=list_non_conformances),
    Contract("get_non_conformance", APP, "read", "Read a non-conformance with its pin, actions and resolutions.",
             NonConformanceNumber, run=get_non_conformance),
]
