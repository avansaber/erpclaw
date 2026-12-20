"""Shop settings, staged rows and the daily fetch allowance."""
from alembic import op
import sqlalchemy as sa
from erpclaw_core.db import scale_check

revision = "shop_link_0001_staging"
down_revision = None
branch_labels = ("shop_link",)
depends_on = None
creates = ('shop_setting', 'shop_staged_order', 'shop_staged_refund', 'shop_fetch_day')

DDL = (
    """CREATE TABLE shop_setting (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    customer_id VARCHAR(36) NOT NULL,
    clearing_id VARCHAR(36) NOT NULL,
    shipping_id VARCHAR(36) NOT NULL,
    tax_map TEXT NOT NULL,
    first_order_date DATE NOT NULL,
    host VARCHAR(253) NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (company_id),
    FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
    FOREIGN KEY(company_id, clearing_id) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, shipping_id) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    f"""CREATE TABLE shop_staged_order (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(200) NOT NULL,
    day DATE NOT NULL,
    currency VARCHAR(3) NOT NULL,
    shop_total VARCHAR(40) NOT NULL,
    books_total VARCHAR(40),
    details TEXT NOT NULL,
    state VARCHAR(8) DEFAULT 'staged' NOT NULL,
    reason VARCHAR(64),
    message VARCHAR(500),
    fetched_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    invoice VARCHAR(40),
    payment VARCHAR(40),
    paid_into VARCHAR(36),
    PRIMARY KEY (id),
    UNIQUE (company_id, shop_id),
    CHECK (state in ('staged','held','posted','closed')),
    CHECK ({scale_check("shop_total", "currency")}),
    CHECK ({scale_check("books_total", "currency")}),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    f"""CREATE TABLE shop_staged_refund (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(200) NOT NULL,
    day DATE NOT NULL,
    currency VARCHAR(3) NOT NULL,
    shop_total VARCHAR(40) NOT NULL,
    books_total VARCHAR(40),
    details TEXT NOT NULL,
    state VARCHAR(8) DEFAULT 'staged' NOT NULL,
    reason VARCHAR(64),
    message VARCHAR(500),
    fetched_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    credit_note VARCHAR(40),
    refund_number VARCHAR(40),
    PRIMARY KEY (id),
    UNIQUE (company_id, shop_id),
    CHECK (state in ('staged','held','posted','closed')),
    CHECK ({scale_check("shop_total", "currency")}),
    CHECK ({scale_check("books_total", "currency")}),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    """CREATE TABLE shop_fetch_day (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    day DATE NOT NULL,
    requests INTEGER NOT NULL,
    position TEXT,
    PRIMARY KEY (id),
    UNIQUE (company_id, day),
    CHECK (requests between 1 and 4),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    conn = op.get_bind()
    for table in creates:
        if conn.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError(f"{table} contains shop data that the downgrade would lose")
    for table in reversed(creates):
        op.drop_table(table)
