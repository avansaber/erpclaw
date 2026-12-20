"""An install record gains the host a person named for a connector.

Revision ID: 0047
Revises: 0046
Data class: schema

What it changes:
- `plugin_install` gains a nullable `person_host`: the one host a person named on the switch-on card of a connector
  whose manifest allows it. Every existing record gets null, switched on or off; no other column changes.
Its downgrade drops the column; it refuses while a record holds a host, so no named host is lost without a word.
"""
from alembic import op
import sqlalchemy as sa

revision = '0047'
down_revision = '0046'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('plugin_install', sa.Column('person_host', sa.String(length=253), nullable=True))


def downgrade() -> None:
    held = op.get_bind().execute(sa.text("SELECT 1 FROM plugin_install WHERE person_host IS NOT NULL LIMIT 1")).first()
    if held is not None:
        raise RuntimeError("a record holds a host a person named; this downgrade would lose it")
    op.drop_column('plugin_install', 'person_host')
