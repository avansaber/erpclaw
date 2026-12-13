"""The reversal mark of a landed cost, and the round of a landed-cost line.

Revision ID: stock_0008
Revises: stock_0007
Data class: schema

One new stock table, frozen literal DDL: stock_landed_cost_reversal, one row for each reversed landed
cost. The landed-cost line gains `round`, the count of reversed landed costs that covered its receipt
entry when it was added (0 for every old row), and its receipt key becomes (receipt_entry_id, round)
under the same name: still one live landed cost a receipt line, and a corrected one after a reversal.
Adding the column fires no row trigger. The new table gets the no-change and no-truncate guards on
erpclaw_stock_refuse().
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = "stock_0008"
down_revision = "stock_0007"
branch_labels = None
depends_on = None
creates = (
    "stock_landed_cost_reversal",
)

NO_CHANGE = (
    "stock_landed_cost_reversal",
)

DDL = (
    r"""CREATE TABLE stock_landed_cost_reversal (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    landed_cost_id VARCHAR(36) NOT NULL,
    posting_date DATE NOT NULL,
    operation_key VARCHAR(36) NOT NULL,
    created_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_landed_cost_reversal_landed_cost FOREIGN KEY(company_id, landed_cost_id) REFERENCES stock_landed_cost (company_id, id),
    CONSTRAINT uq_stock_landed_cost_reversal_landed_cost UNIQUE (landed_cost_id),
    CONSTRAINT uq_stock_landed_cost_reversal_operation_key UNIQUE (operation_key),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)

ALTERS = (
    r"""ALTER TABLE stock_landed_cost_line ADD COLUMN round INTEGER DEFAULT '0' NOT NULL""",
    r"""ALTER TABLE stock_landed_cost_line DROP CONSTRAINT uq_stock_landed_cost_line_receipt_entry""",
    r"""ALTER TABLE stock_landed_cost_line ADD CONSTRAINT uq_stock_landed_cost_line_receipt_entry UNIQUE (receipt_entry_id, round)""",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
        op.execute(statement)
    for statement in ALTERS:
        op.execute(statement)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # Reuse stock_0001's pinned refusal function, explicitly in the books schema.
    for table in NO_CHANGE:
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {schema}.{table} "
                   f"FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {schema}.{table} "
                   f"FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
