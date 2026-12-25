"""Credit returned goods and refund their standing shop payment together."""
import json
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Refusal

from .. import tables as t
from .post_orders import item, posting_card, service


def postage_lines(order):
    """The numbers of the invoice lines that hold the postage of an order: its goods come first, then each
    shipping line that has an amount."""
    first = len(order["items"]) + 1
    numbers = []
    for line in order["shipping"]:
        if Decimal(line["amount"]):
            numbers.append(first + len(numbers))
    return numbers


def preview_credit(ctx, planned, items, key):
    fields = {"invoice": planned.fields["invoice"], "date": planned.fields["date"], "items": items,
              "refund": planned.fields["refund"]}
    preview = service(ctx, "sales.preview_make_credit_note", {**fields, "operation_key": key})
    planned.read.extend(preview["read_set"])
    return fields, preview


def figures_differ(details, goods, goods_total, preview):
    """What the shop gives for the goods and the postage of a refund against what the books credit, as the words
    of each difference, or an empty list. A figure the shop did not give (a row fetched before it was kept) is
    not compared."""
    said = []
    if preview.get("returned") is None:
        return said
    returned = [Decimal(line["amount"]) for line in preview["returned"]]
    total = Decimal(preview["total"])
    goods_net = sum(returned[:len(goods)], Decimal(0))
    postage_net = sum(returned[len(goods):], Decimal(0))
    books = {"goods": goods_net, "goods tax": goods_total - goods_net,
             "postage": postage_net, "postage tax": total - goods_total - postage_net}
    given = {"goods": [line.get("net") for line in details["items"]],
             "goods tax": [line.get("tax") for line in details["items"]]}
    if details.get("postage"):
        given["postage"] = [details["postage"]["net"]]
        given["postage tax"] = [details["postage"]["tax"]]
    for name, figures in given.items():
        if not figures or any(figure is None for figure in figures):
            continue
        shop = sum(map(Decimal, figures), Decimal(0))
        if shop != books[name]:
            said.append(f"{name}: shop {shop:f}, books {books[name]:f}")
    return said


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
    named = details.get("postage")
    named_net = Decimal(named["net"]) if named and named["net"] is not None else Decimal(0)
    # A refund of an amount only, with no line, stays with the person.
    if not details["items"] and not named_net:
        planned.hold("shop_refund_no_goods", "This refund has no returned goods. Record it by hand.")
        return
    shop = json.loads(order["details"])
    if shop["host"] != details["host"]:
        raise Refusal("The order belongs to a different shop.")
    if not order["payment"]:
        raise Refusal("The order has no standing payment to refund.")
    # The refund comes out of the account named in the settings, so the order must have been paid into it.
    if order["paid_into"] != settings["clearing_id"]:
        planned.hold("shop_clearing_changed", "This order was paid into another clearing account. "
                     "Choose that account in the shop setup, or record this refund by hand.")
        return
    if details.get("fees") and Decimal(details["fees"]["net"] or 0) + Decimal(details["fees"]["tax"] or 0):
        planned.hold("shop_refund_fee", "This refund gives back a fee. Record it by hand.")
        return

    goods = []
    for line in details["items"]:
        item_id = item(ctx, line["sku"])
        planned.read.append(("item", item_id))
        goods.append({"item_id": item_id, "quantity": line["quantity"]})
    planned.fields = {"invoice": order["invoice"], "date": row["day"].isoformat(), "items": goods,
                      "refund": {"payment": order["payment"], "account_id": settings["clearing_id"],
                                 "reference": row["shop_id"]}}
    key = row["id"]
    shop_total = row["shop_total"]
    numbers = postage_lines(shop)

    def hold_figures(books, rest=None, left=None, said=()):
        said = f"Shop refund {shop_total:f}, books credit {books:f}." + "".join(f" {line}." for line in said)
        if rest is not None:
            said += f" The rest, {rest:f}, is not all of the postage that is left ({left:f})."
        planned.books_total = books
        planned.hold("shop_total_differs", said)

    if named_net:
        # The shop names the postage that goes back: the books credit that amount of the postage line.
        if len(numbers) != 1:
            planned.hold("shop_refund_postage", "The shop gives back postage, and this order has "
                         f"{'none' if not numbers else 'more than one shipping line'} in the books. "
                         "Record this refund by hand.")
            return
        asked = [*goods, {"line": numbers[0], "amount": format(named_net, "f")}]
        try:
            fields, preview = preview_credit(ctx, planned, asked, key)
        except Refusal as exc:
            if exc.code in ("not_approved", "conflict"):
                raise
            planned.hold(exc.code, f"Shop refund {shop_total:f}, which gives back postage {named_net:f}. {exc.message}")
            return
        # A refund of postage only has no goods to credit on their own.
        goods_preview = preview_credit(ctx, planned, goods, key)[1] if goods else {"total": "0"}
    else:
        fields, preview = preview_credit(ctx, planned, goods, key)
        goods_preview = preview
        if Decimal(preview["total"]) != shop_total and numbers:
            # No postage line: the rest must be exactly all of the postage that is left.
            rest = shop_total - Decimal(preview["total"])
            if rest <= 0:
                hold_figures(Decimal(preview["total"]))
                return
            every = [*goods, *({"line": number} for number in numbers)]
            try:
                whole_fields, whole = preview_credit(ctx, planned, every, key)
            except Refusal as exc:
                if exc.code in ("not_approved", "conflict"):
                    raise
                hold_figures(Decimal(preview["total"]), rest, Decimal(0))
                return
            left = Decimal(whole["total"]) - Decimal(preview["total"])
            if Decimal(whole["total"]) != shop_total:
                hold_figures(Decimal(preview["total"]), rest, left)
                return
            fields, preview = whole_fields, whole
    planned.fields = fields
    planned.books_total = Decimal(preview["total"])
    if planned.books_total != shop_total:
        hold_figures(planned.books_total)
        return
    differ = figures_differ(details, goods, Decimal(goods_preview["total"]), preview)
    if differ:
        hold_figures(planned.books_total, said=differ)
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
    ctx.conn.execute(t.refund.update().where(t.refund.c.id == planned.row["id"]).values(
        state="posted", reason=None, message=None, books_total=planned.books_total,
        credit_note=credit["number"], refund_number=credit.get("refund_number")))


POST = posting_card("post_shop_refunds", "Post a shop refund", "refund",
                    "Post the next shop refund and hold the ones that cannot post.",
                    t.refund, plan_refund, write_refund, hold_refund, money_out=True)
