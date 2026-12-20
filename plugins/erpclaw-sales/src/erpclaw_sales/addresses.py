"""Sales customer addresses: the address table and its action.

Moved from `send.py` (the table) and `__init__.py` (the action). A customer
has at most one address of each kind, `billing` and `shipping`, side by side;
every read names its kind. The plan, preview, read set, commit and replay of
`set_billing_address` take the kind, so the shipping address shares them.
"""
from __future__ import annotations

import hashlib

from pydantic import Field
from sqlalchemy import (CheckConstraint, Column, ForeignKey, ForeignKeyConstraint, String, Table, UniqueConstraint,
                        select)

from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import Runtime, metadata
from erpclaw_core.masters import customer_label, find_customer
from erpclaw_core.outcomes import committed_result

from . import addresses as ad  # this module: the grants scanner resolves a table only as a module attribute


# ---------------------------------------------------------------- billing address (the migration makes it)
# One row per customer and kind (`billing` or `shipping`), set by
# `set_billing_address` below for the billing kind. Moved out of `send.py`.
customer_address = Table(
    "sales_customer_address", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("address_line1", String(200), nullable=True),
    Column("address_line2", String(200), nullable=True),
    Column("city", String(100), nullable=True),
    Column("postcode", String(20), nullable=True),
    Column("country", String(2), nullable=True),
    Column("kind", String(8), nullable=False, server_default="billing"),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_sales_customer_address_customer"),
    UniqueConstraint("company_id", "id", name="uq_sales_customer_address_company_id"),
    UniqueConstraint("company_id", "customer_id", "kind", name="uq_sales_customer_address_customer"),
    CheckConstraint("kind in ('billing','shipping')", name="ck_sales_customer_address_kind"),
    info={"owner": "sales", "runtime": Runtime(
        insert=True, update=("address_line1", "address_line2", "city", "postcode", "country"))},
)


BILLING_COLUMNS = ("address_line1", "address_line2", "city", "postcode", "country")
# The audit action of each kind's commit: the name of the action that sets it.
ADDRESS_ACTIONS = {"billing": "set_billing_address", "shipping": "set_ship_to_address"}


def address_text(address: dict) -> str:
    """One text for an address: line 1, line 2 when set, city, postcode, country, joined by ', '."""
    return ", ".join(part for part in (
        address.get("address_line1"), address.get("address_line2"), address.get("city"),
        address.get("postcode"), address.get("country")) if part)


def shipping_row(ctx: Ctx, customer_id: str) -> dict | None:
    """The customer's shipping address row, None when none is set."""
    row = ctx.conn.execute(select(ad.customer_address).where(
        ad.customer_address.c.company_id == ctx.company_id,
        ad.customer_address.c.customer_id == customer_id,
        ad.customer_address.c.kind == "shipping")).mappings().first()
    return dict(row) if row is not None else None


class SetBillingAddress(Input):
    """A customer's billing address for the documents: the customer
    actions have no place for it (core never writes a sales table), so it is
    an action of its own. Each field left out keeps its stored value."""
    customer: str = Field(description="Customer name exactly as the owner said it.", max_length=200)
    address_line1: str | None = Field(
        default=None, min_length=1, max_length=200, description="The first line of the billing address.")
    address_line2: str | None = Field(
        default=None, min_length=1, max_length=200, description="The second line of the billing address.")
    city: str | None = Field(
        default=None, min_length=1, max_length=100, description="The city of the billing address.")
    postcode: str | None = Field(
        default=None, min_length=1, max_length=20, description="The postcode of the billing address.")
    country: str | None = Field(
        default=None, min_length=1,
        description="The 2-letter country code of the billing address, e.g. US.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Setting a billing address posts nothing, so it takes no date."""
        return True


def _billing_plan(ctx: Ctx, inp: SetBillingAddress, *, kind: str = "billing") -> tuple[dict, dict | None, dict]:
    """The customer (matched by name, with choices when nothing fits), its
    stored address row of the kind if any, and the address the books will hold: each sent
    field stripped (the country uppercased to its 2-letter code), each missing
    field kept."""
    cust = find_customer(ctx, inp.customer)
    row = ctx.conn.execute(select(ad.customer_address).where(
        ad.customer_address.c.company_id == ctx.company_id,
        ad.customer_address.c.customer_id == cust["id"],
        ad.customer_address.c.kind == kind)).mappings().first()
    stored = dict(row) if row is not None else None
    resolved = {column: (stored[column] if stored is not None else None) for column in BILLING_COLUMNS}
    for column in BILLING_COLUMNS:
        sent = getattr(inp, column)
        if sent is None:
            continue
        sent = sent.strip()
        if not sent:
            raise Refusal(f"The {kind} {column.replace('_', ' ')} must not be blank.",
                          "invalid_field", field=column)
        resolved[column] = sent
    if resolved["country"] is not None:
        country = resolved["country"].strip().upper()
        if len(country) != 2 or not country.isascii() or not country.isalpha():
            raise Refusal("Give the country as a 2-letter code, e.g. US.", "country_bad", field="country")
        resolved["country"] = country
    if resolved["address_line1"] is None:
        raise Refusal(f"Give the first line of the {kind} address.", "address_line1_missing",
                      field="address_line1")
    return cust, stored, resolved


def preview_billing_address(ctx: Ctx, inp: SetBillingAddress, *, kind: str = "billing") -> Preview:
    cust, _stored, resolved = _billing_plan(ctx, inp, kind=kind)
    sh = Shown(ctx.currency)
    sh.line("Customer", customer_label(ctx, cust))
    address = "; ".join(part for part in (resolved["address_line1"], resolved["address_line2"]) if part)
    sh.line("Address", address)
    sh.line("City", resolved["city"] or "not given")
    sh.line("Postcode", resolved["postcode"] or "not given")
    sh.line("Country", resolved["country"] or "not given")
    sh.book("Nothing is posted.")
    sh.title(f"Set the {kind} address of {cust['name']}")
    # The billing token keeps its parts; another kind adds its name, so one address of two kinds gives two tokens.
    named = () if kind == "billing" else (kind,)
    token = hashlib.sha256("|".join(
        str(part) for part in (ctx.company_id, cust["id"], *named, *(resolved[column] for column in BILLING_COLUMNS))
    ).encode()).hexdigest()
    return Preview(sh.card(), token)


def read_set_billing_address(ctx: Ctx, inp: SetBillingAddress, *, kind: str = "billing") -> list[tuple[str, str]]:
    cust, stored, _resolved = _billing_plan(ctx, inp, kind=kind)
    rows = [("company", ctx.company_id), ("party", cust["id"])]
    if stored is not None:
        rows.append(("sales_customer_address", stored["id"]))
    return rows


def _billing_result(name: str, kind: str = "billing") -> Result:
    return Result(f"Saved the {kind} address of {name}.", {"customer": name})


def commit_billing_address(ctx: Ctx, inp: SetBillingAddress, key: str, *, kind: str = "billing") -> Result:
    cust, stored, resolved = _billing_plan(ctx, inp, kind=kind)
    if stored is None:
        bid = new_id()
        ctx.conn.execute(ad.customer_address.insert().values(
            id=bid, company_id=ctx.company_id, customer_id=cust["id"], kind=kind,
            address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
            city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"]))
        audit(ctx, ADDRESS_ACTIONS[kind], "sales_customer_address", bid,
              detail={"customer": cust["name"], **resolved})
    else:
        ctx.conn.execute(ad.customer_address.update().where(
            ad.customer_address.c.id == stored["id"]).values(
                address_line1=resolved["address_line1"], address_line2=resolved["address_line2"],
                city=resolved["city"], postcode=resolved["postcode"], country=resolved["country"]))
        audit(ctx, ADDRESS_ACTIONS[kind], "sales_customer_address", stored["id"],
              detail={"customer": cust["name"], **resolved})
    return _billing_result(cust["name"], kind)


def billing_by_key(ctx: Ctx, key: str, *, kind: str = "billing") -> Result | None:
    """A committed address by its operation key, from its outcome row (address rows carry no key). The key names
    one card, so each kind replays the same way."""
    return committed_result(ctx, key)


# ---------- contracts (moved with the actions; registration finds this module) ----------

SET_BILLING_ADDRESS = WriteContract(
    "set_billing_address", "sales", "write",
    "Set a customer's billing address for the documents.",
    SetBillingAddress, preview=preview_billing_address, commit=commit_billing_address,
    find_by_operation_key=billing_by_key, read_set=read_set_billing_address, amounts=(),
    moves_money=False, policy_class="routine", no_date_reason={"en": "Setting a billing address posts nothing."})

CONTRACTS = [SET_BILLING_ADDRESS]
