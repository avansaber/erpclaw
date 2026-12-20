"""Create each work order's operations as frozen at its release, with what its completions absorbed."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0006_work_order_operations"
down_revision = "mfg_0005_work_centers"
branch_labels = None
depends_on = None
creates = ("mfg_work_order_operation",)

VALUE = r"'^(0|[1-9][0-9]*)(\.[0-9]+)?$'"

DDL = f"""CREATE TABLE mfg_work_order_operation (
    id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, order_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL, sequence INTEGER NOT NULL, operation VARCHAR(100) NOT NULL,
    work_center_id VARCHAR(36) NOT NULL, hour_rate VARCHAR(40) NOT NULL, expense_account_id VARCHAR(36) NOT NULL,
    minutes VARCHAR(40) NOT NULL, fixed_time BOOLEAN NOT NULL, planned_cost VARCHAR(40) NOT NULL,
    absorbed VARCHAR(40) NOT NULL,
    FOREIGN KEY (company_id, order_id) REFERENCES mfg_work_order(company_id, id),
    FOREIGN KEY (company_id, work_center_id) REFERENCES mfg_work_center(company_id, id),
    FOREIGN KEY (company_id, expense_account_id) REFERENCES account(company_id, id),
    UNIQUE (company_id, id), UNIQUE (order_id, line_no),
    CONSTRAINT ck_mfg_work_order_operation_line_no CHECK (line_no > 0),
    CONSTRAINT ck_mfg_work_order_operation_sequence CHECK (sequence > 0),
    CONSTRAINT ck_mfg_work_order_operation_hour_rate CHECK (hour_rate ~ {VALUE}),
    CONSTRAINT ck_mfg_work_order_operation_minutes CHECK (minutes ~ {VALUE}),
    CONSTRAINT ck_mfg_work_order_operation_planned_cost CHECK (planned_cost ~ {VALUE}),
    CONSTRAINT ck_mfg_work_order_operation_absorbed CHECK (absorbed ~ {VALUE}),
    CONSTRAINT ck_mfg_work_order_operation_within CHECK (absorbed::numeric <= planned_cost::numeric))"""
# a frozen row keeps every column but what is absorbed: the rate, account and minutes never move after the release
FIXED = ("id, company_id, order_id, line_no, sequence, operation, work_center_id, hour_rate, expense_account_id, "
         "minutes, fixed_time, planned_cost")


def upgrade():
    op.execute(DDL)
    table = creates[0]  # mfg_0001_bom's refusal function
    op.execute(f"CREATE TRIGGER {table}_fixed BEFORE UPDATE OF {FIXED} ON {table} FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute(f"CREATE TRIGGER {table}_no_delete BEFORE DELETE ON {table} FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    # Refused while a frozen work order operation is in the books (it would be lost); a Python guard, as mfg_0003 to
    # mfg_0005: the migration lint leaves a downgrade's refusal out by design.
    if op.get_bind().execute(sa.text("SELECT 1 FROM mfg_work_order_operation LIMIT 1")).first() is not None:
        raise RuntimeError("a frozen work order operation is in the books; this downgrade would lose it")
    op.execute("DROP TABLE mfg_work_order_operation")
