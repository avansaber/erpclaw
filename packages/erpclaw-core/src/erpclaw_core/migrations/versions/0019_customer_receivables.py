"""Customer opening receivables and the receivable-source backstop.

Revision ID: 0019
Revises: 0018
Data class: schema
"""
from alembic import op
import sqlalchemy as sa
from erpclaw_core.db import scale_check, sign_check

revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None


def upgrade() -> None:
    name = 'customer_opening_receivable'
    op.create_table(name,
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('company_id', sa.String(36), sa.ForeignKey('company.id'), nullable=False),
        sa.Column('customer_id', sa.String(36), nullable=False),
        sa.Column('source_type', sa.String(40), nullable=False),
        sa.Column('source_id', sa.String(36), nullable=False),
        sa.Column('source_number', sa.String(30), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(3), sa.ForeignKey('currency.code'), nullable=False),
        sa.Column('amount', sa.String(40), nullable=False),
        sa.Column('outstanding', sa.String(40), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('posting_id', sa.String(36)),
        sa.Column('control_line_no', sa.Integer()),
        sa.Column('source_voucher_id', sa.String(36)),
        sa.Column('opening_sequence', sa.Integer()),
        sa.Column('old_reference', sa.String(200)),
        sa.Column('due_date', sa.Date()),
        sa.ForeignKeyConstraint(['company_id', 'posting_id'], ['posting.company_id', 'posting.id'], name='fk_customer_opening_receivable_posting'),
        sa.ForeignKeyConstraint(['posting_id', 'control_line_no'], ['ledger_entry.posting_id', 'ledger_entry.line_no'], name='fk_customer_opening_receivable_control'),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'], name='fk_customer_opening_receivable_customer'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_customer_opening_receivable_currency_key'),
        sa.UniqueConstraint('company_id', 'source_type', 'source_id', name='uq_customer_opening_receivable_source'),
        sa.CheckConstraint("source_type = 'opening' and posting_id is not null and control_line_no is not null and control_line_no > 0 and source_voucher_id is not null and opening_sequence is not null and opening_sequence > 0", name='ck_customer_opening_link'),
        sa.CheckConstraint("status in ('open','paid')", name='ck_customer_opening_receivable_status'),
        *[sa.CheckConstraint(fn(col, 'currency' if fn is scale_check else sign), name=f'ck_{name}_{col}_{suffix}')
          for col, sign in [('amount', 'positive'), ('outstanding', 'not_negative')]
          for fn, suffix in [(scale_check, 'scale'), (sign_check, 'sign')]],
        sa.CheckConstraint('outstanding::numeric <= amount::numeric', name='ck_customer_opening_receivable_within_amount'),
        sa.CheckConstraint("(status = 'open') = (outstanding::numeric > 0)", name='ck_customer_opening_receivable_open_owes'))
    op.execute("CREATE TRIGGER customer_receivable_columns BEFORE UPDATE ON customer_opening_receivable FOR EACH ROW EXECUTE FUNCTION erpclaw_only_columns('outstanding', 'status')")
    op.execute('CREATE TRIGGER customer_receivable_no_delete BEFORE DELETE ON customer_opening_receivable FOR EACH ROW EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute('CREATE TRIGGER customer_receivable_no_truncate BEFORE TRUNCATE ON customer_opening_receivable FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_refuse_change()')
    op.execute("CREATE FUNCTION erpclaw_receivable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id AND a.account_type = 'receivable') "
        "AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id AND (p.voucher_type IN "
        "('sales_invoice','sales_payment','sales_payment:reversal','sales_credit_note','sales_invoice:reversal') "
        "OR (p.voucher_type = 'opening' AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' AND a.status = 'consumed')))) "
        "THEN RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'receivable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")
    op.execute('CREATE TRIGGER ledger_entry_receivable_source BEFORE INSERT ON ledger_entry FOR EACH ROW EXECUTE FUNCTION erpclaw_receivable_source()')


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
