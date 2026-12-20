"""Create the fixed asset register and keep each standing cost claim unique."""
from alembic import op
import sqlalchemy as sa

revision = "fa_0001_register"
down_revision = None
branch_labels = ("fixed_assets",)
depends_on = None
creates = ("fa_category", "fa_asset")


def upgrade():
    op.execute("""CREATE TABLE fa_category (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    name VARCHAR(60) NOT NULL,
    name_key TEXT NOT NULL,
    cost_account_id VARCHAR(36) NOT NULL,
    accumulated_account_id VARCHAR(36) NOT NULL,
    depreciation_account_id VARCHAR(36) NOT NULL,
    method VARCHAR(24) NOT NULL,
    life_months INTEGER NOT NULL,
    yearly_rate TEXT,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    UNIQUE (company_id, name_key),
    FOREIGN KEY(company_id, cost_account_id) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, accumulated_account_id) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, depreciation_account_id) REFERENCES account (company_id, id),
    CHECK (life_months BETWEEN 1 AND 600),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""")
    op.execute("""CREATE TABLE fa_asset (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    name VARCHAR(100) NOT NULL,
    category_id VARCHAR(36) NOT NULL,
    cost_account_id VARCHAR(36) NOT NULL,
    cost TEXT NOT NULL,
    source_document TEXT NOT NULL,
    source_posting_id VARCHAR(36) NOT NULL,
    source_line INTEGER NOT NULL,
    ledger_line INTEGER NOT NULL,
    in_use_date DATE NOT NULL,
    method VARCHAR(24) NOT NULL,
    life_months INTEGER NOT NULL,
    residual TEXT NOT NULL,
    yearly_rate TEXT,
    tag_value_id VARCHAR(36) NOT NULL,
    status VARCHAR(16) NOT NULL,
    removed_on DATE,
    removed_by TEXT,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    UNIQUE (company_id, number),
    UNIQUE (company_id, tag_value_id),
    FOREIGN KEY(company_id, category_id) REFERENCES fa_category (company_id, id),
    FOREIGN KEY(company_id, cost_account_id) REFERENCES account (company_id, id),
    FOREIGN KEY(company_id, tag_value_id) REFERENCES dimension_value (company_id, id),
    FOREIGN KEY(company_id, source_posting_id) REFERENCES posting (company_id, id),
    FOREIGN KEY(source_posting_id, ledger_line) REFERENCES ledger_entry (posting_id, line_no),
    CHECK (life_months BETWEEN 1 AND 600),
    CHECK (status IN ('registered', 'removed')),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""")
    op.create_index("uq_fa_registered_line", "fa_asset", ["company_id", "source_posting_id", "ledger_line"],
                    unique=True, postgresql_where=sa.text("status = 'registered'"))


def downgrade():
    conn = op.get_bind()
    for table in creates:
        if conn.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first() is not None:
            raise RuntimeError("The asset register holds records; this downgrade would lose them.")
    for table in reversed(creates):
        op.drop_table(table)
