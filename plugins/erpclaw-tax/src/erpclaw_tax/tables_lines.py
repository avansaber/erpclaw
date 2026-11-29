"""Tables owned by the tax plugin for computed lines (tax_0002): the link from an
owning line to its taxes, and the base/tax report rows.

A line may carry a list of taxes: ``tax_line_tax`` holds one row per
(line, tax), in the shape of Tryton's ``InvoiceLineTax``. The owning line id
is kept as the owning plugin returned it, a plain string sales and bills
never read back, the way sales keeps stock ids as plain strings: there is no
key into a sales or bills table. ``tax_line`` holds one ``base`` row and one
``tax`` row per (line, tax): the base row carries the taxable base in both
columns, the tax row carries the base and the tax amount, so each kind sums
on its own. Credit notes store negative rows. Both tables are insert-only.
"""
from sqlalchemy import (CheckConstraint, Column, Date, ForeignKeyConstraint, Integer, String, Table,
                        UniqueConstraint)

from erpclaw_core.db import MoneyText, Runtime, metadata, scale_check

tax_line = Table(
    "tax_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("voucher_type", String(40), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("tax_rate_id", String(36), nullable=False),
    Column("kind", String(4), nullable=False),
    Column("currency", String(3), nullable=False),
    Column("base", MoneyText, nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("direction", String(3), nullable=False),
    Column("posting_date", Date, nullable=False),
    ForeignKeyConstraint(["company_id"], ["company.id"], name="fk_tax_line_company"),
    ForeignKeyConstraint(["company_id", "tax_rate_id"], ["tax_rate.company_id", "tax_rate.id"],
                         name="fk_tax_line_tax_rate"),
    ForeignKeyConstraint(["currency"], ["currency.code"], name="fk_tax_line_currency"),
    UniqueConstraint("company_id", "id", name="uq_tax_line_company_id"),
    UniqueConstraint("voucher_type", "voucher_id", "line_no", "tax_rate_id", "kind",
                     name="uq_tax_line_row"),
    CheckConstraint("kind in ('base','tax')", name="ck_tax_line_kind"),
    CheckConstraint("direction in ('in','out')", name="ck_tax_line_direction"),
    CheckConstraint("line_no >= 1", name="ck_tax_line_no"),
    CheckConstraint(scale_check("base", "currency"), name="ck_tax_line_base_scale"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_tax_line_amount_scale"),
)

tax_line_tax = Table(
    "tax_line_tax", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("owner_type", String(24), nullable=False),
    Column("owner_line_id", String(36), nullable=False),
    Column("tax_rate_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id"], ["company.id"], name="fk_tax_line_tax_company"),
    ForeignKeyConstraint(["company_id", "tax_rate_id"], ["tax_rate.company_id", "tax_rate.id"],
                         name="fk_tax_line_tax_tax_rate"),
    UniqueConstraint("company_id", "id", name="uq_tax_line_tax_company_id"),
    UniqueConstraint("owner_line_id", "tax_rate_id", name="uq_tax_line_tax_link"),
    CheckConstraint("owner_type in ('sales_invoice_line','sales_credit_note_line','bill_line')",
                    name="ck_tax_line_tax_owner"),
)

# Ownership is a mark on each table (plugin interface: not inferred from import order).
tax_line.info["owner"] = "tax"
# insert, and delete only for a voucher with no posting (a draft's rows go with the draft); never updated
tax_line.info["runtime"] = Runtime(insert=True, delete=True)
tax_line_tax.info["owner"] = "tax"
tax_line_tax.info["runtime"] = Runtime(insert=True, delete=True)
