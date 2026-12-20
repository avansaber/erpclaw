"""Shop settings, fetch position and rows awaiting the owner's approval."""
import json

from sqlalchemy import (CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint,
                        Integer, String, Table, Text, UniqueConstraint, func)
from erpclaw_core.db import MoneyText, Runtime, metadata, scale_check


def encoded(data):
    """Stable text for nested shop data in a books backup."""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def owned(name, *columns, update):
    return Table(name, metadata, Column("id", String(36), primary_key=True),
                 Column("company_id", String(36), ForeignKey("company.id"), nullable=False), *columns,
                 info={"owner": "shop_link", "runtime": Runtime(insert=True, update=update)})


ACCOUNT_FIELDS = ("clearing_id", "shipping_id")
SETTING_FIELDS = ("customer_id", *ACCOUNT_FIELDS, "tax_map", "first_order_date", "host")
setting = owned("shop_setting",
                Column("customer_id", String(36), nullable=False),
                *(Column(name, String(36), nullable=False) for name in ACCOUNT_FIELDS),
                Column("tax_map", Text, nullable=False), Column("first_order_date", Date, nullable=False),
                Column("host", String(253), nullable=False), UniqueConstraint("company_id"),
                ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"]),
                *(ForeignKeyConstraint(["company_id", name], ["account.company_id", "account.id"])
                  for name in ACCOUNT_FIELDS), update=SETTING_FIELDS)


def staged(kind, *extra, result_fields=()):
    name = f"shop_staged_{kind}"
    return owned(name, Column("shop_id", String(200), nullable=False),
                 Column("day", Date, nullable=False), Column("currency", String(3), nullable=False),
                 Column("shop_total", MoneyText, nullable=False), Column("books_total", MoneyText),
                 Column("details", Text, nullable=False),
                 Column("state", String(8), nullable=False, server_default="staged"),
                 Column("reason", String(64)), Column("message", String(500)),
                 Column("fetched_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
                 *extra, UniqueConstraint("company_id", "shop_id"),
                 CheckConstraint("state in ('staged','held','posted','closed')"),
                 CheckConstraint(scale_check("shop_total", "currency")),
                 CheckConstraint(scale_check("books_total", "currency")),
                 update=("state", "reason", "message", *result_fields))


order = staged("order", Column("invoice", String(40)), Column("payment", String(40)),
               Column("paid_into", String(36)),
               result_fields=("day", "currency", "shop_total", "details", "books_total", "invoice", "payment",
                              "paid_into"))
refund = staged("refund", Column("credit_note", String(40)), Column("refund_number", String(40)),
                result_fields=("books_total", "credit_note", "refund_number"))
ROWS = {"order": order, "refund": refund}

fetch_day = owned("shop_fetch_day", Column("day", Date, nullable=False), Column("requests", Integer, nullable=False),
                  Column("position", Text), UniqueConstraint("company_id", "day"),
                  CheckConstraint("requests between 1 and 4"), update=("requests", "position"))
TABLES = (setting, order, refund, fetch_day)
