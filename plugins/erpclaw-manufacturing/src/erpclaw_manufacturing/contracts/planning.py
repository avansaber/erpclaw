"""Review planned work, make its drafts, and set the company's planning days."""
from pydantic import Field

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.outcomes import committed_result

from .. import planning, tables as t
from .kit import _token
from .work_order import CreateWorkOrder, commit_create, plan_create, quantity

LIST = "list_planned_work_orders"
CREATE = "create_planned_work_orders"
SET = "set_planning_settings"


class PlannedWorkOrders(Input):
    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


class PlanningSettings(Input):
    lead_days: int = Field(strict=True, le=2_147_483_647, description="Days to allow for each level of production.")
    horizon_days: int = Field(strict=True, le=2_147_483_647, description="How many days ahead to count sales orders.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _today(ctx: Ctx) -> dict:
    return planning.component_demand(ctx, planning.ComponentDemandIn(as_of=ctx.today))


def _row_words(row: dict, amount: str) -> str:
    return f"{amount} at {row['warehouse']}, bill revision {row['rev_no']}, needed {row['needed_date']}"


def list_planned_work_orders(ctx: Ctx, inp: PlannedWorkOrders) -> Result:
    found = _today(ctx)
    sh = Shown(ctx.currency)
    lines = [f"Lead days {found['lead_days']}. Horizon days {found['horizon_days']}.",
             f"Sales lines skipped for missing warehouses {found['skipped_no_warehouse']}. "
             f"Bill loops stopped {found['loops']}."]
    figures = []
    for row in found["planned"]:
        amount = sh.quantity(row["quantity"], "quantity", f"{row['item']} @ {row['warehouse']}")
        figures.append(amount)
        lines.append(f"{row['item']}: {_row_words(row, amount)}.")
    if not figures:
        lines.append("No work orders are planned.")
    data = {key: found[key] for key in ("planned", "lead_days", "horizon_days", "skipped_no_warehouse", "loops")}
    return Result("\n".join(lines), data, figures, sh.amounts)


def planned_read_set(ctx: Ctx, inp: PlannedWorkOrders) -> list[tuple[str, str]]:
    return [tuple(row) for row in _today(ctx)["read_set"]]


def _batch(ctx: Ctx) -> tuple[list[dict], list[CreateWorkOrder], list[tuple[str, str]]]:
    found = _today(ctx)
    rows = found["planned"]
    if not rows:
        raise Refusal("Nothing is planned: stock on hand, open orders and released work already cover "
                      "every open sales line in the horizon.", "mfg_nothing_planned")
    read_set = set(map(tuple, found["read_set"]))
    requests = []
    for row in rows:
        quantity(row["quantity"], "quantity")
        request = CreateWorkOrder(item=row["item_id"], warehouse=row["warehouse_id"], rev_no=row["rev_no"],
                                  quantity=row["quantity"], date=ctx.today)
        read_set.update(plan_create(ctx, request).read_set)
        requests.append(request)
    return rows, requests, sorted(read_set)


def preview_create(ctx: Ctx, inp: PlannedWorkOrders) -> Preview:
    rows, _, read_set = _batch(ctx)
    sh = Shown(ctx.currency)
    sh.title("Make the planned work orders")
    for row in rows:
        sh.line(row["item"], _row_words(row, row["quantity"]))
    sh.book("Draft work orders move no stock and post nothing.")
    card = sh.card()
    return Preview(card, _token(card, read_set))


def create_read_set(ctx: Ctx, inp: PlannedWorkOrders) -> list[tuple[str, str]]:
    return _batch(ctx)[2]


def commit_create_planned(ctx: Ctx, inp: PlannedWorkOrders, key: str) -> Result:
    _, requests, _ = _batch(ctx)
    saved = [commit_create(ctx, request, key) for request in requests]
    numbers = [out.data["number"] for out in saved]
    return Result("\n".join(out.text for out in saved), {"numbers": numbers, "count": len(numbers)})


def _check_days(inp: PlanningSettings) -> None:
    if inp.lead_days < 0:
        raise Refusal("Lead days must be zero or more.", "bad_days", field="lead_days")
    if inp.horizon_days < 1:
        raise Refusal("Horizon days must be at least one day.", "bad_days", field="horizon_days")


def preview_settings(ctx: Ctx, inp: PlanningSettings) -> Preview:
    _check_days(inp)
    current = planning.settings(ctx)
    sh = Shown(ctx.currency)
    sh.title("Set production planning days")
    sh.line("Lead days", f"{current['lead_days']} now, {inp.lead_days} proposed")
    sh.line("Horizon days", f"{current['horizon_days']} now, {inp.horizon_days} proposed")
    sh.book("Saving planning days moves no stock and posts nothing.")
    card = sh.card()
    return Preview(card, _token(card, planning.settings_read_set(ctx)))


def settings_read_set(ctx: Ctx, inp: PlanningSettings) -> list[tuple[str, str]]:
    return planning.settings_read_set(ctx)


def commit_settings(ctx: Ctx, inp: PlanningSettings, key: str) -> Result:
    _check_days(inp)
    table = t.planning_settings
    values = {"lead_days": inp.lead_days, "horizon_days": inp.horizon_days}
    stmt = dialect.insert_on_conflict_do_nothing(
        ctx, table, index_elements=[table.c.company_id]).values(company_id=ctx.company_id, **values)
    if ctx.conn.execute(stmt.returning(table.c.company_id)).scalar_one_or_none() is None:
        ctx.conn.execute(table.update().where(table.c.company_id == ctx.company_id).values(
            lead_days=inp.lead_days, horizon_days=inp.horizon_days))
    audit(ctx, SET, table.name, ctx.company_id, detail=values)
    return Result(f"Saved planning settings with {inp.lead_days} lead days and {inp.horizon_days} horizon days.",
                  values)


CONTRACTS = [
    Contract(LIST, "manufacturing", "read", "List planned work orders, planning days and skipped demand.",
             PlannedWorkOrders, run=list_planned_work_orders, read_set=planned_read_set, amounts=("quantity",)),
    WriteContract(CREATE, "manufacturing", "write", "Make one draft work order for each planned row.",
                  PlannedWorkOrders, preview=preview_create, commit=commit_create_planned, read_set=create_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=CREATE),
                  moves_money=False, policy_class="ask", amounts=(),
                  no_date_reason={"en": "making draft work orders posts nothing."}),
    WriteContract(SET, "manufacturing", "write", "Set the production lead days and the sales horizon days.",
                  PlanningSettings, preview=preview_settings, commit=commit_settings, read_set=settings_read_set,
                  find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=SET),
                  moves_money=False, policy_class="ask", amounts=(),
                  no_date_reason={"en": "saving planning settings posts nothing."}),
]
