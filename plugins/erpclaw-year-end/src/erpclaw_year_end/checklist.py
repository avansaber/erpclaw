"""`run_year_end_checklist`: is the year ready to close, gate by gate."""
from __future__ import annotations

from pydantic import Field

from erpclaw_core.contracts import Contract, Input, Result, Shown

from . import gates

# The eight pass/fail lines: the owner's label, and whether the figure shows
# in parentheses even on a pass. The ninth item (balances) is sentences.
LINES = (("earlier_years", "Earlier years closed", False),
         ("periods", "Periods locked", True),
         ("next_year", "Next year exists", False),
         ("retained_earnings", "Retained earnings", True),
         ("chain", "Chain verifies", False),
         ("trial_balance", "Trial balance", True),
         ("drafts", "Drafts", False),
         ("stock", "Stock", True),
         ("depreciation", "Depreciation", False))


class ChecklistYear(Input):
    year: int = Field(description="The fiscal year label, e.g. 2026.")


def _target(state: gates.State) -> str | None:
    """The retained earnings account the net would carry to, when exactly one
    is on the books (proper or not, this is display, not the gate)."""
    if len(state.re_rows) == 1:
        return f"{state.re_rows[0]['number']} {state.re_rows[0]['name']}"
    return None


def run_checklist(ctx, inp: ChecklistYear) -> Result:
    state = gates.evaluate(ctx, inp.year)
    state.depreciation = gates.due_depreciation(ctx, state.fy["end_date"])
    found = {item.name: item for item in gates.items(state, ctx.currency)}
    sh, parts, figures = Shown(ctx.currency), [f"Year-end checklist for {inp.year}."], []
    for name, label, always in LINES:
        if name == "depreciation" and name not in found:
            continue
        item = found[name]
        segment = f"{label}: {'pass' if item.passed else 'fail'}"
        if name == "depreciation":
            segment = f"{label}: {item.figure}"
        elif item.figure and (always or not item.passed):
            segment += f" ({item.figure})"
        parts.append(segment + ".")
    for name in ("trial_balance", "drafts", "stock"):
        figures += _figures_of(name, found[name], state, ctx.currency)
    for balance in state.balances:
        side = "debit" if balance.balance > 0 else "credit"
        shown = sh.amount(abs(balance.balance), "row", balance.number)
        figures.append(shown)
        parts.append(f"{balance.number} {balance.name}: {side} {shown}.")
    target = _target(state)
    if state.frozen_nonzero:
        for balance in state.frozen_nonzero:
            parts.append(f"{balance.number} {balance.name} is frozen and has a balance; "
                         "the year cannot close past it.")
    elif state.net == 0:
        parts.append("No profit or loss." if target is None else
                     f"No profit or loss; nothing is carried to {target}.")
    else:
        shown = sh.amount(abs(state.net), "value", "net")
        figures.append(shown)
        side = "profit" if state.net < 0 else "loss"
        parts.append(f"Net {side} {shown}." if target is None else f"Net {side} {shown} to {target}.")
    # The nine standing gates retain their order. Outstanding depreciation adds a checklist issue.
    data_items = [{"name": item.name, "pass": item.passed, "figure": item.figure}
                  for item in found.values() if item.name != "depreciation" or not item.passed]
    failed = [item for item in data_items if not item["pass"]]
    ready = not failed
    parts.append("Ready to close." if ready else f"Not ready: fix {len(failed)} item(s), then close.")
    return Result(" ".join(parts), {"year": inp.year, "ready": ready, "items": data_items}, figures, sh.amounts)


def _figures_of(name: str, item: gates.Item, state: gates.State, currency: str) -> list[str]:
    """Every other money figure the text shows, for the number check."""
    from erpclaw_core.money import fmt

    if name == "trial_balance":
        return [fmt(state.trial_diff, currency)]
    if name == "drafts":
        return [] if not state.drafts else [fmt(state.drafts_total, currency)]
    if name == "stock" and state.stock_item_ids and not state.stock_off:
        assert state.stock_value is not None and state.inventory_balance is not None
        return [fmt(state.stock_value, currency), fmt(state.inventory_balance, currency)]
    return []


CONTRACT = Contract("run_year_end_checklist", "year_end", "read",
                    "Check whether a fiscal year is ready to close, gate by gate.", ChecklistYear,
                    run=run_checklist, amounts=("value", "row"))
