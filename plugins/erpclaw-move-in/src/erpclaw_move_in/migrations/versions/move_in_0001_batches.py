"""the movein_batch, movein_row and movein_signoff tables, to the core books rules

Revision ID: move_in_0001
Revises: (base of the move_in branch)
Data class: schema

The base of the move-in plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's.
Composite company keys on every reference, one batch number and one file
hash per company, plain decimal text for amounts (never money columns: a
file that moves no money leaves no row in a money table). One sign-off for
each set of books. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'move_in_0001'
down_revision = None
branch_labels = ('move_in',)
depends_on = None
creates = ('movein_batch', 'movein_row', 'movein_signoff')

DECIMAL_TEXT = r"^-?[0-9]+(\.[0-9]+)?$"

BATCH_KINDS = "kind in ('customers','suppliers','items','open_invoices','open_bills','stock','balances','chart')"
ROW_KINDS = ("local_kind is null or local_kind in "
             "('customer','supplier','item','invoice','bill','stock','account')")
ROW_ROLES = "row_role is null or row_role in ('posted','check','equity')"


def _decimal(table, column, nullable):
    rule = f"{column} ~ '{DECIMAL_TEXT}'"
    if nullable:
        rule = f"{column} is null or {rule}"
    return sa.CheckConstraint(rule, name=f"ck_{table}_{column}_decimal")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.create_table('movein_batch',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('file_name', sa.String(length=200), nullable=False),
        sa.Column('file_sha256', sa.String(length=64), nullable=False),
        sa.Column('source', sa.String(length=20), nullable=False),
        sa.Column('column_map', sa.Text(), nullable=True),
        sa.Column('mode', sa.String(length=8), nullable=True),
        sa.Column('row_count', sa.Integer(), nullable=False),
        sa.Column('object_count', sa.Integer(), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=True),
        sa.Column('debit', sa.String(length=40), nullable=True),
        sa.Column('credit', sa.String(length=40), nullable=True),
        sa.Column('plug', sa.String(length=40), nullable=True),
        sa.Column('income_to_equity', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('voucher_number', sa.String(length=30), nullable=True),
        sa.Column('state', sa.String(length=10), nullable=False, server_default='committed'),
        sa.Column('batch_date', sa.Date(), nullable=False),
        sa.Column('created_by', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_movein_batch_company_id'),
        sa.UniqueConstraint('company_id', 'number', name='uq_movein_batch_number'),
        sa.UniqueConstraint('company_id', 'file_sha256', name='uq_movein_batch_file'),
        sa.UniqueConstraint('operation_key', name='uq_movein_batch_operation_key'),
        sa.CheckConstraint('number >= 1', name='ck_movein_batch_number'),
        sa.CheckConstraint(BATCH_KINDS, name='ck_movein_batch_kind'),
        sa.CheckConstraint("source = 'spreadsheet'", name='ck_movein_batch_source'),
        sa.CheckConstraint("mode is null or mode in ('add','replace')", name='ck_movein_batch_mode'),
        sa.CheckConstraint('row_count >= 0', name='ck_movein_batch_row_count'),
        sa.CheckConstraint('object_count >= 0', name='ck_movein_batch_object_count'),
        sa.CheckConstraint("state = 'committed'", name='ck_movein_batch_state'),
        _decimal('movein_batch', 'total', True),
        _decimal('movein_batch', 'debit', True),
        _decimal('movein_batch', 'credit', True),
        _decimal('movein_batch', 'plug', True),
    )
    op.create_table('movein_row',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('batch_id', sa.String(length=36), nullable=False),
        sa.Column('row_no', sa.Integer(), nullable=False),
        sa.Column('old_ref', sa.String(length=200), nullable=True),
        sa.Column('local_kind', sa.String(length=12), nullable=True),
        sa.Column('local_id', sa.String(length=36), nullable=True),
        sa.Column('label', sa.String(length=200), nullable=True),
        sa.Column('account_id', sa.String(length=36), nullable=True),
        sa.Column('debit', sa.String(length=40), nullable=True),
        sa.Column('credit', sa.String(length=40), nullable=True),
        sa.Column('row_role', sa.String(length=8), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'batch_id'], ['movein_batch.company_id', 'movein_batch.id'],
                                name='fk_movein_row_batch'),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_movein_row_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_movein_row_company_id'),
        sa.UniqueConstraint('batch_id', 'row_no', name='uq_movein_row_batch_row'),
        sa.CheckConstraint('row_no >= 2', name='ck_movein_row_row_no'),
        sa.CheckConstraint(ROW_KINDS, name='ck_movein_row_local_kind'),
        sa.CheckConstraint(ROW_ROLES, name='ck_movein_row_role'),
        _decimal('movein_row', 'debit', True),
        _decimal('movein_row', 'credit', True),
    )
    op.create_table('movein_signoff',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('signed_on', sa.Date(), nullable=False),
        sa.Column('moved', sa.String(length=40), nullable=False),
        sa.Column('journal_number', sa.String(length=30), nullable=True),
        sa.Column('journal_voucher_id', sa.String(length=36), nullable=True),
        sa.Column('created_by', sa.String(length=100), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.UniqueConstraint('company_id', 'id', name='uq_movein_signoff_company_id'),
        sa.UniqueConstraint('company_id', name='uq_movein_signoff_company'),
        sa.UniqueConstraint('operation_key', name='uq_movein_signoff_operation_key'),
        _decimal('movein_signoff', 'moved', False),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
