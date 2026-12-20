"""Store service visits, their parts and their document links."""
from alembic import op
import sqlalchemy as sa

revision = "maint_0002_visits"
down_revision = "maint_0001_records"
branch_labels = None
depends_on = None
creates = ("maint_visit", "maint_visit_part")


def upgrade():
    op.execute("""CREATE TABLE maint_visit (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, equipment VARCHAR(40) NOT NULL, request VARCHAR(40), schedule VARCHAR(40),
        customer_id VARCHAR(36) NOT NULL, visit_date DATE NOT NULL, minutes BIGINT NOT NULL CHECK (minutes >= 0),
        work_done TEXT NOT NULL, status VARCHAR(10) NOT NULL CHECK (status IN ('recorded', 'issued', 'billed', 'cancelled')),
        invoice_id VARCHAR(36), invoice_number VARCHAR(40), issue_posting_id VARCHAR(36),
        parts_issued BOOLEAN NOT NULL DEFAULT FALSE, prior_next_due DATE, prior_last_visit VARCHAR(40),
        UNIQUE (company_id, number), UNIQUE (company_id, id),
        FOREIGN KEY (company_id, equipment) REFERENCES maint_equipment(company_id, number),
        FOREIGN KEY (company_id, request) REFERENCES maint_request(company_id, number),
        FOREIGN KEY (company_id, schedule) REFERENCES maint_schedule(company_id, number),
        FOREIGN KEY (company_id, customer_id) REFERENCES party(company_id, id))""")
    op.execute("""CREATE TABLE maint_visit_part (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        visit_id VARCHAR(36) NOT NULL, line_no INTEGER NOT NULL, item_id VARCHAR(36) NOT NULL,
        quantity TEXT NOT NULL, warehouse_id VARCHAR(36) NOT NULL, warehouse_name VARCHAR(140) NOT NULL,
        lot VARCHAR(140), serial VARCHAR(140),
        UNIQUE (company_id, visit_id, line_no),
        FOREIGN KEY (company_id, visit_id) REFERENCES maint_visit(company_id, id),
        FOREIGN KEY (company_id, item_id) REFERENCES item(company_id, id))""")


def downgrade():
    bind = op.get_bind()
    if bind.exec_driver_sql("SHOW transaction_isolation").scalar_one() != "read committed":
        raise RuntimeError("Service visit records downgrade requires READ COMMITTED isolation.")
    bind.execute(sa.text("LOCK TABLE maint_visit, maint_visit_part IN ACCESS EXCLUSIVE MODE"))
    if any(bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first() for table in creates):
        raise RuntimeError("Service visit records exist. The tables cannot be removed.")
    for table in reversed(creates):
        op.drop_table(table)
