"""Record checks against one pinned source, and judge them on a separate card."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import attachments
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service, is_enabled
from erpclaw_core.textkey import text_key

from .. import tables as t
from . import APP, ATTACHMENT_TYPE, RECORDS_ONLY, committed, token
from .template import Check, check_lines, checks_data, newest_template, resolve_item, template_lines

RECORD = "record_inspection"
VERDICT = "record_verdict"
QUARANTINE_WARNING = ("A quarantine bin is a place, not a hold. A pick list never takes goods from it, "
                      "but the free figure still counts them as free stock.")
LINK_WORDS = {"purchase_receipt": "Purchase receipt", "stock_receipt": "Stock receipt",
              "lot": "Lot", "serial": "Serial", "work_order": "Work order"}
SHOWN_MARKS = 20
ALL_RETURNED = "all returned, no longer on hand"
CheckResult = Literal["pass", "fail"]
LinkKind = Literal["purchase_receipt", "stock_receipt", "lot", "serial", "work_order"]


class InspectionNumber(Input):
    inspection: str = Field(min_length=1, max_length=40, description="The inspection's issued QI number.")


class InspectedCheck(Check):
    result: CheckResult


class RecordInspection(Input):
    item: str = Field(min_length=1, max_length=200, description="The item's name or ID.")
    template: str | None = Field(default=None, min_length=1, max_length=160)
    results: list[CheckResult] | None = Field(default=None, description="One result per named template check, in order.")
    lines: list[InspectedCheck] | None = Field(default=None, description="The checks when no template is named.")
    purchase_receipt: str | None = Field(default=None, min_length=1, max_length=40)
    stock_receipt: str | None = Field(default=None, min_length=1, max_length=40)
    line: int | None = Field(default=None, ge=1, description="The numbered line of the named receipt.")
    lot: str | None = Field(default=None, min_length=1, max_length=60)
    serial: str | None = Field(default=None, min_length=1, max_length=60)
    warehouse: str | None = Field(default=None, min_length=1, max_length=140,
                                  description="The warehouse, required with a lot or serial link.")
    work_order: str | None = Field(default=None, min_length=1, max_length=40)
    finished_lot: str | None = Field(default=None, min_length=1, max_length=60)
    finished_serial: str | None = Field(default=None, min_length=1, max_length=60)

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class RecordVerdict(InspectionNumber):
    verdict: Literal["accept", "reject"]
    note: str | None = Field(default=None, max_length=1000, description="The owner's note, required for rejection.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class ListInspections(Input):
    state: Literal["awaiting verdict", "verdicted", "verdict recorded"] | None = None
    item: str | None = Field(default=None, min_length=1, max_length=200)
    link_kind: LinkKind | None = None


@dataclass
class Source:
    state: str
    facts: dict
    rows: list[tuple[str, str]] = field(default_factory=list)
    present: bool = True


def _read(ctx: Ctx, service: str, **args) -> dict:
    try:
        return call_service(ctx, APP, service, args)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        app = service.partition(".")[0]
        raise Refusal(f"The {app} app is not enabled in these books.", exc.code, plugin=app) from None


def _bad_link() -> Refusal:
    return Refusal("Name exactly one link: a purchase receipt line, a stock receipt line, a lot, a serial, "
                   "or a finished lot.", "quality_bad_link")


def _mismatch(what: str, target: str) -> Refusal:
    return Refusal(f"The {what} named is not part of {target}.", "quality_pin_mismatch")


def _required_link(inp: RecordInspection) -> str:
    kinds = [kind for kind in LINK_WORDS if getattr(inp, kind) is not None]
    if len(kinds) != 1:
        raise _bad_link()
    kind = kinds[0]
    if (kind in ("purchase_receipt", "stock_receipt")) != (inp.line is not None):
        raise _bad_link()
    finished = sum(mark is not None for mark in (inp.finished_lot, inp.finished_serial))
    if finished != int(kind == "work_order"):
        raise _bad_link()
    if kind in ("lot", "serial") and inp.warehouse is None:
        raise _bad_link()
    return kind


def _warehouse(ctx: Ctx, said: str) -> dict:
    choices = _read(ctx, "stock.list_warehouses")["warehouses"]
    for row in choices:
        if said in (row["warehouse"], row["name"]):
            return row
    matches = [row for row in choices if text_key(row["name"]) == text_key(said)]
    if len(matches) == 1:
        return matches[0]
    raise Refusal(f"There is no warehouse called {said}.", "warehouse_unknown",
                  field="warehouse", options=[row["name"] for row in choices])


def _receipt(ctx: Ctx, kind: str, number: str, line_no: int, item: str,
             pinned: str | None = None) -> tuple[dict, dict, Source]:
    if kind == "purchase_receipt":
        header = _read(ctx, "purchases.purchase_receipts", number=number)
        target_id, state, line_id, item_key = header["id"], header["status"], "id", "item_id"
        rows = [tuple(row) for row in header["read_set"]]
    else:
        header, = _read(ctx, "stock.goods_receipts", number=number)["receipts"]
        target_id, line_id, item_key = header["voucher"], "entry", "item"
        state = "reversed" if header["reversed"] else "open"
        rows = [("stock_voucher", target_id)]
    # A receipt of serials has one entry for each unit, all under the same line number.
    entries = [row for row in header["lines"] if row["line"] == line_no]
    line = entries[0] if entries else None
    if line is None or line[item_key] != item or (pinned is not None and pinned != line[line_id]):
        raise _mismatch("receipt line", number)
    if kind == "stock_receipt":
        wh = _warehouse(ctx, line["warehouse"])
        header = {**header, "warehouse_id": wh["warehouse"], "warehouse": wh["name"]}
        rows.extend([*(("stock_ledger_entry", row["entry"]) for row in entries),
                     ("stock_warehouse", wh["warehouse"])])
    active = state == "open"
    if kind == "stock_receipt":
        went_back = not any(_kept(row) for row in entries)
        active = active and not went_back
    else:
        went_back = 0 < Decimal(line["accepted"]) <= Decimal(line["returned"])
    facts = {"receipt": header, "line": line, "entries": entries}
    if state == "open" and went_back:
        facts["goods_state"] = ALL_RETURNED
    pin = {"target_id": target_id, "target_number": header["number"], "source_line_id": line[line_id],
           "source_line_no": line["line"], "warehouse_id": header["warehouse_id"], "warehouse": header["warehouse"]}
    return pin, line, Source(state, facts, rows, active)


def _kept(entry: dict) -> bool:
    return Decimal(entry["qty"]) > Decimal(entry["returned"])


def _on_hand(ctx: Ctx, kind: str, item: str, warehouse: str, number: str, *, pinned=None) -> Source:
    name = f"{kind}s"
    found = _read(ctx, f"stock.{name}_on_hand", item=item, warehouse=warehouse)[name]
    row = next((row for row in found if row["number"].casefold() == number.casefold()
                and (pinned is None or row[kind] == pinned)), None)
    rows = [("stock_warehouse", warehouse)]
    if row or pinned:
        rows.append((f"stock_{kind}", row[kind] if row else pinned))
    state = "on hand" if row else "no longer on hand"
    return Source(state, row or {}, rows, row is not None)


def _line_on_hand(ctx: Ctx, tracking: str, item: str, warehouse: str, source: Source) -> None:
    """Which of the line's lots or serials, not returned against the line, are still on hand."""
    name = f"{tracking}s"
    found = _read(ctx, f"stock.{name}_on_hand", item=item, warehouse=warehouse)[name]
    by_number = {row["number"].casefold(): row for row in found}
    entries = source.facts["entries"]
    held = [by_number[entry[tracking].casefold()] for entry in entries
            if _kept(entry) and entry[tracking].casefold() in by_number]
    if len(held) == len(entries):
        state = "on hand"
    else:
        state = f"{len(held)} of {len(entries)} on hand" if held else "no longer on hand"
    source.facts.update(tracking_state=state, held=held)
    source.rows.append(("stock_warehouse", warehouse))
    source.rows.extend((f"stock_{tracking}", row[tracking]) for row in held)
    source.present = bool(held)


def completion_tracking(order: dict, marks: dict[str, str], *, pinned: str | None = None) -> dict:
    number = order["number"]
    completions = [part for part in order["completions"]
                   if (pinned is None or pinned == part["id"])
                   and all(part[kind] and part[kind].casefold() == mark.casefold() for kind, mark in marks.items())]
    if not completions:
        raise _mismatch(f"finished {' and '.join(marks)}", number)
    part = completions[-1]
    for kind, mark in marks.items():
        if part[f"{kind}_id"] is None:
            raise Refusal(f"Work order {number} has no stored tracking ID for finished {kind} {mark}.",
                          "quality_tracking_unavailable")
    return part


def _completion(ctx: Ctx, number: str, item: str, kind: str, mark: str, *, pinned=None) -> tuple[dict, dict]:
    order = _read(ctx, "manufacturing.work_order", number=number)
    if order["item_id"] != item:
        raise _mismatch(f"finished {kind}", number)
    return order, completion_tracking(order, {kind: mark}, pinned=pinned)


def _order_source(ctx: Ctx, order: dict, part: dict, kind: str) -> Source:
    facts = {"order": order}
    rows = [tuple(row) for row in order["read_set"]]
    if order["state"] == "cancelled":
        return Source(order["state"], facts, rows, False)
    held = _on_hand(ctx, kind, order["item_id"], order["warehouse_id"], part[kind], pinned=part[f"{kind}_id"])
    return Source(order["state"], {**facts, "tracking_state": held.state, "held": held.facts},
                  [*rows, *held.rows], held.present)


def _record_link(ctx: Ctx, inp: RecordInspection, item_id: str) -> tuple[dict, Source]:
    kind = _required_link(inp)
    number = getattr(inp, kind)
    if kind in ("purchase_receipt", "stock_receipt"):
        pin, _, source = _receipt(ctx, kind, number.upper(), inp.line, item_id)
    elif kind == "work_order":
        mark_kind = "lot" if inp.finished_lot else "serial"
        mark = inp.finished_lot or inp.finished_serial
        order, part = _completion(ctx, number.upper(), item_id, mark_kind, mark)
        pin = {"target_id": order["id"], "target_number": order["number"], "source_line_id": part["id"],
               "source_line_no": part["completion"], "warehouse_id": order["warehouse_id"],
               "warehouse": order["warehouse"], "pin_kind": mark_kind, "pin_id": part[f"{mark_kind}_id"],
               "pin_number": part[mark_kind]}
        source = Source(order["state"], order, [tuple(row) for row in order["read_set"]])
    else:
        wh = _warehouse(ctx, inp.warehouse)
        source = _on_hand(ctx, kind, item_id, wh["warehouse"], number)
        if not source.present:
            raise _mismatch(kind, wh["name"])
        mark = source.facts
        pin = {"target_id": mark[kind], "target_number": mark["number"], "warehouse_id": wh["warehouse"],
               "warehouse": wh["name"], "pin_kind": kind, "pin_id": mark[kind], "pin_number": mark["number"]}
    if inp.warehouse and kind not in ("lot", "serial"):
        warehouse = _warehouse(ctx, inp.warehouse)
        if pin["warehouse_id"] not in (None, warehouse["warehouse"]):
            raise _mismatch("warehouse", pin["target_number"])
        pin.update(warehouse_id=warehouse["warehouse"], warehouse=warehouse["name"])
        source.rows.append(("stock_warehouse", warehouse["warehouse"]))
    return {"link_kind": kind, **pin}, source


def _current_source(ctx: Ctx, inspection: dict) -> Source:
    kind, number, item = (inspection[key] for key in ("link_kind", "target_number", "item_id"))
    if kind in ("purchase_receipt", "stock_receipt"):
        pin, line, source = _receipt(ctx, kind, number, inspection["source_line_no"], item,
                                     pinned=inspection["source_line_id"])
        if pin["target_id"] != inspection["target_id"]:
            raise _mismatch("receipt line", number)
        if kind == "stock_receipt" and source.present:
            tracking = "serial" if line.get("serial") else "lot"
            if line.get(tracking):
                _line_on_hand(ctx, tracking, item, pin["warehouse_id"], source)
            else:
                stock = _read(ctx, "stock.stock_on_hand", item=item, warehouse=pin["warehouse_id"])
                warehouse, = stock["warehouses"]
                source.facts["warehouse_on_hand"] = warehouse["qty"]
                source.rows.extend(tuple(row) for row in stock["read_set"])
                source.present = Decimal(warehouse["qty"]) > 0
        return source
    if kind == "work_order":
        tracking = inspection["pin_kind"]
        order, part = _completion(ctx, number, item, tracking, inspection["pin_number"],
                                  pinned=inspection["source_line_id"])
        if order["id"] != inspection["target_id"] or part[f"{tracking}_id"] != inspection["pin_id"]:
            raise _mismatch(f"finished {tracking}", number)
        return _order_source(ctx, order, part, tracking)
    return _on_hand(ctx, kind, item, inspection["warehouse_id"], number, pinned=inspection["pin_id"])


def find_inspection(ctx: Ctx, number: str) -> dict:
    issued = number.upper()
    row = ctx.conn.execute(select(t.inspection).where(t.inspection.c.company_id == ctx.company_id,
                                                      t.inspection.c.number == issued)).mappings().first()
    if row is None:
        raise Refusal(f"There is no inspection {issued}.", "quality_unknown_inspection", inspection=issued)
    return dict(row)


def _lines(ctx: Ctx, inspection_id: str) -> list[dict]:
    line = t.inspection_line
    return [dict(row) for row in ctx.conn.execute(select(line).where(
        line.c.company_id == ctx.company_id, line.c.inspection_id == inspection_id).order_by(line.c.line_no)).mappings()]


def _check_results(ctx: Ctx, inp: RecordInspection, item: dict) -> tuple[str | None, list, list[tuple[str, str]]]:
    if inp.template is None:
        if inp.results is not None:
            raise Refusal("Give a result on each named check.", "quality_bad_results")
        return None, check_lines(inp.lines or []), []
    template = newest_template(ctx, item, inp.template)
    rows = template_lines(ctx, template["id"])
    if inp.lines is not None or inp.results is None or len(rows) != len(inp.results):
        raise Refusal("Give one result for each check of the template.", "quality_bad_results")
    lines = [{**line, "result": result} for line, result in zip(checks_data(rows), inp.results, strict=True)]
    return template["id"], lines, [("quality_template", template["id"]),
                                   *(("quality_template_line", row["id"]) for row in rows)]


def _record_plan(ctx: Ctx, inp: RecordInspection) -> tuple[dict, list[dict], Source, list[tuple[str, str]]]:
    item = resolve_item(ctx, inp.item)
    pin, source = _record_link(ctx, inp, item["id"])
    template, lines, rows = _check_results(ctx, inp, item)
    inspection = {"item_id": item["id"], "item": item["name"], "recorded_date": ctx.today,
                  "template_id": template, "state": t.AWAITING, **pin}
    return inspection, lines, source, [("item", item["id"]), *rows, *source.rows]


def _show_link(shown: Shown, row: dict, source: Source) -> None:
    target = row["target_number"]
    if row.get("source_line_no") is not None:
        label = "completion" if row["link_kind"] == "work_order" else "line"
        target = f"{target}, {label} {row['source_line_no']}"
    shown.line(LINK_WORDS[row["link_kind"]], target)
    if row.get("warehouse"):
        shown.line("Warehouse", row["warehouse"])
    if row.get("pin_kind") and row["link_kind"] == "work_order":
        shown.line(row["pin_kind"].capitalize(), row["pin_number"])
    if row["link_kind"] == "stock_receipt":
        for mark in ("lot", "serial"):
            marks = list(dict.fromkeys(entry[mark] for entry in source.facts.get("entries", []) if entry.get(mark)))
            if len(marks) == 1:
                shown.line(mark.capitalize(), marks[0])
            elif marks:
                shown.line(f"{mark.capitalize()}s", _listed(marks))
    shown.line("Linked state", source.state)
    if "goods_state" in source.facts:
        shown.line("Goods", source.facts["goods_state"])
    if "tracking_state" in source.facts:
        shown.line("Tracking state", source.facts["tracking_state"])


def _listed(marks: list[str]) -> str:
    """How many there are and their numbers, the first twenty of a long line."""
    words = ", ".join(marks[:SHOWN_MARKS])
    if len(marks) > SHOWN_MARKS:
        words += f" and {len(marks) - SHOWN_MARKS} more"
    return f"{len(marks)}: {words}"


def _show_checks(shown: Shown, lines: list[dict]) -> None:
    for line in lines:
        shown.line(line["check"], f"{line['specification']} ({line['result']})")


def preview_record(ctx: Ctx, inp: RecordInspection) -> Preview:
    row, lines, source, _ = _record_plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Record a quality inspection")
    shown.line("Item", row["item"])
    shown.line("Recorded date", row["recorded_date"].isoformat())
    _show_link(shown, row, source)
    _show_checks(shown, lines)
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row, lines, source.facts))


def read_set_record(ctx: Ctx, inp: RecordInspection) -> list[tuple[str, str]]:
    return _record_plan(ctx, inp)[3]


def commit_record(ctx: Ctx, inp: RecordInspection, key: str) -> Result:
    row, lines, _, _ = _record_plan(ctx, inp)
    inspection_id, number = new_id(), next_number(ctx, "QI", ctx.today)
    ctx.conn.execute(t.inspection.insert().values(
        **row, id=inspection_id, company_id=ctx.company_id, number=number, created_at=now()))
    ctx.conn.execute(t.inspection_line.insert(), [
        {"id": new_id(), "company_id": ctx.company_id, "inspection_id": inspection_id, "line_no": pos,
         "check_text": line["check"], "specification": line["specification"], "result": line["result"]}
        for pos, line in enumerate(lines, 1)
    ])
    return Result(f"Recorded inspection {number} for {row['item']}. It is awaiting a verdict.",
                  {"number": number, "item": row["item"], "state": t.AWAITING})


def _already_verdicted(row: dict) -> Refusal:
    return Refusal(f"Inspection {row['number']} already has a verdict: {row['verdict']}.",
                   "quality_already_verdicted", inspection=row["number"], verdict=row["verdict"])


def _offer(ctx: Ctx, row: dict, source: Source, verdict: str) -> tuple[str | None, dict | None]:
    if verdict != "reject" or not source.present:
        return None, None
    if row["link_kind"] == "purchase_receipt":
        line = source.facts["line"]
        if Decimal(line["accepted"]) > Decimal(line["returned"]):
            return "return_to_supplier", {"receipt": row["target_number"],
                                          "lines": [{"line": row["source_line_no"], "item": line["item"]}]}
    elif row["warehouse_id"] and is_enabled(ctx.conn, "warehouse"):
        warehouse = _warehouse(ctx, row["warehouse_id"])
        item = resolve_item(ctx, row["item_id"])
        return "move_between_bins", {"warehouse": warehouse["name"], "item": item["name"]}
    return None, None


def _verdict_plan(ctx: Ctx, inp: RecordVerdict) -> tuple[dict, list[dict], Source]:
    row = find_inspection(ctx, inp.inspection)
    if row["state"] != t.AWAITING:
        raise _already_verdicted(row)
    if inp.verdict == "reject" and not inp.note:
        raise Refusal("Add a note explaining the rejection.", "quality_reject_note_required", field="note")
    return row, _lines(ctx, row["id"]), _current_source(ctx, row)


def preview_verdict(ctx: Ctx, inp: RecordVerdict) -> Preview:
    row, lines, source = _verdict_plan(ctx, inp)
    action, fields = _offer(ctx, row, source, inp.verdict)
    shown = Shown(ctx.currency)
    shown.title("Record an inspection verdict")
    shown.line("Inspection", row["number"])
    shown.line("Item", row["item"])
    _show_link(shown, row, source)
    _show_checks(shown, [{**line, "check": line["check_text"]} for line in lines])
    shown.line("Verdict", inp.verdict.capitalize())
    if inp.note:
        shown.line("Note", inp.note)
    if inp.verdict == "reject" and row["link_kind"] == "purchase_receipt":
        line = source.facts["line"]
        shown.line("Rejected on arrival", shown.quantity(line["rejected"]))
        shown.line("Arrival reject reason", line["reason"] or "None recorded")
    if action == "return_to_supplier":
        line = fields["lines"][0]
        shown.line("Next card", f"return_to_supplier for {fields['receipt']}, line {line['line']}, {line['item']}")
    elif action == "move_between_bins":
        shown.line("Next card", f"move_between_bins to quarantine in {fields['warehouse']} for {fields['item']}")
        shown.warning(QUARANTINE_WARNING)
    shown.book(RECORDS_ONLY)
    return Preview(shown.card(), token(row, lines, source.state, source.facts, action, fields))


def read_set_verdict(ctx: Ctx, inp: RecordVerdict) -> list[tuple[str, str]]:
    row, lines, source = _verdict_plan(ctx, inp)
    rows = [("quality_inspection", row["id"]), *(("quality_inspection_line", line["id"]) for line in lines),
            *source.rows]
    if _offer(ctx, row, source, inp.verdict)[0] == "move_between_bins":
        rows.append(("item", row["item_id"]))
    return rows


def commit_verdict(ctx: Ctx, inp: RecordVerdict, key: str) -> Result:
    row, _, source = _verdict_plan(ctx, inp)
    action, fields = _offer(ctx, row, source, inp.verdict)
    out = ctx.conn.execute(t.inspection.update().where(
        t.inspection.c.company_id == ctx.company_id, t.inspection.c.id == row["id"],
        t.inspection.c.state == t.AWAITING).values(
        state=t.VERDICTED, verdict=inp.verdict, note=inp.note or None, verdict_actor=ctx.actor))
    if out.rowcount != 1:
        raise _already_verdicted(find_inspection(ctx, row["number"]))
    return Result(f"Recorded verdict {inp.verdict} on inspection {row['number']}. {RECORDS_ONLY}",
                  {"number": row["number"], "state": t.VERDICTED, "verdict": inp.verdict,
                   "note": inp.note or None, "next_action": action, "next_fields": fields})


def _summary(row: dict) -> dict:
    return {key: row[key] for key in ("number", "item", "link_kind", "target_number", "state")}


def list_inspections(ctx: Ctx, inp: ListInspections) -> Result:
    table = t.inspection
    query = select(table).where(table.c.company_id == ctx.company_id).order_by(
        table.c.created_at.desc(), table.c.number.desc())
    if inp.state is not None:
        query = query.where(table.c.state == (t.AWAITING if inp.state == t.AWAITING else t.VERDICTED))
    if inp.item is not None:
        query = query.where(table.c.item_id == resolve_item(ctx, inp.item)["id"])
    if inp.link_kind is not None:
        query = query.where(table.c.link_kind == inp.link_kind)
    if inp.state is None and inp.item is None and inp.link_kind is None:
        query = query.limit(50)
    data = [_summary(dict(row)) for row in ctx.conn.execute(query).mappings()]
    text = [f"{row['number']} · {row['item']} · {LINK_WORDS[row['link_kind']]} {row['target_number']} · {row['state']}"
            for row in data]
    return Result("\n".join(text) or "No inspections match.", {"inspections": data})


def certificates_data(ctx: Ctx, inspection_id: str) -> list[dict]:
    files = attachments.files_for(ctx, ATTACHMENT_TYPE, inspection_id)
    return [{"name": file["name"], "added_by": file["added_by"], "created_at": file["created_at"].isoformat()}
            for file in files]


def get_inspection(ctx: Ctx, inp: InspectionNumber) -> Result:
    row = find_inspection(ctx, inp.inspection)
    try:
        source = _current_source(ctx, row)
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        source = Source(str(exc), {}, [], False)  # the stored record still reads with the source app off
    lines = [{"check": line["check_text"], "specification": line["specification"], "result": line["result"]}
             for line in _lines(ctx, row["id"])]
    certificates = certificates_data(ctx, row["id"])
    data = {**_summary(row), **{key: row[key] for key in (
        "item_id", "warehouse", "warehouse_id", "target_id", "source_line_id", "source_line_no",
        "pin_id", "pin_kind", "pin_number", "template_id", "verdict", "note", "verdict_actor")},
        "recorded_date": row["recorded_date"].isoformat(), "lines": lines, "linked_state": source.state,
        "certificates": certificates}
    shown = Shown(ctx.currency)
    shown.line("Inspection", f"{row['number']} for {row['item']}")
    shown.line("State", row["state"])
    _show_link(shown, row, source)
    for key in ("goods_state", "tracking_state"):
        if key in source.facts:
            data[key] = source.facts[key]
    if row["link_kind"] == "purchase_receipt" and (line := source.facts.get("line")):
        for key in ("received", "rejected", "accepted", "returned", "reason"):
            data[key] = line[key]
        shown.line("Rejected on arrival", shown.quantity(line["rejected"]))
        shown.line("Arrival reject reason", line["reason"] or "None recorded")
    _show_checks(shown, lines)
    if row["verdict"]:
        shown.line("Verdict", row["verdict"])
    if row["note"]:
        shown.line("Note", row["note"])
    for attachment in certificates:
        shown.line("Certificate", attachment["name"])
    return Result("\n".join(f"{label} · {value}" for label, value in shown.card().lines), data)


CONTRACTS = [
    WriteContract(RECORD, APP, "write", "Record today's checks against one receipt line, lot, serial or work order completion.",
                  RecordInspection, preview=preview_record, commit=commit_record, read_set=read_set_record,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, RECORD),
                  moves_money=False, amounts=(), policy_class="ask",
                  no_date_reason={"en": "The inspection uses today's date and posts nothing to the books."}),
    WriteContract(VERDICT, APP, "write", "Accept or reject an inspection. Rejection needs the owner's note.",
                  RecordVerdict, preview=preview_verdict, commit=commit_verdict, read_set=read_set_verdict,
                  find_by_operation_key=lambda ctx, key: committed(ctx, key, VERDICT),
                  moves_money=False, amounts=(), policy_class="ask",
                  no_date_reason={"en": "Recording a verdict posts nothing to the books."}),
    Contract("list_inspections", APP, "read", "List the newest inspections, with optional item, link and state filters.",
             ListInspections, run=list_inspections),
    Contract("get_inspection", APP, "read", "Read an inspection, its checks, verdict, certificates and linked state.",
             InspectionNumber, run=get_inspection),
]
