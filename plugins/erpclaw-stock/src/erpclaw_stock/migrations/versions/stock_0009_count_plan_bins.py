"""The place of a count plan line, and the bin in the count line's key.

Revision ID: stock_0009
Revises: stock_0008
Data class: schema

No new table. The count plan line gains a nullable bin and `outside_bins` (false for every old row): a line counts
one bin, the stock outside bins, or else the whole warehouse, as every line stored before reads. Its key becomes
(plan_id, item_id, lot_id, bin_id) under the same name, so a plan holds one line for each bin of an item. The
stock voucher line's key gains its bin under the same name, so a count holds two bins of one item on two lines.
Every old row stays valid and keeps its values; adding the columns fires no row trigger, and each table keeps its
guards.
No downgrade: it holds books.
"""
from alembic import op

revision = "stock_0009"
down_revision = "stock_0008"
branch_labels = None
depends_on = None
creates = ()

ALTERS = (
    r"""ALTER TABLE stock_count_line ADD COLUMN bin_id VARCHAR(36)""",
    r"""ALTER TABLE stock_count_line ADD COLUMN outside_bins BOOLEAN DEFAULT 'false' NOT NULL""",
    r"""ALTER TABLE stock_count_line ADD CONSTRAINT fk_stock_count_line_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id)""",
    r"""ALTER TABLE stock_count_line ADD CONSTRAINT ck_stock_count_line_place CHECK (bin_id is null or not outside_bins)""",
    r"""ALTER TABLE stock_count_line DROP CONSTRAINT uq_stock_count_line_item""",
    r"""ALTER TABLE stock_count_line ADD CONSTRAINT uq_stock_count_line_item UNIQUE NULLS NOT DISTINCT (plan_id, item_id, lot_id, bin_id)""",
    r"""ALTER TABLE stock_voucher_line DROP CONSTRAINT uq_stock_voucher_line_pair""",
    r"""ALTER TABLE stock_voucher_line ADD CONSTRAINT uq_stock_voucher_line_pair UNIQUE NULLS NOT DISTINCT (voucher_id, item_id, warehouse_id, lot_id, bin_id)""",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in ALTERS:
        op.execute(statement)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
