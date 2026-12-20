"""Tills, their cash sessions, sales and tenders."""
from alembic import op
import sqlalchemy as sa

revision = "pos_0001_tills"
down_revision = None
branch_labels = ("pos",)
depends_on = None
creates = ("pos_till", "pos_session", "pos_sale", "pos_sale_tender")

DDL = (
    """CREATE TABLE pos_till (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    name VARCHAR(140) NOT NULL,
    name_key TEXT NOT NULL,
    warehouse_id VARCHAR(36) NOT NULL,
    warehouse_name VARCHAR(140) NOT NULL,
    customer_id VARCHAR(36) NOT NULL,
    default_taxes TEXT NOT NULL,
    cash_step VARCHAR(12),
    cash_account VARCHAR(36) NOT NULL,
    card_account VARCHAR(36),
    rounding_gain_account VARCHAR(36),
    rounding_loss_account VARCHAR(36),
    over_short_account VARCHAR(36) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
    FOREIGN KEY(company_id, cash_account) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, card_account) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, rounding_gain_account) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, rounding_loss_account) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, over_short_account) REFERENCES account (company_id, id),
    UNIQUE (company_id, name_key),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    """CREATE TABLE pos_session (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    till_id VARCHAR(36) NOT NULL,
    opened_at TIMESTAMP WITH TIME ZONE NOT NULL,
    opened_by TEXT NOT NULL,
    float_counted VARCHAR(40) NOT NULL,
    closed_at TIMESTAMP WITH TIME ZONE,
    closed_by TEXT,
    close_figures TEXT,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    FOREIGN KEY(company_id, till_id) REFERENCES pos_till (company_id, id),
    UNIQUE (company_id, number),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    """CREATE UNIQUE INDEX uq_pos_open_till ON pos_session (company_id, till_id) WHERE closed_at IS NULL""",
    """CREATE TABLE pos_sale (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    session_id VARCHAR(36) NOT NULL,
    date DATE NOT NULL,
    sold_at TIMESTAMP WITH TIME ZONE NOT NULL,
    invoice_id VARCHAR(36) NOT NULL,
    invoice VARCHAR(40) NOT NULL,
    customer_id VARCHAR(36) NOT NULL,
    operation_key VARCHAR(64) NOT NULL,
    lines TEXT NOT NULL,
    invoice_rows TEXT NOT NULL,
    figures TEXT NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    FOREIGN KEY(company_id, session_id) REFERENCES pos_session (company_id, id),
    FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
    UNIQUE (company_id, number),
    UNIQUE (company_id, invoice_id),
    UNIQUE (company_id, operation_key),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    """CREATE TABLE pos_sale_tender (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    sale_id VARCHAR(36) NOT NULL,
    position INTEGER NOT NULL,
    kind VARCHAR(8) NOT NULL,
    amount VARCHAR(40) NOT NULL,
    account_id VARCHAR(36) NOT NULL,
    account TEXT NOT NULL,
    payment_id VARCHAR(36) NOT NULL,
    payment VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    FOREIGN KEY(company_id, sale_id) REFERENCES pos_sale (company_id, id),
    FOREIGN KEY(company_id, account_id) REFERENCES account (company_id, id),
    UNIQUE (company_id, sale_id, position),
    UNIQUE (company_id, payment_id),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    conn = op.get_bind()
    for name in ("pos_sale", "pos_session", "pos_till"):
        if conn.execute(sa.text(f"SELECT 1 FROM {name} LIMIT 1")).first():
            raise RuntimeError("Till records are in the books. This downgrade would lose them.")
    for name in reversed(creates):
        op.drop_table(name)
