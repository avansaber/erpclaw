"""Short sortable codes on tag kinds and tag values.

Revision ID: 0035
Revises: 0034
Data class: schema

`dimension_type.code` and `dimension_value.code`: nullable text of at most 10
characters, stored as typed. A kind's code is unique in its company; a value's
code is unique in its kind. Both match `^[A-Za-z0-9][A-Za-z0-9.-]*$` (a letter
or digit first, then letters, digits, dots and dashes), checked by a
case-sensitive `~` match. Existing rows keep NULL.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('dimension_type', sa.Column('code', sa.String(length=10), nullable=True))
    op.add_column('dimension_value', sa.Column('code', sa.String(length=10), nullable=True))
    op.create_unique_constraint('uq_dimension_type_code', 'dimension_type', ['company_id', 'code'])
    op.create_unique_constraint('uq_dimension_value_code', 'dimension_value',
                                ['company_id', 'type_id', 'code'])
    op.create_check_constraint('ck_dimension_type_code', 'dimension_type',
                               "code is null or code ~ '^[A-Za-z0-9][A-Za-z0-9.-]*$'")
    op.create_check_constraint('ck_dimension_value_code', 'dimension_value',
                               "code is null or code ~ '^[A-Za-z0-9][A-Za-z0-9.-]*$'")


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
