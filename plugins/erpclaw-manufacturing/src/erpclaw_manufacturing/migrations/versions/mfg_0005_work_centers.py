"""Create the work centers, the operations, and each bill of materials revision's append-only operations list."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0005_work_centers"
down_revision = "mfg_0004_work_order"
branch_labels = None
depends_on = None
creates = ("mfg_work_center", "mfg_operation", "mfg_bom_operation_line")

VALUE = r"'^(0|[1-9][0-9]*)(\.[0-9]+)?$'"
MINUTES = r"'^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$'"

DDL = (
    f"""CREATE TABLE mfg_work_center (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        name VARCHAR(100) NOT NULL, hour_rate VARCHAR(40) NOT NULL, expense_account_id VARCHAR(36) NOT NULL,
        active BOOLEAN NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, expense_account_id) REFERENCES account(company_id, id),
        UNIQUE (company_id, id), UNIQUE (company_id, name),
        CONSTRAINT ck_mfg_work_center_hour_rate CHECK (hour_rate ~ {VALUE}))""",
    f"""CREATE TABLE mfg_operation (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        name VARCHAR(100) NOT NULL, default_work_center_id VARCHAR(36) NOT NULL,
        default_minutes VARCHAR(40) NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, default_work_center_id) REFERENCES mfg_work_center(company_id, id),
        UNIQUE (company_id, id), UNIQUE (company_id, name),
        CONSTRAINT ck_mfg_operation_default_minutes CHECK (default_minutes ~ {MINUTES} AND default_minutes ~ '[1-9]'))""",
    f"""CREATE TABLE mfg_bom_operation_line (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, rev_id VARCHAR(36) NOT NULL,
        line_no INTEGER NOT NULL, sequence INTEGER NOT NULL, operation VARCHAR(100) NOT NULL,
        operation_id VARCHAR(36), work_center_id VARCHAR(36) NOT NULL, minutes VARCHAR(40) NOT NULL,
        fixed_time BOOLEAN NOT NULL,
        FOREIGN KEY (company_id, rev_id) REFERENCES mfg_bom_rev(company_id, id),
        FOREIGN KEY (company_id, operation_id) REFERENCES mfg_operation(company_id, id),
        FOREIGN KEY (company_id, work_center_id) REFERENCES mfg_work_center(company_id, id),
        UNIQUE (rev_id, line_no),
        CONSTRAINT ck_mfg_bom_operation_line_line_no CHECK (line_no > 0),
        CONSTRAINT ck_mfg_bom_operation_line_sequence CHECK (sequence > 0),
        CONSTRAINT ck_mfg_bom_operation_line_minutes CHECK (minutes ~ {MINUTES} AND minutes ~ '[1-9]'))""",
)


def upgrade():
    for ddl in DDL:
        op.execute(ddl)
    # a changed operations list is a new revision: the lines are append-only, as the bills of materials are
    # (mfg_0001_bom's refusal function); the two masters change only through the columns the runtime role may update
    table = "mfg_bom_operation_line"
    op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    # Refused while a work center is in the books (it would be lost); a Python guard, as mfg_0003 and mfg_0004.
    if op.get_bind().execute(sa.text("SELECT 1 FROM mfg_work_center LIMIT 1")).first() is not None:
        raise RuntimeError("a work center is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.execute(f"DROP TABLE {table}")
