"""The entry-bin table: where each stock entry's goods entered or left a bin.

Revision ID: stock_0011
Revises: stock_0010
Data class: schema

One new stock table, frozen literal DDL: stock_entry_bin, one row for each stock ledger entry and bin,
with the quantity of the entry that entered or left the bin. No row is backfilled: an entry written
before this revision has none, and reverses as it always did. The new table gets the no-change and
no-truncate guards on erpclaw_stock_refuse(), like the ledger it describes.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = "stock_0011"
down_revision = "stock_0010"
branch_labels = None
depends_on = None
creates = (
    "stock_entry_bin",
)

NO_CHANGE = (
    "stock_entry_bin",
)

DDL = (
    r"""CREATE TABLE stock_entry_bin (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    entry_id VARCHAR(36) NOT NULL,
    bin_id VARCHAR(36) NOT NULL,
    qty VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_entry_bin_entry FOREIGN KEY(company_id, entry_id) REFERENCES stock_ledger_entry (company_id, id),
    CONSTRAINT fk_stock_entry_bin_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id),
    CONSTRAINT uq_stock_entry_bin_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_entry_bin_pair UNIQUE (entry_id, bin_id),
    CONSTRAINT ck_stock_entry_bin_qty_positive CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND qty ~ '[1-9]'),
    CONSTRAINT ck_stock_entry_bin_qty_canonical CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$'),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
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
