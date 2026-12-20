"""Read a budget's scope and monthly amounts, keeping archived numbers visible."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import and_, select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.db import metadata
from erpclaw_core.money import canonical

from .tables import budget, budget_month


@dataclass
class Budget:
    number: str | None
    account: dict
    year: dict
    tag: dict | None
    action: str
    months: list[Decimal]
    archived: bool = False
    id: str | None = None
    month_ids: list[str] = field(default_factory=list)

    @property
    def account_label(self):
        return f"{self.account['number']} {self.account['name']}"

    @property
    def tag_label(self):
        return f"{self.tag['kind']}: {self.tag['name']}" if self.tag else None

    def summary(self, currency):
        return {"number": self.number, "account": self.account_label, "year": self.year["label"],
                "tag": self.tag_label, "action": self.action, "archived": self.archived,
                "year_total": canonical(sum(self.months), currency)}


def saved_budgets(ctx: Ctx, number: str | None = None, *, live_only: bool = False) -> list[Budget]:
    account, year, value, kind = m.account, m.fiscal_year, m.dimension_value, metadata.tables["dimension_type"]
    q = (select(budget, account.c.number.label("account_number"), account.c.name.label("account_name"),
                year.c.status, year.c.label, value.c.name.label("tag_name"), kind.c.name.label("tag_kind"),
                kind.c.id.label("kind_id"), budget_month.c.id.label("month_id"), budget_month.c.amount)
         .select_from(budget)
         .join(account, and_(account.c.company_id == budget.c.company_id, account.c.id == budget.c.account_id))
         .join(year, and_(year.c.company_id == budget.c.company_id, year.c.id == budget.c.fiscal_year_id))
         .outerjoin(value, and_(value.c.company_id == budget.c.company_id, value.c.id == budget.c.tag_value_id))
         .outerjoin(kind, and_(kind.c.company_id == value.c.company_id, kind.c.id == value.c.type_id))
         .join(budget_month, and_(budget_month.c.company_id == budget.c.company_id,
                                  budget_month.c.budget_id == budget.c.id))
         .where(budget.c.company_id == ctx.company_id)
         .order_by(budget.c.number, budget_month.c.period_no))
    if live_only:
        q = q.where(budget.c.archived.is_(False))
    if number is not None:
        q = q.where(budget.c.number == number.upper())
    found = {}
    for r in ctx.conn.execute(q).mappings():
        if r["id"] not in found:
            tag = ({"id": r["tag_value_id"], "type_id": r["kind_id"], "kind": r["tag_kind"], "name": r["tag_name"]}
                   if r["tag_value_id"] is not None else None)
            found[r["id"]] = Budget(
                number=r["number"], account={"id": r["account_id"], "number": r["account_number"],
                                             "name": r["account_name"]},
                year={"id": r["fiscal_year_id"], "label": r["label"], "status": r["status"]},
                tag=tag, action=r["action"], months=[], archived=r["archived"], id=r["id"])
        saved = found[r["id"]]
        saved.months.append(Decimal(r["amount"]))
        saved.month_ids.append(r["month_id"])
    if number is not None and not found:
        raise Refusal(f"There is no budget {number}.", "budget_unknown")
    return list(found.values())


def list_budgets(ctx: Ctx, inp) -> Result:
    rows = [saved.summary(ctx.currency) for saved in saved_budgets(ctx)]
    shown = Shown(ctx.currency)
    lines = []
    for row in rows:
        scope = f" ({row['tag']})" if row["tag"] else ""
        state = " (archived)" if row["archived"] else ""
        total = shown.amount(row["year_total"], "year_total", row["number"])
        lines.append(f"{row['number']}{state} · {row['account']}{scope} · {row['year']} · "
                     f"{total} {ctx.currency} · {row['action']}")
    return Result("\n".join(lines) or "There are no budgets.", {"currency": ctx.currency, "rows": rows},
                  amounts=shown.amounts)


LIST = Contract("list_budgets", "budgets", "read", "List budgets and their annual amounts.", Input,
                run=list_budgets, amounts=("year_total",))
