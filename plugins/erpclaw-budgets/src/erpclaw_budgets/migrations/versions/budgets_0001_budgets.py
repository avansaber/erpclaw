"""Keep numbered budgets and their monthly amounts."""
from alembic import op
import sqlalchemy as sa

revision = "budgets_0001_budgets"
down_revision = None
branch_labels = ("budgets",)
depends_on = None
creates = ("budget", "budget_month")


def upgrade():
    op.execute("""CREATE TABLE budget (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, account_id VARCHAR(36) NOT NULL, fiscal_year_id VARCHAR(36) NOT NULL,
        tag_value_id VARCHAR(36), action VARCHAR(4) NOT NULL, archived BOOLEAN NOT NULL,
        UNIQUE (company_id, id), UNIQUE (company_id, number),
        FOREIGN KEY (company_id, account_id) REFERENCES account(company_id, id),
        FOREIGN KEY (company_id, fiscal_year_id) REFERENCES fiscal_year(company_id, id),
        FOREIGN KEY (company_id, tag_value_id) REFERENCES dimension_value(company_id, id),
        CONSTRAINT ck_budget_action CHECK (action IN ('warn','stop')))""")
    op.execute("""CREATE UNIQUE INDEX uq_budget_scope ON budget
        (company_id, account_id, fiscal_year_id, tag_value_id) NULLS NOT DISTINCT WHERE NOT archived""")
    op.execute(r"""CREATE TABLE budget_month (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, budget_id VARCHAR(36) NOT NULL,
        period_no INTEGER NOT NULL, amount VARCHAR(20) NOT NULL,
        FOREIGN KEY (company_id, budget_id) REFERENCES budget(company_id, id),
        UNIQUE (company_id, budget_id, period_no),
        CONSTRAINT ck_budget_month CHECK (period_no BETWEEN 1 AND 12),
        CONSTRAINT ck_budget_amount CHECK (amount ~ '^(0|[1-9][0-9]{0,14})(\.[0-9]{1,4})?$'))""")


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM budget LIMIT 1")).first():
        raise RuntimeError("A saved budget would be lost.")
    op.drop_table("budget_month")
    op.drop_table("budget")
