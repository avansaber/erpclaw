"""Keep an approved spend's budget warnings."""
from alembic import op
import sqlalchemy as sa

revision = "budgets_0002_warnings"
down_revision = "budgets_0001_budgets"
branch_labels = None
depends_on = None
creates = ("budget_warning",)


def upgrade():
    op.execute("""CREATE TABLE budget_warning (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL,
        budget_id VARCHAR(36) NOT NULL, period_id VARCHAR(36) NOT NULL,
        document TEXT NOT NULL, operation_key VARCHAR(64) NOT NULL, amount_over VARCHAR(36) NOT NULL,
        actor TEXT NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, budget_id) REFERENCES budget(company_id, id),
        FOREIGN KEY (company_id, period_id) REFERENCES fiscal_period(company_id, id),
        UNIQUE (company_id, operation_key, budget_id, period_id))""")
    op.create_index("ix_budget_warning_company_time", "budget_warning", ["company_id", "created_at"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM budget_warning LIMIT 1")).first():
        raise RuntimeError("A saved budget warning would be lost.")
    op.drop_table("budget_warning")
