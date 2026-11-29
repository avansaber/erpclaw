"""Balance sheet as of a date: assets, liabilities, equity and provisional profit."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.money import canonical
from erpclaw_core.periods import fiscal_year_bounds, fiscal_year_of

from erpclaw_reports import shared

REPORT_NAME = "balance_sheet"
TITLE = "Balance sheet"

ZERO = Decimal("0")

PROVISIONAL_NAME = "Provisional Profit / Loss"
UNCLOSED_NAME = "Unclosed Fiscal Years Profit / Loss"


def _net(pair) -> Decimal:
    if pair is None:
        return ZERO
    if isinstance(pair, (tuple, list)):
        return pair[0] - pair[1]
    return pair


def build(ctx: Ctx, inp) -> Result:
    if inp.period is not None:
        shared.resolve_period(ctx, inp)
    as_of, capped = shared.resolve_as_of(ctx, inp)
    asked = inp.as_of

    co = shared.fy_start_month(ctx)
    fy_start, _ = fiscal_year_bounds(fiscal_year_of(as_of, co), co)

    accounts = shared.load_accounts(ctx, ("asset", "liability", "equity"))
    leaves = [a for a in accounts if not a["is_group"]]
    balance_ids = [a["id"] for a in leaves]
    sums: dict = {}
    if balance_ids:
        sums.update(shared.leaf_sums(ctx, balance_ids, date.min, as_of, exclude_closing=False))
    shared.roll_up(accounts, sums)

    flipped: dict[str, Decimal] = {
        a["id"]: shared.flip(a["root_type"], _net(sums.get(a["id"]))) for a in accounts
    }
    asset_total = sum(
        (flipped.get(a["id"], ZERO) for a in leaves if a["root_type"] == "asset"), ZERO
    )
    liability_total = sum(
        (flipped.get(a["id"], ZERO) for a in leaves if a["root_type"] == "liability"), ZERO
    )
    equity_total = sum(
        (flipped.get(a["id"], ZERO) for a in leaves if a["root_type"] == "equity"), ZERO
    )

    if fy_start > date.min:
        pre_end = fy_start - timedelta(days=1)
        pl_accounts = shared.load_accounts(ctx, ("income", "expense"))
        pl_leaves = [a for a in pl_accounts if not a["is_group"]]
        pl_ids = [a["id"] for a in pl_leaves]
        pre_sums = (
            shared.leaf_sums(ctx, pl_ids, date.min, pre_end, exclude_closing=False)
            if pl_ids
            else {}
        )
        income_pre = ZERO
        expense_pre = ZERO
        for a in pl_leaves:
            net = _net(pre_sums.get(a["id"]))
            if a["root_type"] == "income":
                income_pre += -net
            else:
                expense_pre += net
        unclosed = income_pre - expense_pre
    else:
        unclosed = ZERO

    provisional = asset_total - liability_total - equity_total - unclosed
    balanced = asset_total == liability_total + equity_total + provisional + unclosed

    d = shared.depths(accounts)
    kept = shared.drop_zero(accounts, flipped)
    number_by_id = {a["id"]: a["number"] for a in accounts}
    rows: list[dict] = []
    for a in kept:
        pid = a.get("parent_id")
        parent = number_by_id.get(pid) if pid and pid in number_by_id else None
        value = flipped.get(a["id"], ZERO)
        rows.append(
            {
                "number": a["number"],
                "name": a["name"],
                "indent": d.get(a["id"], 0),
                "parent": parent,
                "amount": canonical(value, ctx.currency),
                "_value": value,
                "_of": f"{a['number']} {a['name']}",
            }
        )
    if unclosed != 0:
        rows.append(
            {
                "number": "",
                "name": UNCLOSED_NAME,
                "indent": 0,
                "parent": None,
                "amount": canonical(unclosed, ctx.currency),
                "_value": unclosed,
                "_of": UNCLOSED_NAME,
            }
        )
    if provisional != 0:
        rows.append(
            {
                "number": "",
                "name": PROVISIONAL_NAME,
                "indent": 0,
                "parent": None,
                "amount": canonical(provisional, ctx.currency),
                "_value": provisional,
                "_of": PROVISIONAL_NAME,
            }
        )

    if not rows:
        text = shared.zero_text()
        if capped and asked is not None:
            text = f"{text} Asked {asked:%d %b %Y}, answered as of today {as_of:%d %b %Y}."
        data = {
            "report": REPORT_NAME,
            "as_of": as_of.isoformat(),
            "currency": ctx.currency,
            "asset_total": canonical(asset_total, ctx.currency),
            "liability_total": canonical(liability_total, ctx.currency),
            "equity_total": canonical(equity_total, ctx.currency),
            "provisional_profit": canonical(provisional, ctx.currency),
            "unclosed_profit": canonical(unclosed, ctx.currency),
            "balanced": balanced,
            "rows": [],
        }
        return Result(text, data)

    sh = Shown(ctx.currency)
    assets_shown = sh.amount(asset_total, "total", "assets")
    liab_shown = sh.amount(liability_total, "total", "liabilities")
    equity_shown = sh.amount(equity_total, "total", "equity")
    prov_shown = sh.amount(provisional, "total", "provisional profit")
    figures = [assets_shown, liab_shown, equity_shown, prov_shown]
    if capped and asked is not None:
        head = (
            f"At {as_of:%d %b %Y} (today; you asked for {asked:%d %b %Y}): "
            f"assets {assets_shown}, liabilities {liab_shown}, "
            f"equity {equity_shown}, provisional profit {prov_shown}."
        )
    else:
        head = (
            f"At {as_of:%d %b %Y}: assets {assets_shown}, liabilities {liab_shown}, "
            f"equity {equity_shown}, provisional profit {prov_shown}."
        )
    lines = [head]
    visible = rows[:8]
    for r in visible:
        shown = sh.amount(r["_value"], "row", r["_of"])
        figures.append(shown)
        if r["number"]:
            lines.append(f"  {r['number']} {r['name']}  {shown}")
        else:
            lines.append(f"  {r['name']}  {shown}")
    tail_line = shared.tail(len(rows), len(visible))
    if tail_line:
        lines.append(tail_line)

    data_rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    data = {
        "report": REPORT_NAME,
        "as_of": as_of.isoformat(),
        "currency": ctx.currency,
        "asset_total": canonical(asset_total, ctx.currency),
        "liability_total": canonical(liability_total, ctx.currency),
        "equity_total": canonical(equity_total, ctx.currency),
        "provisional_profit": canonical(provisional, ctx.currency),
        "unclosed_profit": canonical(unclosed, ctx.currency),
        "balanced": balanced,
        "rows": data_rows,
    }
    return Result("\n".join(lines), data, figures, sh.amounts)
