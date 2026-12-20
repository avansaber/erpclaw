"""Counter returns and the payment still standing for each tender."""
from alembic import op
import sqlalchemy as sa

revision = "pos_0002_returns"
down_revision = "pos_0001_tills"
branch_labels = None
depends_on = None
creates = ("pos_sale_return",)


def upgrade():
    op.add_column("pos_sale_tender", sa.Column("standing_payment", sa.String(40)))
    op.execute("UPDATE pos_sale_tender SET standing_payment = payment")
    op.create_table(
        "pos_sale_return",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("company.id"), nullable=False),
        sa.Column("sale_id", sa.String(36), nullable=False),
        sa.Column("tender_id", sa.String(36), nullable=False),
        sa.Column("number", sa.String(60), nullable=False),
        sa.Column("operation_key", sa.String(64), nullable=False),
        sa.Column("returned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["company_id", "sale_id"], ["pos_sale.company_id", "pos_sale.id"]),
        sa.ForeignKeyConstraint(["company_id", "tender_id"], ["pos_sale_tender.company_id", "pos_sale_tender.id"]),
        sa.UniqueConstraint("company_id", "id"), sa.UniqueConstraint("company_id", "number"),
        sa.UniqueConstraint("company_id", "operation_key"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM pos_sale_return LIMIT 1")).first():
        raise RuntimeError("This downgrade would lose a counter return.")
    op.drop_table("pos_sale_return")
    op.drop_column("pos_sale_tender", "standing_payment")
