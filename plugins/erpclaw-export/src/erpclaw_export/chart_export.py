"""One read: the chart as CSV text, byte for byte the export's chart file.

It writes no file and needs the view right only, like listing the chart.
"""
from __future__ import annotations

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Result

from .areas import CHART_HEADER, _chart, csv_text


class ExportChartInput(Input):
    pass


def _counted(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def run_export_chart(ctx: Ctx, inp: ExportChartInput) -> Result:
    header, rows = _chart(ctx, ctx.today, ctx.today)
    text = csv_text(header, rows)
    count = len(rows)
    return Result(f"The chart has {_counted(count, 'account')}; the CSV follows.",
                  {"header": list(header), "csv": text, "count": count})


EXPORT_CHART = Contract(
    "export_chart", "export", "read",
    "Send the chart of accounts as CSV text, with the header number, name, root, role, group, parent, frozen.",
    ExportChartInput, run=run_export_chart, amounts=())
