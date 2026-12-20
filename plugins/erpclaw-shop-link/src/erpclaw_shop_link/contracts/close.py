"""Close a shop row that the owner has already recorded by hand."""
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.outcomes import committed_result

from .. import tables as t


class CloseRow(Input):
    kind: Literal["order", "refund"]
    shop_id: str = Field(min_length=1, max_length=200)

    def takes_no_date(self, ctx):
        return True


def target(ctx, inp):
    table = t.ROWS[inp.kind]
    row = ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id,
                                               table.c.shop_id == inp.shop_id)).mappings().first()
    if row is None or row["state"] not in ("staged", "held"):
        raise Refusal(f"No staged or held shop {inp.kind} with ID {inp.shop_id}.")
    return table, row


def preview(ctx, inp):
    table, row = target(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Close a shop row")
    shown.line(inp.kind.capitalize(), inp.shop_id)
    shown.line("State", row["state"])
    shown.book("Close this row as recorded by hand.")
    return Preview(shown.card(), state_token(table.name, row["id"], row["state"]))


def commit(ctx, inp, key):
    table, row = target(ctx, inp)
    if table is t.order:
        ctx.conn.execute(t.order.update().where(t.order.c.id == row["id"]).values(state="closed"))
    else:
        ctx.conn.execute(t.refund.update().where(t.refund.c.id == row["id"]).values(state="closed"))
    return Result(f"Closed shop {inp.kind} {inp.shop_id}.", {"kind": inp.kind, "shop_id": inp.shop_id, "state": "closed"})


def read_set(ctx, inp):
    table, row = target(ctx, inp)
    return [(table.name, row["id"])]


CLOSE = WriteContract("close_shop_row", "shop_link", "write", "Close a shop row recorded by hand.", CloseRow,
                      preview=preview, commit=commit, read_set=read_set,
                      find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="close_shop_row"),
                      moves_money=False, policy_class="ask",
                      no_date_reason={"en": "closing a shop row records that the work was done by hand."})
