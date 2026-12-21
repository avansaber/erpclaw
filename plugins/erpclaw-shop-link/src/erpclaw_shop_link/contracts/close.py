"""Close a shop row that the owner has already recorded by hand."""
import json
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.outcomes import committed_result

from .. import tables as t
from ..fetch import close_unread, waiting_refunds


def unread_order(table, row):
    return table is t.order and row is not None and "unread" in json.loads(row["details"])


class CloseRow(Input):
    kind: Literal["order", "refund"]
    shop_id: str = Field(min_length=1, max_length=200)

    def takes_no_date(self, ctx):
        return True


def target(ctx, inp):
    """The table, and either its open row or the listed refund that is not read and so has no row."""
    table = t.ROWS[inp.kind]
    row = ctx.conn.execute(select(table).where(table.c.company_id == ctx.company_id,
                                               table.c.shop_id == inp.shop_id)).mappings().first()
    if row is None and table is t.refund:
        unread = next((refund for refund in waiting_refunds(ctx) if refund["id"] == inp.shop_id), None)
        if unread:
            return table, None, unread
    # An order already posted can still be unread after a change at the shop, and is closed for that.
    if row is None or (row["state"] not in ("staged", "held") and not unread_order(table, row)):
        raise Refusal(f"No staged or held shop {inp.kind} with ID {inp.shop_id}.")
    return table, row, None


def preview(ctx, inp):
    table, row, unread = target(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Close a shop row")
    shown.line(inp.kind.capitalize(), inp.shop_id)
    if unread:
        shown.line("Order", unread["order_id"])
        shown.line("State", "not read from the shop")
        shown.book("Close this refund as recorded by hand. It is not asked for again.")
        return Preview(shown.card(), state_token(table.name, unread["order_id"], unread["id"], "unread"))
    if not unread_order(table, row):
        shown.line("State", row["state"])
        shown.book("Close this row as recorded by hand.")
        return Preview(shown.card(), state_token(table.name, row["id"], row["state"]))
    if row["state"] == "posted":
        shown.line("State", "posted; its last change was not read from the shop")
        shown.book("Stop asking for this order. What was posted for it stays.")
    else:
        shown.line("State", "not read from the shop")
        shown.book("Close this order and any refunds of it as recorded by hand. It is not asked for again.")
    return Preview(shown.card(), state_token(table.name, row["id"], row["state"], "unread"))


def commit(ctx, inp, key):
    table, row, unread = target(ctx, inp)
    if unread:
        if not close_unread(ctx, unread):
            raise Refusal(f"Refund {inp.shop_id} already has a row. Look at the list of shop rows.", "conflict")
    elif table is t.order:
        details = row["details"]
        if unread_order(table, row):
            details = t.encoded({key: value for key, value in json.loads(details).items() if key != "unread"})
        # A posted order stays posted; it is only no longer asked for.
        ctx.conn.execute(t.order.update().where(t.order.c.id == row["id"]).values(
            state="posted" if row["state"] == "posted" else "closed", details=details))
    else:
        ctx.conn.execute(t.refund.update().where(t.refund.c.id == row["id"]).values(state="closed"))
    state = "posted" if row is not None and row["state"] == "posted" else "closed"
    return Result(f"Closed shop {inp.kind} {inp.shop_id}.", {"kind": inp.kind, "shop_id": inp.shop_id, "state": state})


def read_set(ctx, inp):
    table, row, unread = target(ctx, inp)
    # A refund not read has no row yet: its card rests on the shop settings, and the state token on the rest.
    return [(t.setting.name, ctx.company_id)] if unread else [(table.name, row["id"])]


CLOSE = WriteContract("close_shop_row", "shop_link", "write", "Close a shop row recorded by hand.", CloseRow,
                      preview=preview, commit=commit, read_set=read_set,
                      find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="close_shop_row"),
                      moves_money=False, policy_class="ask",
                      no_date_reason={"en": "closing a shop row records that the work was done by hand."})
