"""Account totals in books currency, optionally limited to one ledger tag."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import canonical

from . import shared


Root = Literal["asset", "liability", "equity", "income", "expense"]


class AccountSumsTag(ServiceModel):
    kind: str
    value_id: str


class AccountSumsIn(ServiceModel):
    start: date = Field(alias="from")
    end: date = Field(alias="to")
    roots: list[Root] | None = None
    account_ids: list[str] | None = None
    tag_value_id: str | None = None
    tag: AccountSumsTag | None = None


    @model_validator(mode="after")
    def check_scope(self):
        if (self.roots is None) == (self.account_ids is None):
            raise ValueError("Name account ids or account roots.")
        if self.tag and self.tag_value_id is not None:
            raise ValueError("Name one tag filter.")
        return self


class AccountSum(ServiceModel):
    id: str
    number: str
    name: str
    root: Root
    debit: str
    credit: str


class RequestedSum(AccountSum):
    requested_id: str


class AccountSumsOut(ServiceModel):
    rows: list[RequestedSum | AccountSum]


def account_sums(ctx: Ctx, inp: AccountSumsIn) -> dict:
    if inp.end < inp.start:
        raise Refusal("The end date is before the start date.", "invalid_period")
    accounts = {a["id"]: a for a in shared.load_accounts(ctx, inp.roots) if not a["is_group"]}
    if inp.account_ids is None:
        requested = {aid: aid for aid, a in accounts.items() if not a["frozen"]}
    else:
        targets = shared.merge_targets(ctx)
        requested = {aid: targets.get(aid, aid) for aid in inp.account_ids}
        if any(final not in accounts for final in requested.values()):
            raise Refusal("A requested account is missing or is a group.", "account_unknown")
    sums = shared.leaf_sums(ctx, set(requested.values()), inp.start, inp.end,
                            tag_value_id=inp.tag.value_id if inp.tag else inp.tag_value_id,
                            tag_kind=inp.tag.kind if inp.tag else None)
    rows = []
    for aid, final in requested.items():
        debit, credit = sums[final]
        if inp.account_ids is None and not (debit or credit):
            continue
        account = accounts[final]
        row = {"id": final, "number": account["number"], "name": account["name"], "root": account["root_type"],
               "debit": canonical(debit, ctx.currency), "credit": canonical(credit, ctx.currency)}
        if inp.account_ids is not None:
            row["requested_id"] = aid
        rows.append(row)
    return {"rows": rows}


SERVICES = [Service("account_sums", "read", AccountSumsIn, AccountSumsOut, account_sums)]
