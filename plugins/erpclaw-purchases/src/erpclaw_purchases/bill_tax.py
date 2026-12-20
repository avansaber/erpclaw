"""Input-tax debits for supplier bills, from calculated or stored tax amounts."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.plugins import call_service


def _purchase_tax_choices(ctx: Ctx) -> list[str]:
    try:
        return call_service(ctx, "purchases", "tax.choices_on",
                            {"date": ctx.today.isoformat(), "side": "purchase"})["names"]
    except Refusal as exc:
        if exc.code == "plugin_not_enabled" and exc.data.get("plugin") == "tax":
            return []
        raise


def input_tax_lines(ctx: Ctx, totals: list[tuple[str, str, Decimal]]) -> list[ledger.Line]:
    """Debit each tax's own liability account, ordered by tax name."""
    if not totals:
        return []
    try:
        found = call_service(ctx, "purchases", "tax.rates_by_id",
                             {"rate_ids": [tax_id for tax_id, _, _ in totals]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        raise Refusal("Tax on bills is not switched on in these books.", "planned",
                      capability="planned.tax") from None

    accounts = {row["id"]: row["liability_account_id"] for row in found["rows"]}
    lines = []
    for tax_id, name, amount in sorted(totals, key=lambda item: item[1]):
        if tax_id not in accounts:
            names = _purchase_tax_choices(ctx)
            raise Refusal(f"I can't find a tax called '{name}'.", "tax_unknown", options=names,
                          field="tax", choices=[{"label": n, "ref": n} for n in names])
        lines.append(ledger.Line(accounts[tax_id], debit=amount))
    return lines
