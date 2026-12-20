"""Credit returned goods and refund their standing shop payment together."""
import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Refusal

from .. import tables as t
from .post_orders import item, posting_card, service


def plan_refund(ctx, settings, planned):
    row = planned.row
    details = row["details"]
    order = ctx.conn.execute(select(t.order).where(t.order.c.company_id == ctx.company_id,
                             t.order.c.shop_id == details["order_id"])).mappings().first()
    if order:
        planned.read.append((t.order.name, order["id"]))
    if order is not None and order["state"] == "closed":
        planned.hold("shop_order_closed", "The shop order was closed by hand. Record this refund by hand.")
        return
    if order is None or order["state"] != "posted":
        planned.hold("shop_order_not_posted", "The shop order is waiting to post.")
        return
    if not details["items"]:
        planned.hold("shop_refund_no_goods", "This refund has no returned goods. Record it by hand.")
        return
    if json.loads(order["details"])["host"] != details["host"]:
        raise Refusal("The order belongs to a different shop.")
    if not order["payment"]:
        raise Refusal("The order has no standing payment to refund.")
    # Sales cannot credit an invoice with a line that has no item, and shipping is such a line.
    if any(Decimal(line["amount"]) for line in json.loads(order["details"])["shipping"]):
        planned.hold("shop_refund_shipping", "This order has shipping. Record this refund by hand.")
        return
    # The refund comes out of the account named in the settings, so the order must have been paid into it.
    if order["paid_into"] != settings["clearing_id"]:
        planned.hold("shop_clearing_changed", "This order was paid into another clearing account. "
                     "Choose that account in the shop setup, or record this refund by hand.")
        return

    items = []
    for line in details["items"]:
        item_id = item(ctx, line["sku"])
        planned.read.append(("item", item_id))
        items.append({"item_id": item_id, "quantity": line["quantity"]})
    planned.fields = {"invoice": order["invoice"], "date": row["day"].isoformat(), "items": items,
                      "refund": {"payment": order["payment"], "account_id": settings["clearing_id"],
                                 "reference": row["shop_id"]}}
    preview = service(ctx, "sales.preview_make_credit_note", {**planned.fields, "operation_key": row["id"]})
    planned.read.extend(preview["read_set"])
    planned.books_total = Decimal(preview["total"])
    if planned.books_total != row["shop_total"]:
        planned.hold("shop_total_differs", f"Shop refund {row['shop_total']:f}, books credit {preview['total']}.")
        return
    planned.payment = {"order_id": order["id"]}
    planned.lines = preview["card_rows"]
    planned.ledger_lines = preview["lines"]


def hold_refund(ctx, planned):
    ctx.conn.execute(t.refund.update().where(t.refund.c.id == planned.row["id"]).values(
        state="held", reason=planned.reason, message=planned.message, books_total=planned.books_total))


def write_refund(ctx, planned, key):
    credit = service(ctx, "sales.make_credit_note", {**planned.fields, "operation_key": key})
    if Decimal(credit["total"]) != planned.row["shop_total"] or credit["lines"] != planned.ledger_lines:
        raise Refusal("The refund changed. Review a fresh shop refund card.", "conflict")
    if credit.get("reversed"):
        ctx.conn.execute(t.order.update().where(t.order.c.id == planned.payment["order_id"]).values(
            payment=credit.get("new_payment")))
    ctx.conn.execute(t.refund.update().where(t.refund.c.id == planned.row["id"]).values(
        state="posted", reason=None, message=None, books_total=planned.books_total,
        credit_note=credit["number"], refund_number=credit.get("refund_number")))


POST = posting_card("post_shop_refunds", "Post a shop refund", "refund",
                    "Post the next shop refund and hold the ones that cannot post.",
                    t.refund, plan_refund, write_refund, hold_refund, money_out=True)
