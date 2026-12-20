"""Keep each disposal, its proceeds claim and the gain or loss account of a category."""
from alembic import op
import sqlalchemy as sa

revision = "fa_0003_disposal"
down_revision = "fa_0002_schedule"
branch_labels = None
depends_on = None
creates = ("fa_disposal", "fa_disposal_line")


def upgrade():
    op.execute("""CREATE TABLE fa_disposal (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        asset_id VARCHAR(36) NOT NULL,
        kind VARCHAR(16) NOT NULL CHECK (kind IN ('sell', 'scrap')),
        disposal_date DATE NOT NULL,
        posting_id VARCHAR(36) NOT NULL,
        reversal_posting_id VARCHAR(36),
        status VARCHAR(16) NOT NULL CHECK (status IN ('active', 'reversed')),
        cost TEXT NOT NULL,
        accumulated TEXT NOT NULL,
        book_value TEXT NOT NULL,
        gain_loss TEXT NOT NULL,
        proceeds TEXT NOT NULL,
        proceeds_account_id VARCHAR(36),
        proceeds_posting_id VARCHAR(36),
        proceeds_line INTEGER,
        gain_loss_account_id VARCHAR(36),
        reversal_date DATE,
        UNIQUE (company_id, id),
        FOREIGN KEY (company_id, asset_id) REFERENCES fa_asset(company_id, id),
        FOREIGN KEY (company_id, posting_id) REFERENCES posting(company_id, id),
        FOREIGN KEY (company_id, reversal_posting_id) REFERENCES posting(company_id, id),
        FOREIGN KEY (company_id, proceeds_posting_id) REFERENCES posting(company_id, id),
        FOREIGN KEY (company_id, proceeds_account_id) REFERENCES account(company_id, id),
        FOREIGN KEY (company_id, gain_loss_account_id) REFERENCES account(company_id, id)
    )""")
    op.execute("""CREATE TABLE fa_disposal_line (
        id VARCHAR(36) PRIMARY KEY,
        company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        disposal_id VARCHAR(36) NOT NULL,
        schedule_line_id VARCHAR(36) NOT NULL,
        is_part BOOLEAN NOT NULL DEFAULT false,
        UNIQUE (company_id, id),
        UNIQUE (company_id, disposal_id, schedule_line_id),
        FOREIGN KEY (company_id, disposal_id) REFERENCES fa_disposal(company_id, id),
        FOREIGN KEY (company_id, schedule_line_id) REFERENCES fa_schedule_line(company_id, id)
    )""")
    op.create_index("uq_fa_active_disposal", "fa_disposal", ["company_id", "asset_id"],
                    unique=True, postgresql_where=sa.text("status = 'active'"))
    op.create_index("uq_fa_proceeds_claim", "fa_disposal", ["company_id", "proceeds_posting_id", "proceeds_line"],
                    unique=True, postgresql_where=sa.text("status = 'active' AND proceeds_posting_id IS NOT NULL"))
    op.execute("ALTER TABLE fa_category ADD COLUMN gain_loss_account_id VARCHAR(36)")
    op.execute("""ALTER TABLE fa_category ADD CONSTRAINT fk_fa_category_gain_loss
        FOREIGN KEY (company_id, gain_loss_account_id) REFERENCES account(company_id, id)""")
    op.execute("ALTER TABLE fa_schedule_line ADD COLUMN frozen BOOLEAN NOT NULL DEFAULT false")
    op.execute("""DO $$ DECLARE c text; BEGIN
        SELECT conname INTO c FROM pg_constraint
        WHERE conrelid = 'fa_asset'::regclass AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%removed%';
        IF c IS NOT NULL THEN EXECUTE format('ALTER TABLE fa_asset DROP CONSTRAINT %I', c); END IF;
    END $$""")
    op.execute("""ALTER TABLE fa_asset ADD CONSTRAINT ck_fa_asset_status
        CHECK (status IN ('registered', 'removed', 'disposed'))""")


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM fa_disposal LIMIT 1")).first() is not None:
        raise RuntimeError("A disposal is in the books; this downgrade would lose it.")
    op.drop_table("fa_disposal_line")
    op.drop_table("fa_disposal")
    op.execute("ALTER TABLE fa_schedule_line DROP COLUMN frozen")
    op.execute("ALTER TABLE fa_category DROP CONSTRAINT fk_fa_category_gain_loss")
    op.execute("ALTER TABLE fa_category DROP COLUMN gain_loss_account_id")
    op.execute("ALTER TABLE fa_asset DROP CONSTRAINT ck_fa_asset_status")
    op.execute("ALTER TABLE fa_asset ADD CHECK (status IN ('registered', 'removed'))")
