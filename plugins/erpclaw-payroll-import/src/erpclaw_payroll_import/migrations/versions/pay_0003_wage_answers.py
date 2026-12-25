"""Create the answers that say what a wage payment paid besides a pay run: the opening balance, wages booked by
hand, or more than was owed."""
from alembic import op
import sqlalchemy as sa

revision = "pay_0003_wage_answers"
down_revision = "pay_0002_payments"
branch_labels = None
depends_on = None
creates = ("wage_payment",)

DDL = (
    """CREATE TABLE wage_payment (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        posting_id VARCHAR(36) NOT NULL, owed_posting_id VARCHAR(36), kind VARCHAR(12) NOT NULL,
        account_id VARCHAR(36) NOT NULL, amount TEXT NOT NULL, status VARCHAR(12) NOT NULL,
        operation_key VARCHAR(64) NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT uq_wage_payment_company_id UNIQUE (company_id, id),
        CONSTRAINT ck_wage_payment_status CHECK (status IN ('linked', 'taken_back')),
        CONSTRAINT ck_wage_payment_kind CHECK (kind IN ('opening', 'journal', 'over')),
        CONSTRAINT ck_wage_payment_owed CHECK ((kind = 'over') = (owed_posting_id IS NULL)),
        CONSTRAINT fk_wage_payment_posting
            FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id),
        CONSTRAINT fk_wage_payment_owed
            FOREIGN KEY (company_id, owed_posting_id) REFERENCES posting(company_id, id),
        CONSTRAINT fk_wage_payment_account
            FOREIGN KEY (company_id, account_id) REFERENCES account(company_id, id))""",
    """CREATE UNIQUE INDEX uq_wage_payment_linked
        ON wage_payment (company_id, posting_id, owed_posting_id, account_id)
        WHERE status = 'linked' AND owed_posting_id IS NOT NULL""",
    """CREATE UNIQUE INDEX uq_wage_payment_over
        ON wage_payment (company_id, posting_id, account_id) WHERE status = 'linked' AND kind = 'over'""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM wage_payment LIMIT 1")).first() is not None:
        raise RuntimeError("an answer says what a wage payment paid in these books; this downgrade would lose it")
    op.drop_table("wage_payment")
