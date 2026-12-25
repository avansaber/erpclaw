"""The till session that carries a counter return.

Revision ID: pos_0003_return_session
Revises: pos_0002_returns
Data class: schema

`pos_sale_return` gains `session_id` (nullable, a key to the till session of the same company). An empty value
means the session of the sale, as every return so far was counted. A closed session keeps its figures.
The SQLite books are built whole from the tables and copy their rows, so there the column is added without
the key; the code reads both the same.
"""
from alembic import op
import sqlalchemy as sa

revision = "pos_0003_return_session"
down_revision = "pos_0002_returns"
branch_labels = None
depends_on = None
creates = ()


def upgrade():
    op.add_column("pos_sale_return", sa.Column("session_id", sa.String(36)))
    if op.get_bind().dialect.name == "postgresql":
        op.create_foreign_key("pos_sale_return_company_id_session_id_fkey", "pos_sale_return", "pos_session",
                              ["company_id", "session_id"], ["company_id", "id"])


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pos_sale_return WHERE session_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("This downgrade would lose the session of a counter return.")
    if bind.dialect.name == "postgresql":
        op.drop_constraint("pos_sale_return_company_id_session_id_fkey", "pos_sale_return", type_="foreignkey")
        op.drop_column("pos_sale_return", "session_id")
    else:  # SQLite cannot drop a column that a key names: it copies the table without the column and its key
        with op.batch_alter_table("pos_sale_return", recreate="always") as batch:
            batch.drop_column("session_id")
