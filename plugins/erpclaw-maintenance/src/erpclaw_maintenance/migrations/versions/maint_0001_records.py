"""Create the equipment, service request and preventive schedule records."""
from alembic import op
import sqlalchemy as sa

revision = "maint_0001_records"
down_revision = None
branch_labels = ("maintenance",)
depends_on = None
creates = ("maint_equipment", "maint_request", "maint_schedule")

DDL = (
    """CREATE TABLE maint_equipment (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, name VARCHAR(200) NOT NULL,
        customer_id VARCHAR(36) NOT NULL, item_id VARCHAR(36), serial TEXT, note TEXT,
        active BOOLEAN NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        UNIQUE (company_id, number),
        FOREIGN KEY (company_id, customer_id) REFERENCES party(company_id, id),
        FOREIGN KEY (company_id, item_id) REFERENCES item(company_id, id),
        CHECK (serial IS NULL OR item_id IS NOT NULL))""",
    """CREATE UNIQUE INDEX uq_maint_equipment_active_serial ON maint_equipment (company_id, item_id, serial)
        WHERE active AND serial IS NOT NULL""",
    """CREATE TABLE maint_request (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, subject VARCHAR(200) NOT NULL,
        customer_id VARCHAR(36) NOT NULL, equipment VARCHAR(40), due_date DATE, note TEXT,
        status VARCHAR(10) NOT NULL CHECK (status IN ('open', 'closed', 'cancelled')),
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        UNIQUE (company_id, number),
        FOREIGN KEY (company_id, customer_id) REFERENCES party(company_id, id),
        FOREIGN KEY (company_id, equipment) REFERENCES maint_equipment(company_id, number))""",
    """CREATE TABLE maint_schedule (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, equipment VARCHAR(40) NOT NULL, title VARCHAR(200) NOT NULL,
        interval_days BIGINT NOT NULL CHECK (interval_days >= 1),
        next_due DATE NOT NULL, note TEXT, active BOOLEAN NOT NULL,
        last_visit VARCHAR(40), created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        UNIQUE (company_id, number),
        FOREIGN KEY (company_id, equipment) REFERENCES maint_equipment(company_id, number))""",
)


def upgrade():
    for ddl in DDL:
        op.execute(ddl)


def downgrade():
    bind = op.get_bind()
    if bind.exec_driver_sql("SHOW transaction_isolation").scalar_one() != "read committed":
        raise RuntimeError("Maintenance records downgrade requires READ COMMITTED isolation.")
    # Hold the tables through the emptiness check and drops.
    bind.execute(sa.text(f"LOCK TABLE {', '.join(creates)} IN ACCESS EXCLUSIVE MODE"))
    if any(bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first() for table in creates):
        raise RuntimeError("Maintenance records exist. The tables cannot be removed.")
    for table in reversed(creates):
        op.drop_table(table)
