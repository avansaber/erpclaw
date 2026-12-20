"""Read WooCommerce orders through the key for the approved host."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from erpclaw_core import connector_call, outside
from erpclaw_core.common import Refusal
from erpclaw_core.money import to_amount

ORDER_PATH = "/wp-json/wc/v3/orders"
# The shop's own codes for a refund it does not have. A 404 without one of them can come from a
# route that is off or from a layer in front of the shop, and says nothing about the refund.
NO_SUCH_REFUND = ("woocommerce_rest_invalid_order_refund_id", "woocommerce_rest_shop_order_refund_invalid_id")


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
    status = raw["status"]
    if not isinstance(status, str):
        raise unreadable()
    labels = {identifier(line["rate_id"]): line["label"] for line in raw["tax_lines"]}

    def taxes(line):
        return [labels[identifier(tax["id"])] for tax in line["taxes"]]

    items = []
    for line in raw["line_items"]:
        quantity = identifier(line["quantity"])
        items.append({"sku": line["sku"], "quantity": quantity, "subtotal": money(line["subtotal"], currency),
                      "net": money(line["total"], currency), "taxes": taxes(line)})
    shipping = [{"amount": money(line["total"], currency), "taxes": taxes(line)} for line in raw["shipping_lines"]]
    total = money(raw["total"], currency)
    coupon_discount = sum((Decimal(money(coupon["discount"], currency)) for coupon in raw["coupon_lines"]), Decimal(0))
    return {"shop_id": identifier(raw["id"]), "day": when, "currency": currency, "shop_total": Decimal(total),
            "details": {"status": status, "items": items, "shipping": shipping, "discount": money(raw["discount_total"], currency),
                        "coupon_discount": format(coupon_discount, "f"), "paid": total if paid_day else None,
                        "paid_day": paid_day}}


def read(ctx, host, path, params=None, *, missing_ok=False):
    with outside.for_books(ctx.conn):
        answer = connector_call.call("shop_link", "shop_link_key", "GET", f"https://{host}{path}",
                                     auth="basic", params=params)
    if (missing_ok and answer.status == 404 and isinstance(answer.data, dict)
            and answer.data.get("code") in NO_SUCH_REFUND):
        return None
    refusal = connector_call.refusal_for(answer)
    if refusal:
        raise refusal
    return answer.data


def orders(ctx, host, params):
    data = read(ctx, host, ORDER_PATH, params)
    if not isinstance(data, list) or len(data) > 100:
        raise unreadable()
    try:
        rows = []
        refunds = []
        modified = []
        for raw in data:
            modified.append((datetime.fromisoformat(raw["date_modified_gmt"]), identifier(raw["id"])))
            row = parse_order(raw, books_zone(ctx))
            row["details"]["host"] = host
            rows.append(row)
            for refund in raw["refunds"]:
                refunds.append({"order_id": row["shop_id"], "id": identifier(refund["id"]),
                                "currency": row["currency"]})
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        raise unreadable() from None
    return rows, refunds, modified


def refund(ctx, host, source):
    order_id, refund_id = source["order_id"], source["id"]
    raw = read(ctx, host, f"{ORDER_PATH}/{order_id}/refunds/{refund_id}", missing_ok=True)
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
                items.append({"sku": line["sku"], "quantity": identifier(abs(quantity))})
        return {"shop_id": refund_id, "day": books_day(raw["date_created_gmt"], books_zone(ctx)),
                "currency": currency, "shop_total": total,
                "details": {"host": host, "order_id": order_id, "items": items}}
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        raise unreadable() from None
