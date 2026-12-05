"""feed statements and bank rules

Revision ID: bank_0004
Revises: bank_0003
Create Date: 2026-12-01
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `bank_statement.format`: widened to four characters, and its check gains
  `feed` (a statement of fed lines; its file hash is the sha256 of the import
  card's operation key, a filler for a unique column).
- `bank_statement_line.feed_line_id`: the provider's line id, empty for a file
  line, with an index on (company, feed line id).
- `bank_rule`: one proposal rule for a kind of bank line (its name, priority,
  text match, amount bounds, direction, proposed entry and memo).
Old rows stay valid: the widened column keeps every value, and the new column
is empty on them. No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'bank_0004'
down_revision = 'bank_0003'
branch_labels = None
depends_on = None
creates = ('bank_rule',)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.drop_constraint('ck_bank_statement_format', 'bank_statement', type_='check')
    op.alter_column('bank_statement', 'format', type_=sa.String(length=4),
                    existing_type=sa.String(length=3), existing_nullable=False)
    op.create_check_constraint('ck_bank_statement_format', 'bank_statement',
                               "format in ('csv','ofx','qbo','feed')")
    op.add_column('bank_statement_line', sa.Column('feed_line_id', sa.String(length=200), nullable=True))
    op.create_index('ix_bank_statement_line_feed', 'bank_statement_line', ['company_id', 'feed_line_id'])
    op.create_table(
        'bank_rule',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=60), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('text_match', sa.String(length=12), nullable=False, server_default='contains'),
        sa.Column('text', sa.String(length=200), nullable=True),
        sa.Column('min_amount', sa.String(length=40), nullable=True),
        sa.Column('max_amount', sa.String(length=40), nullable=True),
        sa.Column('direction', sa.String(length=3), nullable=False, server_default='any'),
        sa.Column('entry_kind', sa.String(length=10), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=True),
        sa.Column('party_id', sa.String(length=36), nullable=True),
        sa.Column('memo', sa.String(length=200), nullable=False, server_default=sa.text("''")),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_bank_rule_account'),
        sa.ForeignKeyConstraint(['company_id', 'party_id'], ['party.company_id', 'party.id'],
                                name='fk_bank_rule_party'),
        sa.UniqueConstraint('company_id', 'id', name='uq_bank_rule_company_id'),
        sa.UniqueConstraint('company_id', 'name', name='uq_bank_rule_name'),
        sa.UniqueConstraint('company_id', 'priority', name='uq_bank_rule_priority'),
        sa.CheckConstraint("text_match in ('contains','not_contains','regex')",
                           name='ck_bank_rule_text_match'),
        sa.CheckConstraint("min_amount ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,2})?$'",
                           name='ck_bank_rule_min_amount'),
        sa.CheckConstraint("max_amount ~ '^(0|[1-9][0-9]*)(\\.[0-9]{1,2})?$'",
                           name='ck_bank_rule_max_amount'),
        sa.CheckConstraint("min_amount IS NULL OR max_amount IS NULL "
                           "OR CAST(min_amount AS NUMERIC) <= CAST(max_amount AS NUMERIC)",
                           name='ck_bank_rule_min_max'),
        sa.CheckConstraint("direction in ('in','out','any')", name='ck_bank_rule_direction'),
        sa.CheckConstraint("entry_kind in ('expense','transfer','payment')", name='ck_bank_rule_entry_kind'),
        sa.CheckConstraint('priority >= 1', name='ck_bank_rule_priority'),
    )


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
