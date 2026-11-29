"""Payment reminders: the plan, the stops and the sent records.

Revision ID: sales_0013
Revises: sales_0012
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_reminder_plan`: one row per step of the company's plan (days after
  the due date, negative for before-due steps). No rows: reminders off.
- `sales_reminder_stop`: one row per stop (one customer or one invoice); a
  stop ends when `resume_reminders` sets `ended_at`.
- `sales_reminder`: one row per sent or skipped reminder (invoice and step,
  the step null for a reminder sent by hand). Unique (company, invoice,
  step): a second approval never sends a duplicate. Append-only.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'sales_0013'
down_revision = 'sales_0012'
branch_labels = None
depends_on = None
creates = ('sales_reminder_plan', 'sales_reminder_stop', 'sales_reminder')


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table(
        'sales_reminder_plan',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('step_days', sa.Integer(), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_reminder_plan_company_id'),
        sa.UniqueConstraint('company_id', 'step_days', name='uq_sales_reminder_plan_step'),
        sa.CheckConstraint("step_days >= -14 AND step_days <= 90",
                           name='ck_sales_reminder_plan_step_days'),
    )
    op.create_table(
        'sales_reminder_stop',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=True),
        sa.Column('invoice_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('resume_operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_reminder_stop_customer'),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id'],
                                ['sales_invoice.company_id', 'sales_invoice.id'],
                                name='fk_sales_reminder_stop_invoice'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_reminder_stop_company_id'),
        sa.CheckConstraint("(customer_id IS NULL) <> (invoice_id IS NULL)",
                           name='ck_sales_reminder_stop_target'),
    )
    op.create_table(
        'sales_reminder',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('step_days', sa.Integer(), nullable=True),
        sa.Column('state', sa.String(length=7), nullable=False),
        sa.Column('days_late', sa.Integer(), nullable=False),
        sa.Column('outstanding', sa.String(length=40), nullable=False),
        sa.Column('outbox_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'invoice_id'],
                                ['sales_invoice.company_id', 'sales_invoice.id'],
                                name='fk_sales_reminder_invoice'),
        # A plain key to outbox.id: the composite anchor uq_outbox_company_id
        # exists only from core 0032, while this revision still builds at 0019.
        sa.ForeignKeyConstraint(['outbox_id'], ['outbox.id'],
                                name='fk_sales_reminder_outbox'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_reminder_company_id'),
        sa.UniqueConstraint('company_id', 'invoice_id', 'step_days',
                            name='uq_sales_reminder_invoice_step'),
        sa.CheckConstraint("state in ('sent','skipped')", name='ck_sales_reminder_state'),
        sa.CheckConstraint("step_days IS NULL OR (step_days >= -14 AND step_days <= 90)",
                           name='ck_sales_reminder_step_days'),
        sa.CheckConstraint("(state = 'skipped' AND outbox_id IS NULL) OR (state = 'sent' AND outbox_id IS NOT NULL)",
                           name='ck_sales_reminder_outbox_state'),
        sa.CheckConstraint(scale_check("outstanding", "currency"), name='ck_sales_reminder_outstanding_scale'),
        sa.CheckConstraint(sign_check("outstanding", "positive"), name='ck_sales_reminder_outstanding_sign'),
    )
    op.execute('CREATE TRIGGER sales_reminder_no_change BEFORE UPDATE OR DELETE ON sales_reminder '
               'FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER sales_reminder_no_truncate BEFORE TRUNCATE ON sales_reminder '
               'FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
