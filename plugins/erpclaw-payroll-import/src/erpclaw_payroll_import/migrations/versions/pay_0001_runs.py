"""Create the payroll maps and runs."""
from alembic import op
import sqlalchemy as sa

revision = "pay_0001_runs"
down_revision = None
branch_labels = ("payroll_import",)
depends_on = None
creates = ("pay_map", "pay_map_line", "pay_run", "pay_run_line")

DDL = (
    """CREATE TABLE pay_map (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        provider TEXT NOT NULL, version INTEGER NOT NULL, approved_on DATE NOT NULL,
        approved_by TEXT NOT NULL, operation_key VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT uq_pay_map_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_pay_map_provider_version UNIQUE (company_id, provider, version),
        CONSTRAINT uq_pay_map_operation_key UNIQUE (company_id, operation_key))""",
    """CREATE TABLE pay_map_line (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        map_id VARCHAR(36) NOT NULL, code TEXT NOT NULL, account_id VARCHAR(36) NOT NULL,
        is_net_pay BOOLEAN NOT NULL DEFAULT FALSE,
        CONSTRAINT uq_pay_map_line_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_pay_map_line_code UNIQUE (company_id, map_id, code),
        CONSTRAINT fk_pay_map_line_map FOREIGN KEY (company_id, map_id) REFERENCES pay_map(company_id, id),
        CONSTRAINT fk_pay_map_line_account
            FOREIGN KEY (company_id, account_id) REFERENCES account(company_id, id))""",
    """CREATE TABLE pay_run (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        provider TEXT NOT NULL, run_id TEXT NOT NULL, number TEXT NOT NULL,
        pay_date DATE NOT NULL, period_start DATE NOT NULL, period_end DATE NOT NULL,
        map_id VARCHAR(36) NOT NULL, map_version INTEGER NOT NULL, total TEXT NOT NULL,
        digest VARCHAR(64) NOT NULL, posting_id VARCHAR(36) NOT NULL, reversal_posting_id VARCHAR(36),
        status VARCHAR(12) NOT NULL, operation_key VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT uq_pay_run_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_pay_run_provider_run UNIQUE (company_id, provider, run_id),
        CONSTRAINT uq_pay_run_number UNIQUE (company_id, number),
        CONSTRAINT uq_pay_run_operation_key UNIQUE (company_id, operation_key),
        CONSTRAINT ck_pay_run_status CHECK (status IN ('posted', 'reversed')),
        CONSTRAINT fk_pay_run_map FOREIGN KEY (company_id, map_id) REFERENCES pay_map(company_id, id),
        CONSTRAINT fk_pay_run_posting FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id),
        CONSTRAINT fk_pay_run_reversal
            FOREIGN KEY (company_id, reversal_posting_id) REFERENCES posting(company_id, id))""",
    """CREATE TABLE pay_run_line (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        run_pk VARCHAR(36) NOT NULL, line_no INTEGER NOT NULL, code TEXT NOT NULL,
        account_id VARCHAR(36) NOT NULL, debit TEXT NOT NULL, credit TEXT NOT NULL,
        CONSTRAINT uq_pay_run_line_company_id UNIQUE (company_id, id),
        CONSTRAINT fk_pay_run_line_run FOREIGN KEY (company_id, run_pk) REFERENCES pay_run(company_id, id),
        CONSTRAINT fk_pay_run_line_account
            FOREIGN KEY (company_id, account_id) REFERENCES account(company_id, id))""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pay_run LIMIT 1")).first() is not None \
            or bind.execute(sa.text("SELECT 1 FROM pay_map LIMIT 1")).first() is not None:
        raise RuntimeError("a payroll map or run is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.drop_table(table)
