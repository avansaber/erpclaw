"""Recurring invoices: schedules, their lines and their runs.

Revision ID: sales_0012
Revises: sales_0011
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_recurring`: one row per schedule (customer, currency, discount,
  frequency unit and interval, start and end, month-end flag, submit/email/
  attach options, state). Not both an end date and a count.
- `sales_recurring_line`: one row per schedule line (item, quantity, rate,
  amount, taxes as JSON names, position).
- `sales_recurring_run`: one row per run (schedule, run number, run date,
  made or skipped, the invoice it made). Unique (company, schedule, run
  number): a second approval never makes a duplicate. Append-only.
- `sales_invoice` gains `recurring_run_id` (nullable, the run that made it;
  no database foreign key, so the invoice and its run insert in either
  order with ids made up front).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'sales_0012'
down_revision = 'sales_0011'
branch_labels = None
depends_on = None
creates = ('sales_recurring', 'sales_recurring_line', 'sales_recurring_run')


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'sales_recurring',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('discount_percent', sa.String(length=40), nullable=True),
        sa.Column('discount_amount', sa.String(length=40), nullable=True),
        sa.Column('unit', sa.String(length=5), nullable=False),
        sa.Column('interval', sa.Integer(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column('max_count', sa.Integer(), nullable=True),
        sa.Column('month_end', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('submit', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('email', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('attach_files', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('state', sa.String(length=6), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('update_operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_recurring_customer'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_recurring_company_id'),
        sa.UniqueConstraint('company_id', 'number', name='uq_sales_recurring_number'),
        sa.UniqueConstraint('operation_key', name='uq_sales_recurring_operation_key'),
        sa.UniqueConstraint('update_operation_key', name='uq_sales_recurring_update_key'),
        sa.CheckConstraint("unit in ('day','week','month','year')", name='ck_sales_recurring_unit'),
        sa.CheckConstraint("interval >= 1 AND interval <= 12", name='ck_sales_recurring_interval'),
        sa.CheckConstraint("state in ('active','paused','ended')", name='ck_sales_recurring_state'),
        sa.CheckConstraint("(end_date IS NULL OR max_count IS NULL)",
                           name='ck_sales_recurring_end_and_count'),
        sa.CheckConstraint("(max_count IS NULL OR max_count >= 1)",
                           name='ck_sales_recurring_max_count'),
        sa.CheckConstraint("(end_date IS NULL OR end_date >= start_date)",
                           name='ck_sales_recurring_end_before_start'),
        *_amount('sales_recurring', 'discount_amount', 'positive'),
        sa.CheckConstraint(rate_check('discount_percent'),
                           name='ck_sales_recurring_discount_percent_shape'),
        sa.CheckConstraint("discount_percent IS NULL OR discount_percent::numeric < 100",
                           name='ck_sales_recurring_discount_percent_range'),
    )
    op.create_table(
        'sales_recurring_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('recurring_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('quantity', sa.String(length=40), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('taxes', sa.Text(), nullable=True),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'recurring_id'],
                                ['sales_recurring.company_id', 'sales_recurring.id'],
                                name='fk_sales_recurring_line_recurring'),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'],
                                name='fk_sales_recurring_line_item'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_recurring_line_company_id'),
        sa.UniqueConstraint('company_id', 'recurring_id', 'position',
                            name='uq_sales_recurring_line_position'),
        sa.CheckConstraint(rate_check('quantity'), name='ck_sales_recurring_line_quantity'),
        sa.CheckConstraint(rate_check('rate'), name='ck_sales_recurring_line_rate'),
        sa.CheckConstraint("position >= 1", name='ck_sales_recurring_line_position'),
        *_amount('sales_recurring_line', 'amount', 'positive'),
    )
    op.create_table(
        'sales_recurring_run',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('recurring_id', sa.String(length=36), nullable=False),
        sa.Column('run_no', sa.Integer(), nullable=False),
        sa.Column('run_date', sa.Date(), nullable=False),
        sa.Column('state', sa.String(length=7), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'recurring_id'],
                                ['sales_recurring.company_id', 'sales_recurring.id'],
                                name='fk_sales_recurring_run_recurring'),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id'],
                                ['sales_invoice.company_id', 'sales_invoice.id'],
                                name='fk_sales_recurring_run_invoice'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_recurring_run_company_id'),
        sa.UniqueConstraint('company_id', 'recurring_id', 'run_no',
                            name='uq_sales_recurring_run_no'),
        sa.UniqueConstraint('invoice_id', name='uq_sales_recurring_run_invoice'),
        sa.CheckConstraint("state in ('made','skipped')", name='ck_sales_recurring_run_state'),
        sa.CheckConstraint("run_no >= 0", name='ck_sales_recurring_run_no'),
        sa.CheckConstraint("(state = 'skipped' AND invoice_id IS NULL) OR "
                           "(state = 'made' AND invoice_id IS NOT NULL)",
                           name='ck_sales_recurring_run_invoice_state'),
    )
    op.execute('CREATE TRIGGER sales_recurring_run_no_change BEFORE UPDATE OR DELETE ON sales_recurring_run '
               'FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER sales_recurring_run_no_truncate BEFORE TRUNCATE ON sales_recurring_run '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')
    op.add_column('sales_invoice', sa.Column('recurring_run_id', sa.String(length=36), nullable=True))
    op.create_unique_constraint('uq_sales_invoice_recurring_run', 'sales_invoice', ['recurring_run_id'])


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
