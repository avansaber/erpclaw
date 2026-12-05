"""The count sheet document on the documents hub.

One declared document, kind ``count_sheet`` on the count-plan series:
the plan's lines with their frozen books figures and an empty counted
column, so the person counts each line and writes the figure. No money
in the table. The hub's page route serves its PDF by the plan number.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.documents import DocumentModel
from erpclaw_core.money import fmt_qty

from .count_plans import COUNT_PLAN_UNKNOWN, find_count_plan

KIND = "count_sheet"
SERIES = "CP"
MODEL = "count_sheet_model"
TEMPLATE = "count-sheet-pdf/1"
FILE_WORD = "Count-Sheet"
DOCUMENT_UNKNOWN = "document_unknown"

DECLARES = {"documents": [DocumentDecl(kind=KIND, series=SERIES, model=MODEL)]}

CONTRACTS: list = []

COLUMNS = [
    {"key": "item", "title": "Item", "width": 4, "align": "left"},
    {"key": "lot", "title": "Lot", "width": 3, "align": "left"},
    {"key": "unit", "title": "Unit", "width": 1, "align": "left"},
    {"key": "books", "title": "Books", "width": 2, "align": "right"},
    {"key": "counted", "title": "Counted", "width": 2, "align": "right"},
]


class CountSheetIn(ServiceModel):
    number: str


def count_sheet(ctx: Ctx, inp: CountSheetIn) -> dict:
    """The hub's document model for one count plan, by its number."""
    try:
        found = find_count_plan(ctx, inp.number)
    except Refusal as exc:
        if exc.code != COUNT_PLAN_UNKNOWN:
            raise
        raise Refusal(f"{ctx.company_name} has no count sheet numbered {inp.number}.",
                      DOCUMENT_UNKNOWN) from None
    rows = [{"item": line["item"]["name"], "lot": line["lot"]["number"] if line["lot"] is not None else "",
             "unit": line["item"]["unit"], "books": fmt_qty(line["expected_qty"]), "counted": ""}
            for line in found.lines]
    return {"kind": KIND, "template": TEMPLATE, "title": "Count sheet", "number": found.plan["number"],
            "date": found.plan["plan_date"].isoformat(), "currency": ctx.currency, "file_word": FILE_WORD, "parties": [],
            "references": [found.warehouse["name"], "Count each line and write the figure."],
            "currency_line": False,
            "table": {"columns": [dict(column) for column in COLUMNS], "rows": rows}, "closing": False}


COUNT_SHEET_MODEL = Service(MODEL, "read", CountSheetIn, DocumentModel, count_sheet)
SERVICES = [COUNT_SHEET_MODEL]
