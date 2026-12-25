"""Read WooCommerce orders through the key for the approved host."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from erpclaw_core import connector_call, outside
from erpclaw_core.common import Refusal
from erpclaw_core.money import MINOR_UNITS, to_amount

from .tables import encoded

ORDER_PATH = "/wp-json/wc/v3/orders"
ORDER_FIELDS = ("id,status,currency,date_created_gmt,date_modified_gmt,date_paid_gmt,total,discount_total,line_items,"
                "shipping_lines,tax_lines,coupon_lines,refunds")
# The shop's own codes for a refund it does not have. A 404 without one of them can come from a
# route that is off or from a layer in front of the shop, and says nothing about the refund. Such a
# page on one refund sets that refund aside, so that it does not stop the rest. A wrong shop address
# still stops the run: the orders get the same page, and that refuses.
NO_SUCH_REFUND = ("woocommerce_rest_invalid_order_refund_id", "woocommerce_rest_shop_order_refund_invalid_id")
NO_SUCH_ORDER = ("woocommerce_rest_shop_order_invalid_id",)


# Why one refund or order was not read. The words are ours: nothing from the shop's answer goes into them.
UNREAD = {"unreadable": "the shop's answer could not be read", "refused": "the shop refused the request"}
# Answers about the sign-in or the limit on calls, not about what was asked for.
SIGN_IN = (401, 403)
WHOLE_SHOP = (*SIGN_IN, 429)


class Unread(Exception):
    """One refund or order could not be read. The rest of the shop can still be asked. `answered` says that the
    shop's answer was JSON, which it gives only to a key that it takes."""

    def __init__(self, why="unreadable", *, answered=False):
        super().__init__(why)
        self.why, self.answered = why, answered


def unreadable():
    return Refusal("The provider's answer could not be read; nothing was changed.", "provider_answer_bad")


def identifier(value):
    if not isinstance(value, (int, Decimal)) or isinstance(value, bool) or value <= 0 or int(value) != value:
        raise unreadable()
    return str(int(value))


def money(value, currency):
    if not isinstance(value, str):
        raise unreadable()
    return format(to_amount(value, currency), "f")


def text(value):
    """A text of the shop's as the books can keep it."""
    if not isinstance(value, str) or "\x00" in value:
        raise unreadable()
    return value


def sku(value):
    # The shop gives none for a line whose product is deleted.
    return None if value is None else text(value)


def storable(row):
    """Refuse a row that cannot be written down, while it can still be set aside by its number."""
    encoded(row["details"]).encode()
    return row


def gmt(stamp):
    """A time of change in one form, GMT with no zone, as the shop is asked."""
    when = datetime.fromisoformat(stamp)
    return when if when.tzinfo is None else when.astimezone(timezone.utc).replace(tzinfo=None)


def books_zone(ctx):
    return (ctx.extra or {}).get("time_zone")


def books_day(stamp, zone):
    """The day in the books' time zone of a time the shop reports in GMT."""
    when = datetime.fromisoformat(stamp)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(ZoneInfo(zone) if zone else timezone.utc).date()


def parse_order(raw, zone):
    """Keep only the accounting inputs. Buyer addresses and checkout credentials stay at the shop."""
    currency = raw["currency"]
    when = books_day(raw["date_created_gmt"], zone)
    paid_day = books_day(raw["date_paid_gmt"], zone).isoformat() if raw["date_paid_gmt"] else None
    status = text(raw["status"])
    labels = {identifier(line["rate_id"]): text(line["label"]) for line in raw["tax_lines"]}

    def taxes(line):
        return [labels[identifier(tax["id"])] for tax in line["taxes"]]

    items = []
    for line in raw["line_items"]:
        quantity = identifier(line["quantity"])
        items.append({"sku": sku(line["sku"]), "quantity": quantity, "subtotal": money(line["subtotal"], currency),
                      "net": money(line["total"], currency), "taxes": taxes(line)})
    shipping = [{"amount": money(line["total"], currency), "taxes": taxes(line)} for line in raw["shipping_lines"]]
    total = money(raw["total"], currency)
    coupon_discount = sum((Decimal(money(coupon["discount"], currency)) for coupon in raw["coupon_lines"]), Decimal(0))
    return {"shop_id": identifier(raw["id"]), "day": when, "currency": currency, "shop_total": Decimal(total),
            "details": {"status": status, "items": items, "shipping": shipping, "discount": money(raw["discount_total"], currency),
                        "coupon_discount": format(coupon_discount, "f"), "paid": total if paid_day else None,
                        "paid_day": paid_day}}


def read(ctx, host, path, params=None, *, gone=None):
    """The shop's answer. With `gone`, the shop's codes for not having the one thing asked for, an answer that is
    no use for that thing alone raises Unread, and None says the shop no longer has it."""
    try:
        with outside.for_books(ctx.conn):
            answer = connector_call.call("shop_link", "shop_link_key", "GET", f"https://{host}{path}",
                                         auth="basic", params=params)
    except Refusal as exc:
        # An error of the shop's own, or a body that is no JSON. A gateway, a redirect or no answer
        # at all concerns the whole shop.
        status = getattr(exc, "http_status", 0)
        if gone and (status == 500 or 200 <= status <= 299):
            raise Unread from None
        raise
    code = answer.data.get("code") if isinstance(answer.data, dict) else None
    if gone and answer.status == 404 and code in gone:
        return None
    refusal = connector_call.refusal_for(answer)
    if refusal:
        # `rest_no_route` says the shop's interface is off.
        if gone and answer.status not in WHOLE_SHOP and code != "rest_no_route":
            raise Unread("unreadable" if answer.data is None else "refused", answered=answer.data is not None)
        refusal.http_status = answer.status
        raise refusal
    return answer.data


def whole_order(raw, host, zone):
    """One order's row and the refunds it lists."""
    row = parse_order(raw, zone)
    row["details"]["host"] = host
    storable(row)
    refunds = [{"order_id": row["shop_id"], "id": identifier(refund["id"]), "currency": row["currency"]}
               for refund in raw["refunds"]]
    return row, refunds


def listed_refunds(raw, order_id):
    """The refunds of an unreadable order that can still be named, so that they are not lost with it."""
    currency, listed = raw.get("currency"), raw.get("refunds")
    if not isinstance(currency, str) or currency not in MINOR_UNITS or not isinstance(listed, list):
        return []
    found = []
    for refund in listed:
        try:
            found.append({"order_id": order_id, "id": identifier(refund["id"]), "currency": currency})
        except (KeyError, TypeError, Refusal):
            continue
    return found


# What a broken order raises while it is read.
BROKEN = (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, Refusal)


def orders(ctx, host, params):
    """The rows of one page, the refunds they list, when each order was changed, and the numbers of the orders
    that could not be read. An order with no readable number cannot be set aside, so its page is refused."""
    data = read(ctx, host, ORDER_PATH, params)
    if not isinstance(data, list) or len(data) > 100:
        raise unreadable()
    rows, refunds, modified, unread, undated = [], [], [], [], []
    for raw in data:
        try:
            order_id = identifier(raw["id"])
        except BROKEN:
            raise unreadable() from None
        try:
            changed = gmt(raw["date_modified_gmt"])
            modified.append((changed, order_id))
        except (KeyError, TypeError, ValueError, OverflowError):
            changed = None
            undated.append(order_id)
        try:
            if changed is None:
                raise unreadable()
            row, listed = whole_order(raw, host, books_zone(ctx))
        except BROKEN:
            unread.append(order_id)
            refunds.extend(listed_refunds(raw, order_id))
            continue
        rows.append(row)
        refunds.extend(listed)
    # The next page starts from the change times: a full page needs at least one.
    if len(data) == 100 and not modified:
        raise unreadable()
    if undated and modified:
        modified.extend((max(stamp for stamp, _ in modified), key) for key in undated)
    return rows, refunds, modified, unread


def order(ctx, host, order_id):
    """One order asked for by its number: its row and its refunds, or None when the shop no longer has it."""
    raw = read(ctx, host, f"{ORDER_PATH}/{order_id}", {"_fields": ORDER_FIELDS}, gone=NO_SUCH_ORDER)
    if raw is None:
        return None
    try:
        if identifier(raw["id"]) != order_id:
            raise unreadable()
        return whole_order(raw, host, books_zone(ctx))
    except BROKEN:
        raise Unread(answered=True) from None


def given(line, key, currency):
    """A figure of a refund line without its sign, or None when the shop did not give it."""
    if not isinstance(line, dict):
        raise unreadable()
    value = line.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise unreadable()
    return format(abs(to_amount(value, currency, allow_negative=True)), "f")


def added(figures):
    """What the figures add up to as text, or None when one of them is missing."""
    figures = list(figures)
    if any(figure is None for figure in figures):
        return None
    return format(sum(map(Decimal, figures), Decimal(0)), "f")


def refund(ctx, host, source):
    order_id, refund_id = source["order_id"], source["id"]
    raw = read(ctx, host, f"{ORDER_PATH}/{order_id}/refunds/{refund_id}", gone=NO_SUCH_REFUND)
    if raw is None:
        return None
    try:
        if identifier(raw["id"]) != refund_id:
            raise unreadable()
        currency = source["currency"]
        total = to_amount(raw["amount"], currency)
        items = []
        for line in raw["line_items"]:
            quantity = line["quantity"]
            if quantity:
                items.append({"sku": sku(line["sku"]), "quantity": identifier(abs(quantity)),
                              "net": given(line, "total", currency), "tax": given(line, "total_tax", currency)})
        details = {"host": host, "order_id": order_id, "items": items}
        # The shop's own figures for postage and fees, as it gives them. A reply with no postage line says nothing.
        postage = [{"net": given(line, "total", currency), "tax": given(line, "total_tax", currency)}
                   for line in raw.get("shipping_lines") or []]
        if postage:
            details["postage"] = {"net": added(line["net"] for line in postage),
                                  "tax": added(line["tax"] for line in postage)}
        fees = [{"net": given(line, "total", currency), "tax": given(line, "total_tax", currency)}
                for line in raw.get("fee_lines") or []]
        if fees:
            details["fees"] = {"net": added(line["net"] for line in fees), "tax": added(line["tax"] for line in fees)}
        return storable({"shop_id": refund_id, "day": books_day(raw["date_created_gmt"], books_zone(ctx)),
                         "currency": currency, "shop_total": total, "details": details})
    except BROKEN:
        raise Unread(answered=True) from None
