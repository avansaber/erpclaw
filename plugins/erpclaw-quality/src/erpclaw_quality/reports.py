"""The inspections still waiting for a verdict today."""
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result
from erpclaw_core.declarations import Report

from .contracts.inspection import LINK_WORDS
from .contracts.non_conformance import _pin_text, _summary, action_groups, action_status
from .tables import AWAITING, NC_OPEN, inspection, non_conformance

NAME = "quality_open_inspections"
TITLE = "Inspections with no verdict yet"


def open_inspections(ctx: Ctx, inp) -> Result:
    if getattr(inp, "period", None) is not None:
        raise Refusal("This report shows inspections as they stand today.", "report_date_unsupported", field="period")
    if inp.as_of is not None and inp.as_of < ctx.today:
        raise Refusal("This report shows inspections as they stand today.", "report_date_unsupported", field="as_of")
    query = select(inspection).where(inspection.c.company_id == ctx.company_id, inspection.c.state == AWAITING)
    rows = ctx.conn.execute(query.order_by(inspection.c.recorded_date, inspection.c.number)).mappings()
    data = [{"number": row["number"], "item": row["item"], "link_kind": row["link_kind"],
             "target_number": row["target_number"], "recorded_date": row["recorded_date"].isoformat(),
             "age_days": (ctx.today - row["recorded_date"]).days} for row in rows]
    text = [TITLE]
    text.extend(f"{row['number']} · {row['item']} · {LINK_WORDS[row['link_kind']]} {row['target_number']} · "
                f"{row['recorded_date']} · {row['age_days']} days old" for row in data)
    return Result("\n".join(text), {"report": NAME, "rows": data})


NC_NAME = "quality_open_non_conformances"
NC_TITLE = "Open non-conformances and their actions"


def open_non_conformances(ctx: Ctx, inp) -> Result:
    if getattr(inp, "period", None) is not None or (inp.as_of is not None and inp.as_of < ctx.today):
        raise Refusal("This report shows non-conformances as they stand today.", "report_date_unsupported")
    table = non_conformance
    parents = list(ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.status == NC_OPEN
    ).order_by(table.c.created_at, table.c.number)).mappings())
    groups = action_groups(ctx, [parent["id"] for parent in parents])
    data = []
    text = [NC_TITLE]
    for parent in parents:
        actions = []
        text.append(f"{parent['number']} · {parent['subject']} · {_pin_text(parent)}")
        for action, rows in groups[parent["id"]]:
            due = sorted(row["due_date"] for row in rows if row["status"] == "open")
            status = action_status(rows)
            next_due = due[0].isoformat() if due else None
            actions.append({"number": action["number"], "kind": action["kind"], "status": status,
                            "open_resolutions": len(due), "next_due_date": next_due})
            line = f"{action['number']} · {action['kind']} · {status} · {len(due)} open resolutions"
            if next_due:
                line += f" · next due {next_due}"
            text.append(line)
        data.append({**_summary(parent), "actions": actions})
    return Result("\n".join(text), {"report": NC_NAME, "rows": data})


REPORTS = [Report(NAME, TITLE, open_inspections), Report(NC_NAME, NC_TITLE, open_non_conformances)]
