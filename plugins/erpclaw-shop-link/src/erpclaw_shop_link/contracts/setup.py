"""Choose the customer and accounts that shop rows use."""
from datetime import date
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import check_not_in_use, find_account
from erpclaw_core.common import Refusal
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import find_customer
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import call_service

from .. import tables as t

Name = Annotated[str, Field(min_length=1, max_length=200)]


class Setup(Input):
    kind: Literal["woocommerce"]
    customer: Name
    clearing_account: Name
    shipping_account: Name
    tax_map: dict[Name, Name] = Field(max_length=10, description=(
        "Each tax of the shop's orders as the shop names it (the name on its orders, which is not always the name "
        "of the tax in these books) on the left, and the tax of these books it means on the right, e.g. "
        "{\"VAT\": \"VAT 20%\"}. Ask the owner for the names the shop uses. A shop name that is not here holds "
        "its orders."))
    first_order_date: date

    def takes_no_date(self, ctx):
        return True


def plan(ctx, inp):
    host = ctx.conn.scalar(select(m.plugin_install.c.person_host).where(
        m.plugin_install.c.name == "shop_link", m.plugin_install.c.status == "installed"))
    if not host:
        raise Refusal("Name your shop host on the switch-on card.")
    customer = find_customer(ctx, inp.customer)
    read = [("plugin_install", "shop_link"), ("party", customer["id"]), (t.setting.name, ctx.company_id)]
    values = {"customer_id": customer["id"], "first_order_date": inp.first_order_date,
              "host": host, "tax_map": t.encoded(inp.tax_map)}
    selected = []
    for field, use, role, root, side, source in (
            ("clearing_id", "clearing account", "provider_clearing", "asset", "debit", inp.clearing_account),
            ("shipping_id", "shipping income account", None, "income", "credit", inp.shipping_account)):
        acc = find_account(ctx, source)
        if (acc["is_group"] or acc["frozen"] or (role and acc["account_type"] != role)
                or (acc["root_type"], acc["normal_side"]) != (root, side)):
            raise Refusal(f"{source} cannot be the {use}.", "shop_account_kind")
        if role:
            # Online payments may already use this account: shop money would mix with its money.
            # Other settings only name the account to post to it, as a map or a bank rule does.
            check_not_in_use(ctx, acc, tables=("pay_setting",))
            read.append(("account_role", role))
        values[field] = acc["id"]
        read.append(("account", acc["id"]))
        selected.append((use.capitalize(), f"{acc['number']} {acc['name']}"))
    # Resolve each tax through the same sales path used on the imported invoice.
    # A unit account line gives the preview a taxable base without issuing goods or a number.
    for name in sorted(set(inp.tax_map.values())):
        fields = {"customer_id": customer["id"], "lines": [
            {"account_id": values["shipping_id"], "amount": "1", "note": "Shipping", "taxes": [name]}]}
        try:
            checked = call_service(ctx, "shop_link", "sales.preview_make_invoice", fields)
        except Refusal as exc:
            if exc.code == "tax_unknown":
                raise Refusal(f"{name} is not a tax in these books.", "shop_tax_unknown") from None
            raise
        if not any(table == "tax_rate" for table, key in checked["read_set"]):
            raise Refusal("The shop customer's invoice preview could not verify the mapped tax.")
        read.extend(map(tuple, checked["read_set"]))
    return values, selected, read


def preview(ctx, inp):
    values, accounts, _ = plan(ctx, inp)
    shown = Shown(ctx.currency)
    shown.title("Set up the online shop")
    shown.line("WooCommerce shop", values["host"])
    shown.line("Customer", inp.customer)
    for use, account in accounts:
        shown.line(use, account)
    shown.line("First order date", inp.first_order_date.isoformat())
    for label, name in inp.tax_map.items():
        shown.line(label, name)
    shown.line("Refunds", "A refund posts its goods and the postage the shop names. A refund of an amount only, "
               "or of a fee, is not posted. Record it yourself.")
    shown.line("Earlier orders", "Refunds already waiting are still read. New refunds of orders before the "
               "first order date are not fetched. Record them yourself.")
    shown.line("Payouts", "This app does not post the shop's payouts or fees. Record them yourself.")
    return Preview(shown.card(), state_token(values))


def commit(ctx, inp, key):
    values, _, _ = plan(ctx, inp)
    if ctx.conn.scalar(select(t.setting.c.id).where(t.setting.c.id == ctx.company_id)) is None:
        ctx.conn.execute(t.setting.insert().values(id=ctx.company_id, company_id=ctx.company_id, **values))
    else:
        ctx.conn.execute(t.setting.update().where(t.setting.c.id == ctx.company_id).values(
            customer_id=values["customer_id"], clearing_id=values["clearing_id"],
            shipping_id=values["shipping_id"], first_order_date=inp.first_order_date,
            tax_map=values["tax_map"], host=values["host"]))
    return Result(f"Set up the online shop at {values['host']}.", inp.model_dump(mode="json"))


SETUP = WriteContract("set_up_shop", "shop_link", "write", "Set up the customer, accounts and taxes for a WooCommerce shop.",
                      Setup, preview=preview, commit=commit, read_set=lambda ctx, inp: plan(ctx, inp)[2],
                      find_by_operation_key=lambda ctx, key: committed_result(ctx, key, contract="set_up_shop"),
                      moves_money=False, policy_class="ask",
                      no_date_reason={"en": "shop settings take effect when approved."})
