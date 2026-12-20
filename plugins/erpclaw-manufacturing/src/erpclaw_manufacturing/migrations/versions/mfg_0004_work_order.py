"""Create the work orders, their frozen lines and their append-only completions."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0004_work_order"
down_revision = "mfg_0003_kit_build"
branch_labels = None
depends_on = None
creates = ("mfg_work_order", "mfg_work_order_line", "mfg_work_order_completion")

VALUE = r"'^(0|[1-9][0-9]*)(\.[0-9]+)?$'"
QTY = r"'^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$'"

DDL = (
    f"""CREATE TABLE mfg_work_order (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, finished_item_id VARCHAR(36) NOT NULL, warehouse_id VARCHAR(36) NOT NULL,
        qty VARCHAR(40) NOT NULL, rev_id VARCHAR(36), status VARCHAR(16) NOT NULL, order_date DATE NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, finished_item_id) REFERENCES item(company_id, id),
        FOREIGN KEY (company_id, rev_id) REFERENCES mfg_bom_rev(company_id, id),
        UNIQUE (company_id, id), UNIQUE (company_id, number),
        CONSTRAINT ck_mfg_work_order_qty_positive CHECK (qty ~ {QTY} AND qty ~ '[1-9]'),
        CONSTRAINT ck_mfg_work_order_status CHECK (status IN ('draft', 'released', 'closed', 'cancelled')))""",
    f"""CREATE TABLE mfg_work_order_line (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, order_id VARCHAR(36) NOT NULL,
        line_no INTEGER NOT NULL, component_item_id VARCHAR(36) NOT NULL, qty VARCHAR(40) NOT NULL,
        FOREIGN KEY (company_id, order_id) REFERENCES mfg_work_order(company_id, id),
        FOREIGN KEY (company_id, component_item_id) REFERENCES item(company_id, id),
        UNIQUE (order_id, line_no), UNIQUE (order_id, component_item_id),
        CONSTRAINT ck_mfg_work_order_line_line_no CHECK (line_no > 0),
        CONSTRAINT ck_mfg_work_order_line_qty_positive CHECK (qty ~ {QTY} AND qty ~ '[1-9]'))""",
    f"""CREATE TABLE mfg_work_order_completion (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        order_id VARCHAR(36) NOT NULL, completion_no INTEGER NOT NULL, good VARCHAR(40) NOT NULL,
        scrapped VARCHAR(40) NOT NULL, value VARCHAR(40) NOT NULL, posting_id VARCHAR(36) REFERENCES posting(id),
        finished_line_no INTEGER NOT NULL, components TEXT NOT NULL, posting_date DATE NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, order_id) REFERENCES mfg_work_order(company_id, id),
        UNIQUE (company_id, id), UNIQUE (order_id, completion_no),
        CONSTRAINT ck_mfg_work_order_completion_no CHECK (completion_no > 0),
        CONSTRAINT ck_mfg_work_order_completion_good CHECK (good ~ {QTY} AND good ~ '[1-9]'),
        CONSTRAINT ck_mfg_work_order_completion_scrapped CHECK (scrapped ~ {QTY}),
        CONSTRAINT ck_mfg_work_order_completion_value CHECK (value ~ {VALUE}),
        CONSTRAINT ck_mfg_work_order_completion_line_no CHECK (finished_line_no > 0))""",
)
# an order keeps every column but its state as it was made: what it makes, from what, and when
FIXED = "id, company_id, number, finished_item_id, warehouse_id, qty, rev_id, order_date, created_at"


def upgrade():
    for ddl in DDL:
        op.execute(ddl)
    op.execute(f"CREATE TRIGGER mfg_work_order_fixed BEFORE UPDATE OF {FIXED} ON mfg_work_order FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute("CREATE TRIGGER mfg_work_order_no_delete BEFORE DELETE ON mfg_work_order FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute("CREATE TRIGGER mfg_work_order_no_truncate BEFORE TRUNCATE ON mfg_work_order FOR EACH STATEMENT "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    for table in creates[1:]:  # append-only, as the bills of materials are (mfg_0001_bom's refusal function)
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION erpclaw_mfg_refuse()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    # Refused while a work order is in the books (it would be lost); else the tables go. A Python guard, as mfg_0003:
    # the migration lint leaves a downgrade's refusal out by design.
    if op.get_bind().execute(sa.text("SELECT 1 FROM mfg_work_order LIMIT 1")).first() is not None:
        raise RuntimeError("a work order is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.execute(f"DROP TABLE {table}")
