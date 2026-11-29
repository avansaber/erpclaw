"""Foreign ledger lines: the entry check allows a measured line in another currency.

Revision ID: 0029
Revises: 0028
Data class: checks only
"""
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None
creates = ()

V31 = ("(currency = functional_currency AND rate IS NOT NULL AND rate ~ '^1(\\.0+)?$' AND "
       "kind = 'measured' AND functional_debit = debit AND functional_credit = credit) OR "
       "(currency <> functional_currency AND kind = 'measured' AND "
       "rate ~ '^(0|[1-9][0-9]*)(\\.[0-9]{0,8}[1-9])?$' AND rate ~ '[1-9]' AND "
       "rate !~ '^1(\\.0+)?$' AND functional_debit not like '-%' AND functional_credit not like '-%' AND "
       "((functional_debit ~ '[1-9]') <> (functional_credit ~ '[1-9]')))")


def upgrade() -> None:
    op.drop_constraint('ck_entry_functional_v30', 'ledger_entry', type_='check')
    op.create_check_constraint('ck_entry_functional_v31', 'ledger_entry', V31)


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
