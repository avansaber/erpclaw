"""Plan a staged shop row with the same service calls the approval will commit."""
import json
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from pydantic import Field
from sqlalchemy import func, select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import fmt, quantize
from erpclaw_core.outcomes import committed_result
from erpclaw_core.previews import show_card_rows, show_tax_words
from erpclaw_core.plugins import call_service

from .. import tables as t
from ..fetch import HELD_FOR_REFUND, ORDER_UNREAD, order_hold, refund_hold

# A card line and the message kept on a held row hold this many characters.
MESSAGE_MAX = 500
# Two or more document numbers in a row, such as FA-2026-00001, FA-2026-00002.
NUMBER = r"[A-Za-z]+(?:-\w+)*-\d+"
NUMBERS = re.compile(rf"{NUMBER}(?:, {NUMBER})+")


def fitted(message):
    """The reason for holding a row, cut to the length that is kept. It is shortened in steps, each only while it
    is still too long, so that the document at its start and the way out at its end can be read."""
    if len(message) <= MESSAGE_MAX:
        return message
    said = set()

    def once(found):  # a list of numbers said before reads "them"
        if found[0] in said:
            return "them"
        said.add(found[0])
        return found[0]

    def first(found):
        names = found[0].split(", ")
        return found[0] if len(names) <= 3 else f"{names[0]}, {names[1]} and {len(names) - 2} more"

    message = NUMBERS.sub(once, message)
    if len(message) > MESSAGE_MAX:
        message = NUMBERS.sub(first, message)
    if len(message) > MESSAGE_MAX:
        half = (MESSAGE_MAX - len(" ... ")) // 2
        message = f"{message[:half]} ... {message[-half:]}"
    return message


class SelectRows(Input):
    shop_id: str | None = Field(default=None, min_length=1, max_length=200)

    def takes_no_date(self, ctx):
        return True


#: The words of a card on which every row waits: the card posts nothing, it keeps the reason of each hold.
NOTHING_POSTS = "Nothing posts. This records why {an_row} waits."


@dataclass
class PlannedRow:
    row: dict
    read: list = field(default_factory=list)
    fields: dict = field(default_factory=dict)
    payment: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)
    ledger_lines: list = field(default_factory=list)
    books_total: Decimal | None = None
    words: dict = field(default_factory=lambda: {"ask": [], "tell": []})  # what the books chose for the tax of a line
    reason: str | None = None
    message: str | None = None

    def hold(self, code, message):
        self.reason, self.message = code, fitted(message)

    def holding_changes(self):
        """Whether approving would change what the books keep about this held row."""
        return (self.row["state"], self.row["reason"], self.row["message"], self.row["books_total"]) != (
            "held", self.reason, self.message, self.books_total)


def service(ctx, name, fields):
    return call_service(ctx, "shop_link", name, fields)


def chosen(rows):
    """The one row a card posts. Each row is planned on the books as they stand, so a second posting on the
    same card would not have the stock costs or the stock on hand that the card shows."""
    return next((planned for planned in rows if not planned.reason), None)


def posting_card(name, title, noun, description, table, plan_row, write_row, hold_row, *, money_out=False):
    def plan(ctx, inp):
        settings = ctx.conn.execute(select(t.setting).where(t.setting.c.company_id == ctx.company_id)).mappings().first()
        if not settings:
            raise Refusal("Set up the shop first.")
        settings = dict(settings) | {"tax_map": json.loads(settings["tax_map"])}
        host = ctx.conn.scalar(select(m.plugin_install.c.person_host).where(m.plugin_install.c.name == "shop_link"))
        if host != settings["host"]:
            raise Refusal("The shop host has changed. Review the shop settings first.")
        read = [(t.setting.name, settings["id"]), ("plugin_install", "shop_link"),
                ("party", settings["customer_id"]), *(("account", settings[k]) for k in t.ACCOUNT_FIELDS)]
        query = select(table).where(table.c.company_id == ctx.company_id, table.c.state.in_(("staged", "held")))
        if inp.shop_id:
            query = query.where(table.c.shop_id == inp.shop_id)
        rows = []
        # Oldest first; on one day the lower shop number, so the same row is chosen at approval.
        ordered = query.order_by((table.c.state == "held"), table.c.day, func.length(table.c.shop_id), table.c.shop_id)
        for row in ctx.conn.execute(ordered.limit(20)).mappings():
            planned = PlannedRow(dict(row) | {"details": json.loads(row["details"])})
            try:
                if planned.row["details"].get("host") != host:
                    raise Refusal("This row was fetched from a different shop.")
                if row["currency"] != ctx.currency:
                    raise Refusal(f"The shop row is in {row['currency']}. The books are in {ctx.currency}.",
                                  "currency_mismatch")
                plan_row(ctx, settings, planned)
            except Refusal as exc:
                planned.hold(exc.code, exc.message)
            rows.append(planned)
            read.append((table.name, row["id"]))
            read.extend(map(tuple, planned.read))
        if not rows:
            raise Refusal(f"No shop {noun} waits to be posted.", "nothing_to_post")
        if chosen(rows) is None and not any(planned.holding_changes() for planned in rows):
            held = " ".join(f"{p.row['shop_id']}: {p.message}" for p in rows[:5])
            raise Refusal(f"No shop {noun} can be posted. {held}", "nothing_to_post")
        return rows, read

    def preview(ctx, inp):
        rows, read = plan(ctx, inp)
        shown = Shown(ctx.currency)
        shown.title(title)
        total = Decimal(0)
        post = chosen(rows)
        for planned in rows:
            row = planned.row
            if planned.reason:
                shown.line(row["shop_id"], planned.message)
            elif planned is not post:
                shown.line(row["shop_id"], f"Waits. Each {noun} is posted on its own card.")
            else:
                total += row["shop_total"]
                shown.line(row["shop_id"], shown.amount(row["shop_total"]))
                show_card_rows(shown, planned.lines)
                show_tax_words(shown, planned.words["ask"], planned.words["tell"])
                for line in planned.ledger_lines:
                    debit = Decimal(line["debit"])
                    side, amount = ("Debit", debit) if debit else ("Credit", Decimal(line["credit"]))
                    shown.book(f"{side} {line['account_number']} {line['account_name']} {shown.amount(amount)}")
        if post is None:  # every row is held: the card records why, and no figure stands for a post
            shown.line("Nothing posts", NOTHING_POSTS.format(an_row=f"an {noun}" if noun[0] in "aeiou" else f"a {noun}"))
        else:
            shown.line("Total to post", shown.amount(total))
        return Preview(shown.card(), state_token([(p.row["id"], p.fields, p.payment, p.reason, p.ledger_lines, p.words)
                                                  for p in rows]),
                       needs=ApprovalNeeds(amount=total))

    def read_set(ctx, inp):
        return plan(ctx, inp)[1]

    def commit(ctx, inp, key):
        rows, _ = plan(ctx, inp)
        post = chosen(rows)
        held, posted, waiting = [], [], 0
        for planned in rows:
            if planned.reason:
                hold_row(ctx, planned)
                held.append(planned.row["shop_id"])
            elif planned is post:
                write_row(ctx, planned, key)
                posted.append(planned.row["shop_id"])
            else:
                waiting += 1
        more = f" More wait; each {noun} is posted on its own card." if waiting else ""
        return Result(f"Posted {len(posted)} shop rows. Held {len(held)}.{more}", {"posted": posted, "held": held})

    return WriteContract(name, "shop_link", "write", description, SelectRows, preview=preview, commit=commit,
                         read_set=read_set, find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract=name),
                         amounts=("total",), moves_money=True, policy_class="money_out" if money_out else "ask",
                         no_date_reason={"en": "each row keeps the date the shop reported."})


def item(ctx, sku):
    row = ctx.conn.execute(select(m.item.c.id).where(m.item.c.company_id == ctx.company_id,
                                                    m.item.c.code == sku)).first()
    if not sku or not row:
        raise Refusal(f"No item has the shop SKU {sku}.", "shop_unknown_item")
    return row.id


def mapped(line, settings):
    """The taxes the shop charged on a line, as the books name them. A line on which the shop names none says "no
    tax" in its own field: an empty list says nothing, and the tax of the item is not asked for it."""
    names = []
    for label in line["taxes"]:
        if label not in settings["tax_map"]:
            raise Refusal(f"The shop names the tax '{label}' on this order, and the shop settings do not map that "
                          f"name. Set it with set_up_shop: in tax_map put '{label}' on the left and the tax of "
                          "these books that it means on the right.", "shop_tax_unknown")
        names.append(settings["tax_map"][label])
    return names


def unit_rate(ctx, line, base):
    """The price of one unit in the four decimals an invoice line keeps, only when the quantity at that price
    comes back to the line's amount to the cent."""
    quantity = Decimal(line["quantity"])
    rate = (base / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if quantize(quantity * rate, ctx.currency) != base:
        raise Refusal(f"{line['quantity']} of {line['sku']} for {base} has no unit price with 4 decimals. "
                      "Record this order by hand.", "shop_rate_not_exact")
    return format(rate.normalize(), "f")


def refund_read(ctx, host, order_id):
    """Refuse an order with a listed refund that was not read: it must not post as if it had none."""
    message = refund_hold(ctx, host, order_id)
    if message:
        raise Refusal(message, HELD_FOR_REFUND)


def plan_order(ctx, settings, planned):
    row = planned.row
    data = row["details"]
    if "unread" in data:
        raise Refusal(order_hold(row["shop_id"], data["unread"]), ORDER_UNREAD)
    if data["status"] in ("cancelled", "failed", "trash"):
        raise Refusal(f"The shop shows this order as {data['status']}.", "shop_order_cancelled")
    if data["paid"] is None:
        raise Refusal("The shop has not confirmed payment for this order.")
    refund_read(ctx, settings["host"], row["shop_id"])
    lines = []
    # WooCommerce's discount_total already includes discounts distributed over line totals.
    # The part carried by coupon lines belongs to the order. Other line discounts stay on their lines.
    discount = Decimal(data["coupon_discount"])
    line_discount = sum((Decimal(line["subtotal"]) - Decimal(line["net"]) for line in data["items"]), Decimal(0))
    if Decimal(data["discount"]) != line_discount or not 0 <= discount <= line_discount:
        raise Refusal("The shop's discounts cannot be matched to its order lines.")
    # With postage, the lines carry the price after the coupon and the document has no discount: a discount on the
    # document would lower the postage too, and the shop does not. Without postage the coupon stays on the document.
    after_coupon = bool(discount) and any(Decimal(line["amount"]) for line in data["shipping"])
    mixed = 0 < discount < line_discount and not after_coupon
    if mixed and len(data["items"]) != 1:
        raise Refusal("The shop did not identify the part of each line discount that came from its coupons.")
    for line in data["items"]:
        item_id = item(ctx, line["sku"])
        planned.read.append(("item", item_id))
        if after_coupon:
            base = Decimal(line["net"])
        elif mixed:
            base = Decimal(line["net"]) + discount
        else:
            base = Decimal(line["subtotal"] if discount else line["net"])
        names = mapped(line, settings)
        lines.append({"item_id": item_id, "quantity": line["quantity"], "rate": unit_rate(ctx, line, base),
                      "taxes": names, "no_tax": not names})
    for line in data["shipping"]:
        if Decimal(line["amount"]):
            names = mapped(line, settings)
            lines.append({"account_id": settings["shipping_id"], "note": "Shipping", "amount": line["amount"],
                          "taxes": names, "no_tax": not names})
    # One invoice takes 20 lines, or 20 item lines and one account line.
    if len(lines) > 20 and not (len(lines) == 21 and len(data["items"]) == 20):
        raise Refusal("This order has more lines than one invoice takes. Record it by hand.", "shop_too_many_lines")
    fields = {"customer_id": settings["customer_id"], "lines": lines, "posting_date": row["day"].isoformat(),
              "outside_order_id": f"shop:{row['shop_id']}", "place": "shop"}
    if discount and not after_coupon:
        fields["discount_amount"] = format(discount, "f")
    invoice = service(ctx, "sales.preview_make_invoice", fields)
    planned.read.extend(invoice["read_set"])
    planned.books_total = Decimal(invoice["total"])
    if planned.books_total != row["shop_total"]:
        planned.hold("shop_total_differs", f"Shop total {row['shop_total']:f}, books total {invoice['total']}.")
        return
    planned.fields = fields
    planned.lines.extend(invoice["card_rows"])
    planned.words = {"ask": invoice["ask"], "tell": invoice["tell"]}
    paid = {"customer_id": settings["customer_id"], "account_id": settings["clearing_id"],
            "amount": {"currency": ctx.currency, "value": data["paid"]}, "date": data["paid_day"],
            "reference": fields["outside_order_id"]}
    # The service can check clearing, the customer and period before the new invoice has a number.
    pay_preview = service(ctx, "sales.preview_customer_payment", dict(paid, mode="on_account"))
    planned.read.extend(pay_preview["read_set"])
    planned.ledger_lines = [*invoice["lines"], *pay_preview["lines"]]
    planned.payment = paid
    planned.lines.append({"label": "Payment into clearing", "value": fmt(Decimal(data["paid"]), ctx.currency),
                          "figures": [{"text": data["paid"], "kind": "amount"}]})


def booked(lines):
    """Posting lines as figures, to compare what was posted with what the card showed."""
    return sorted((line["account_number"], Decimal(line["debit"]), Decimal(line["credit"]), line["party"])
                  for line in lines)


def hold_order(ctx, planned):
    ctx.conn.execute(t.order.update().where(t.order.c.id == planned.row["id"]).values(
        state="held", reason=planned.reason, message=planned.message, books_total=planned.books_total))


def write_order(ctx, planned, key):
    invoice = service(ctx, "sales.make_invoice", planned.fields)
    if Decimal(invoice["total"]) != planned.row["shop_total"]:
        raise Refusal(f"Shop total {planned.row['shop_total']:f}, books total {invoice['total']}.", "shop_total_differs")
    payment = service(ctx, "sales.make_customer_payment", dict(planned.payment, mode="invoice", invoice=invoice["number"]))
    applied = [{"number": invoice["number"], "amount": planned.payment["amount"]["value"]}]
    if payment["allocations"] != applied or Decimal(payment["unallocated"]) != 0:
        raise Refusal("The payment could not be applied in full to the new shop invoice.")
    if booked([*invoice["lines"], *payment["lines"]]) != booked(planned.ledger_lines):
        raise Refusal("The shop order changed. Review a fresh shop order card.", "conflict")
    ctx.conn.execute(t.order.update().where(t.order.c.id == planned.row["id"]).values(
        state="posted", invoice=invoice["number"], payment=payment["number"], books_total=planned.books_total,
        paid_into=planned.payment["account_id"], reason=None, message=None))


POST = posting_card("post_shop_orders", "Post a shop order", "order",
                    "Post the next shop order and hold the ones that cannot post.",
                    t.order, plan_order, write_order, hold_order)
