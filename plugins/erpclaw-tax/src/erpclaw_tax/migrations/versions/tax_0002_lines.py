"""the tax link and report rows: one row per (line, tax), and base/tax rows per line

Revision ID: tax_0002
Revises: tax_0001
Create Date: 2026-11-17
Data class: schema

A line may carry a list of taxes: `tax_line_tax` holds one row per
(line, tax), with the owning line id as a plain string and no key into a
sales or bills table. `tax_line` holds one `base` row and one `tax` row per
(line, tax). Both tables are insert-only, with the same immutable triggers
as the sales documents: tax rows are never updated or deleted. No
downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check

revision = 'tax_0002'
down_revision = 'tax_0001'
branch_labels = None
depends_on = None
creates = ('tax_line', 'tax_line_tax')

TABLES = ('tax_line', 'tax_line_tax')


def _tables() -> None:
    op.create_table('tax_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('voucher_type', sa.String(length=40), nullable=False),
        sa.Column('voucher_id', sa.String(length=36), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('tax_rate_id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=4), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('base', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('direction', sa.String(length=3), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id'], name='fk_tax_line_company'),
        sa.ForeignKeyConstraint(['company_id', 'tax_rate_id'], ['tax_rate.company_id', 'tax_rate.id'],
                                name='fk_tax_line_tax_rate'),
        sa.ForeignKeyConstraint(['currency'], ['currency.code'], name='fk_tax_line_currency'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tax_line_company_id'),
        sa.UniqueConstraint('voucher_type', 'voucher_id', 'line_no', 'tax_rate_id', 'kind',
                            name='uq_tax_line_row'),
        sa.CheckConstraint("kind in ('base','tax')", name='ck_tax_line_kind'),
        sa.CheckConstraint("direction in ('in','out')", name='ck_tax_line_direction'),
        sa.CheckConstraint('line_no >= 1', name='ck_tax_line_no'),
        sa.CheckConstraint(scale_check('base', 'currency'), name='ck_tax_line_base_scale'),
        sa.CheckConstraint(scale_check('amount', 'currency'), name='ck_tax_line_amount_scale'),
    )
    op.create_table('tax_line_tax',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('owner_type', sa.String(length=24), nullable=False),
        sa.Column('owner_line_id', sa.String(length=36), nullable=False),
        sa.Column('tax_rate_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id'], name='fk_tax_line_tax_company'),
        sa.ForeignKeyConstraint(['company_id', 'tax_rate_id'], ['tax_rate.company_id', 'tax_rate.id'],
                                name='fk_tax_line_tax_tax_rate'),
        sa.UniqueConstraint('company_id', 'id', name='uq_tax_line_tax_company_id'),
        sa.UniqueConstraint('owner_line_id', 'tax_rate_id', name='uq_tax_line_tax_link'),
        sa.CheckConstraint("owner_type in ('sales_invoice_line','sales_credit_note_line','bill_line')",
                           name='ck_tax_line_tax_owner'),
    )


def _triggers(schema: str) -> None:
    # Pinned search_path, as the sales branch: pg_temp last, so a session's
    # temporary table can never stand in for the tax tables.
    path = f"SET search_path = {schema}, pg_temp"

    def function(name, body):
        op.execute(f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql {path} AS $$ BEGIN {body} END $$")

    def trigger(name, timing, table, fn, level="ROW"):
        op.execute(f"CREATE TRIGGER {name} {timing} ON {table} FOR EACH {level} EXECUTE FUNCTION {fn}()")

    function("erpclaw_tax_refuse", "RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP;")
    for table in TABLES:
        trigger(f"{table}_no_change", "BEFORE UPDATE OR DELETE", table, "erpclaw_tax_refuse")
    for table in TABLES:  # TRUNCATE fires no row triggers
        trigger(f"{table}_no_truncate", "BEFORE TRUNCATE", table, "erpclaw_tax_refuse", level="STATEMENT")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _tables()
    _triggers(bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one())


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
