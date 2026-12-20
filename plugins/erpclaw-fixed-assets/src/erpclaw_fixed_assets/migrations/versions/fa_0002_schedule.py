"""Keep monthly depreciation lines, including reversals and replacements."""
from alembic import op
import sqlalchemy as sa

revision = "fa_0002_schedule"
down_revision = "fa_0001_register"
branch_labels = None
depends_on = None
creates = ("fa_schedule_line",)


def upgrade():
    op.execute("""CREATE TABLE fa_schedule_line (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        asset_id VARCHAR(36) NOT NULL,
        line_no INTEGER NOT NULL CHECK (line_no > 0),
        date DATE NOT NULL,
        amount TEXT NOT NULL,
        status VARCHAR(16) NOT NULL CHECK (status IN ('planned', 'posted', 'reversed', 'void')),
        posting_id VARCHAR(36),
        reversal_posting_id VARCHAR(36),
        replaces_id VARCHAR(36) UNIQUE,
        UNIQUE (company_id, id),
        FOREIGN KEY (company_id, asset_id) REFERENCES fa_asset(company_id, id),
        FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id),
        FOREIGN KEY (company_id, reversal_posting_id) REFERENCES posting(company_id, id),
        FOREIGN KEY (company_id, replaces_id) REFERENCES fa_schedule_line(company_id, id)
    )""")
    op.create_index("uq_fa_active_month", "fa_schedule_line", ["company_id", "asset_id", "date"],
                    unique=True, postgresql_where=sa.text("status IN ('planned', 'posted')"))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM fa_schedule_line LIMIT 1")).first():
        raise RuntimeError("The depreciation schedule holds records. Downgrading would lose them.")
    op.drop_table("fa_schedule_line")
