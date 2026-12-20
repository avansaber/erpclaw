"""The default bin of an item in a warehouse.

Revision ID: stock_0010
Revises: stock_0009
Data class: schema

One new stock table, frozen literal DDL: stock_default_bin, one row for each item and warehouse that has a
default bin, where a receipt line that names no bin puts its goods away. No old row changes. The guard refuses
DELETE and an UPDATE of any column but the bin; the table gets the no-truncate guard on erpclaw_stock_refuse().
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = "stock_0010"
down_revision = "stock_0009"
branch_labels = None
depends_on = None
creates = (
    "stock_default_bin",
)

DDL = (
    r"""CREATE TABLE stock_default_bin (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    warehouse_id VARCHAR(36) NOT NULL,
    bin_id VARCHAR(36) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_default_bin_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT fk_stock_default_bin_warehouse FOREIGN KEY(company_id, warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT fk_stock_default_bin_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id),
    CONSTRAINT uq_stock_default_bin_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_default_bin_pair UNIQUE (company_id, item_id, warehouse_id),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)

FIXED_COLUMNS = "id, company_id, item_id, warehouse_id, created_at"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
        op.execute(statement)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # Reuse stock_0001's pinned refusal function, explicitly in the books schema.
    op.execute(f"CREATE TRIGGER stock_default_bin_no_change BEFORE DELETE OR UPDATE OF {FIXED_COLUMNS} "
               f"ON {schema}.stock_default_bin FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute(f"CREATE TRIGGER stock_default_bin_no_truncate BEFORE TRUNCATE "
               f"ON {schema}.stock_default_bin FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
