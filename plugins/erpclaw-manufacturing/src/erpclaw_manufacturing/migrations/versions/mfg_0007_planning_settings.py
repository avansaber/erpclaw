"""Save the company's lead time and sales horizon."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0007_planning_settings"
down_revision = "mfg_0006_work_order_operations"
branch_labels = None
depends_on = None
creates = ("mfg_planning_settings",)


def upgrade():
    op.execute("""CREATE TABLE mfg_planning_settings (
        company_id VARCHAR(36) PRIMARY KEY REFERENCES company(id),
        lead_days INTEGER NOT NULL,
        horizon_days INTEGER NOT NULL,
        CONSTRAINT ck_mfg_planning_lead_days CHECK (lead_days >= 0),
        CONSTRAINT ck_mfg_planning_horizon_days CHECK (horizon_days >= 1))""")


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM mfg_planning_settings LIMIT 1")).first() is not None:
        raise RuntimeError("planning settings are saved; this downgrade would lose them")
    op.execute("DROP TABLE mfg_planning_settings")
