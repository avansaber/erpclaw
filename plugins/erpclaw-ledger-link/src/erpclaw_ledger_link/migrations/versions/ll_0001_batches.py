"""Create ledger batches and their posting membership."""
from alembic import op
import sqlalchemy as sa

revision = "ll_0001_batches"
down_revision = None
branch_labels = ("ledger_link",)
depends_on = None
creates = ("ll_batch", "ll_batch_posting")

DDL = (
    """CREATE TABLE ll_batch (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, status VARCHAR(12) NOT NULL,
        first_date DATE NOT NULL, last_date DATE NOT NULL, posting_count INTEGER NOT NULL,
        debit_total TEXT NOT NULL, credit_total TEXT NOT NULL, file_name TEXT NOT NULL,
        digest VARCHAR(64) NOT NULL, export_count INTEGER NOT NULL,
        confirmed_on DATE, confirmed_by TEXT, operation_key VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT uq_ll_batch_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_ll_batch_number UNIQUE (company_id, number),
        CONSTRAINT uq_ll_batch_operation_key UNIQUE (company_id, operation_key),
        CONSTRAINT ck_ll_batch_status CHECK (status IN ('generated', 'confirmed')))""",
    """CREATE TABLE ll_batch_posting (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        batch_id VARCHAR(36) NOT NULL, posting_id VARCHAR(36) NOT NULL,
        CONSTRAINT uq_ll_batch_posting_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_ll_batch_posting_once UNIQUE (company_id, posting_id),
        CONSTRAINT fk_ll_batch_posting_batch
            FOREIGN KEY (company_id, batch_id) REFERENCES ll_batch(company_id, id),
        CONSTRAINT fk_ll_batch_posting_posting
            FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id))""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM ll_batch LIMIT 1")).first() is not None:
        raise RuntimeError("a ledger batch is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.drop_table(table)
