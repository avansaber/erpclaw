"""Create the links between a pay run and the entries that paid it."""
from alembic import op
import sqlalchemy as sa

revision = "pay_0002_payments"
down_revision = "pay_0001_runs"
branch_labels = None
depends_on = None
creates = ("pay_run_payment",)

DDL = (
    """CREATE TABLE pay_run_payment (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        run_pk VARCHAR(36) NOT NULL, posting_id VARCHAR(36) NOT NULL, account_id VARCHAR(36) NOT NULL,
        amount TEXT NOT NULL, status VARCHAR(12) NOT NULL, operation_key VARCHAR(64) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT uq_pay_run_payment_company_id UNIQUE (company_id, id),
        CONSTRAINT ck_pay_run_payment_status CHECK (status IN ('linked', 'taken_back')),
        CONSTRAINT fk_pay_run_payment_run FOREIGN KEY (company_id, run_pk) REFERENCES pay_run(company_id, id),
        CONSTRAINT fk_pay_run_payment_posting
            FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id),
        CONSTRAINT fk_pay_run_payment_account
            FOREIGN KEY (company_id, account_id) REFERENCES account(company_id, id))""",
    """CREATE UNIQUE INDEX uq_pay_run_payment_linked
        ON pay_run_payment (company_id, run_pk, posting_id, account_id) WHERE status = 'linked'""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pay_run_payment LIMIT 1")).first() is not None:
        raise RuntimeError("a payment is linked to a pay run in these books; this downgrade would lose it")
    op.drop_table("pay_run_payment")
