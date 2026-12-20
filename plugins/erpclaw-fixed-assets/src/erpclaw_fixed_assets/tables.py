"""Categories and registered costs, including the history of released claims."""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, String, Table, Text, UniqueConstraint, text)

from erpclaw_core.db import Runtime, metadata


def company_link(column, target):
    return ForeignKeyConstraint(["company_id", column], [target + ".company_id", target + ".id"])


category = Table(
    "fa_category", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(60), nullable=False), Column("name_key", Text, nullable=False),
    Column("cost_account_id", String(36), nullable=False),
    Column("accumulated_account_id", String(36), nullable=False),
    Column("depreciation_account_id", String(36), nullable=False),
    Column("method", String(24), nullable=False), Column("life_months", Integer, nullable=False),
    Column("yearly_rate", Text),
    Column("gain_loss_account_id", String(36)),  # last, where its migration appended it
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "name_key"),
    company_link("cost_account_id", "account"), company_link("accumulated_account_id", "account"),
    company_link("depreciation_account_id", "account"),
    ForeignKeyConstraint(["company_id", "gain_loss_account_id"], ["account.company_id", "account.id"],
                         name="fk_fa_category_gain_loss"),
    CheckConstraint("life_months BETWEEN 1 AND 600"),
    info={"owner": "fixed_assets", "runtime": Runtime(insert=True, update=("name", "name_key", "cost_account_id",
        "accumulated_account_id", "depreciation_account_id", "gain_loss_account_id", "method", "life_months",
        "yearly_rate"))},
)

asset = Table(
    "fa_asset", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False), Column("name", String(100), nullable=False),
    Column("category_id", String(36), nullable=False), Column("cost_account_id", String(36), nullable=False),
    Column("cost", Text, nullable=False), Column("source_document", Text, nullable=False),
    Column("source_posting_id", String(36), nullable=False), Column("source_line", Integer, nullable=False),
    Column("ledger_line", Integer, nullable=False), Column("in_use_date", Date, nullable=False),
    Column("method", String(24), nullable=False), Column("life_months", Integer, nullable=False),
    Column("residual", Text, nullable=False), Column("yearly_rate", Text),
    Column("tag_value_id", String(36), nullable=False), Column("status", String(16), nullable=False),
    Column("removed_on", Date), Column("removed_by", Text),
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "number"),
    UniqueConstraint("company_id", "tag_value_id"), company_link("category_id", "fa_category"),
    company_link("cost_account_id", "account"), company_link("tag_value_id", "dimension_value"),
    company_link("source_posting_id", "posting"),
    ForeignKeyConstraint(["source_posting_id", "ledger_line"], ["ledger_entry.posting_id", "ledger_entry.line_no"]),
    CheckConstraint("life_months BETWEEN 1 AND 600"),
    CheckConstraint("status IN ('registered', 'removed', 'disposed')", name="ck_fa_asset_status"),
    Index("uq_fa_registered_line", "company_id", "source_posting_id", "ledger_line", unique=True,
          postgresql_where=text("status = 'registered'")),
    info={"owner": "fixed_assets", "runtime": Runtime(insert=True, update=("name", "in_use_date", "method",
        "life_months", "residual", "yearly_rate", "status", "removed_on", "removed_by"))},
)

schedule_line = Table(
    "fa_schedule_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("asset_id", String(36), nullable=False), Column("line_no", Integer, nullable=False),
    Column("date", Date, nullable=False), Column("amount", Text, nullable=False),
    Column("status", String(16), nullable=False), Column("posting_id", String(36)),
    Column("reversal_posting_id", String(36)), Column("replaces_id", String(36), unique=True),
    Column("frozen", Boolean, nullable=False, default=False),
    UniqueConstraint("company_id", "id"), company_link("asset_id", "fa_asset"),
    company_link("posting_id", "posting"), company_link("reversal_posting_id", "posting"),
    company_link("replaces_id", "fa_schedule_line"), CheckConstraint("line_no > 0"),
    CheckConstraint("status IN ('planned', 'posted', 'reversed', 'void')"),
    Index("uq_fa_active_month", "company_id", "asset_id", "date", unique=True,
          postgresql_where=text("status IN ('planned', 'posted')")),
    info={"owner": "fixed_assets", "runtime": Runtime(insert=True, update=("status", "posting_id",
        "reversal_posting_id", "frozen"))},
)

disposal = Table(
    "fa_disposal", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("asset_id", String(36), nullable=False),
    Column("kind", String(16), nullable=False), Column("disposal_date", Date, nullable=False),
    Column("posting_id", String(36), nullable=False), Column("reversal_posting_id", String(36)),
    Column("status", String(16), nullable=False),
    Column("cost", Text, nullable=False), Column("accumulated", Text, nullable=False),
    Column("book_value", Text, nullable=False), Column("gain_loss", Text, nullable=False),
    Column("proceeds", Text, nullable=False), Column("proceeds_account_id", String(36)),
    Column("proceeds_posting_id", String(36)), Column("proceeds_line", Integer),
    Column("gain_loss_account_id", String(36)),
    Column("reversal_date", Date),
    UniqueConstraint("company_id", "id"), company_link("asset_id", "fa_asset"),
    company_link("posting_id", "posting"), company_link("reversal_posting_id", "posting"),
    company_link("proceeds_posting_id", "posting"), company_link("proceeds_account_id", "account"),
    company_link("gain_loss_account_id", "account"),
    CheckConstraint("kind IN ('sell', 'scrap')"), CheckConstraint("status IN ('active', 'reversed')"),
    Index("uq_fa_active_disposal", "company_id", "asset_id", unique=True,
          postgresql_where=text("status = 'active'")),
    Index("uq_fa_proceeds_claim", "company_id", "proceeds_posting_id", "proceeds_line", unique=True,
          postgresql_where=text("status = 'active' AND proceeds_posting_id IS NOT NULL")),
    info={"owner": "fixed_assets", "runtime": Runtime(insert=True, update=("status", "reversal_posting_id",
        "reversal_date"))},
)

disposal_line = Table(
    "fa_disposal_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("disposal_id", String(36), nullable=False),
    Column("schedule_line_id", String(36), nullable=False),
    Column("is_part", Boolean, nullable=False, default=False),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "disposal_id", "schedule_line_id"),
    company_link("disposal_id", "fa_disposal"), company_link("schedule_line_id", "fa_schedule_line"),
    info={"owner": "fixed_assets", "runtime": Runtime(insert=True)},
)

TABLES = [category, asset, schedule_line, disposal, disposal_line]
