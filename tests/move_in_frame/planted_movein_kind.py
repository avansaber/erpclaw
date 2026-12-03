"""A planted file kind that uses the move-in frame the way a real kind does.

It mirrors the customers import: the held file, the parse, the map, the
dedup, the typed rows, the card and the batch record. It stores no party;
each batch row keeps the old id and the name, which is what the status read
shows.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Shown

from erpclaw_move_in import batches, card, column_map, csv_file
from erpclaw_move_in.column_map import INTEGER, TEXT, FieldSpec, Vocabulary
from erpclaw_move_in.held import held_file

KIND = "customers"
SOURCE = "spreadsheet"

VOCABULARY = Vocabulary(KIND, {
    "customer": FieldSpec(True, TEXT, length=200, label="the customer name"),
    "email": FieldSpec(False, TEXT, length=200, label="the email"),
    "city": FieldSpec(False, TEXT, length=100, label="the city"),
    "payment_days": FieldSpec(False, INTEGER),
    "old_id": FieldSpec(False, TEXT, length=200, label="the old id"),
})

__all__ = ["KIND", "SOURCE", "VOCABULARY", "plan", "preview_lines", "commit"]


def plan(ctx: Ctx, name: str, column_map_sent: dict[str, str]) -> dict:
    """The held file, the parse, the map, the dedup, then the typed rows."""
    held = held_file(ctx, name)
    parsed = csv_file.parse(held.data)
    mapping = column_map.check_map(VOCABULARY, parsed.header, column_map_sent)
    batches.check_new_file(ctx, held)
    values = []
    for row in parsed.rows:
        values.append(column_map.parse_row(
            VOCABULARY, parsed.header, mapping, row.number, row.cells, ctx=ctx, date_format=None))
    return {"held": held, "parsed": parsed, "map": mapping, "values": values}


def preview_lines(ctx: Ctx, planned: dict) -> Shown:
    """The card of a planned file: the frame's lines, the rows, no posting."""
    sh = Shown(ctx.currency)
    parsed = planned["parsed"]
    shown = {row.number: value for row, value in zip(parsed.rows, planned["values"])}

    def _render(row) -> str:
        value = shown[row.number]
        parts = [value["customer"]]
        if value.get("email"):
            parts.append(value["email"])
        if value.get("city"):
            parts.append(value["city"])
        if value.get("old_id"):
            parts.append(f"old id {value['old_id']}")
        return ", ".join(parts)

    card.head(sh, file=planned["held"].name, kind=KIND, source=SOURCE,
              column_map=planned["map"], header=list(parsed.header), count=len(parsed.rows))
    card.rows(sh, list(parsed.rows), _render)
    card.nothing_posted(sh)
    sh.title("Import customers")
    return sh


def commit(ctx: Ctx, planned: dict) -> int:
    """The batch record of a planned file, after its own writes."""
    from erpclaw_core.ledger import lock_chain

    lock_chain(ctx)
    rows = []
    for row, value in zip(planned["parsed"].rows, planned["values"]):
        if not value["customer"]:
            raise Refusal(f"Row {row.number}: the customer name is empty.", "import_row", field="file")
        rows.append({"row_no": row.number, "old_ref": value.get("old_id"),
                     "local_kind": "customer", "label": value["customer"]})
    return batches.record(ctx, KIND, planned["held"], SOURCE, planned["map"], rows)
