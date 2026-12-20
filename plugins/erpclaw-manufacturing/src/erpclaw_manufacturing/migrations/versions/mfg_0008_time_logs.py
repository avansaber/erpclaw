"""Store frozen operation modes, time logs and finished receipt tracking."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0008_time_logs"
down_revision = "mfg_0007_planning_settings"
branch_labels = None
depends_on = None
creates = ("mfg_time_log",)

VALUE = r"'^(0|[1-9][0-9]*)(\.[0-9]+)?$'"
QTY = r"'^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$'"
MODES = "mode IN ('planned', 'actual')"
WITHIN = "absorbed::numeric <= planned_cost::numeric"
OPERATIONS = "mfg_work_order_operation"
BILL = "mfg_bom_operation_line"
COMPLETION = "mfg_work_order_completion"
LOG = "mfg_time_log"

DDL = f"""CREATE TABLE mfg_time_log (
    id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, order_id VARCHAR(36) NOT NULL,
    operation_id VARCHAR(36) NOT NULL, log_no INTEGER NOT NULL, operation_key VARCHAR(100) NOT NULL,
    minutes VARCHAR(40) NOT NULL, good VARCHAR(40) NOT NULL, cost VARCHAR(40) NOT NULL,
    CONSTRAINT fk_mfg_time_log_operation FOREIGN KEY (company_id, order_id, operation_id)
        REFERENCES mfg_work_order_operation(company_id, order_id, id),
    UNIQUE (order_id, log_no), UNIQUE (company_id, operation_key),
    CONSTRAINT ck_mfg_time_log_no CHECK (log_no > 0),
    CONSTRAINT ck_mfg_time_log_minutes CHECK (minutes ~ {QTY} AND minutes ~ '[1-9]'),
    CONSTRAINT ck_mfg_time_log_good CHECK (good ~ {QTY} AND good ~ '[1-9]'),
    CONSTRAINT ck_mfg_time_log_cost CHECK (cost ~ {VALUE}))"""


def upgrade():
    for table in (BILL, OPERATIONS):
        op.add_column(table, sa.Column("mode", sa.String(7), nullable=False, server_default="planned"))
        op.create_check_constraint(f"ck_{table}_mode", table, MODES)
    op.add_column(OPERATIONS, sa.Column("absorbed_units", sa.String(40), nullable=False, server_default="0"))
    op.create_check_constraint(f"ck_{OPERATIONS}_absorbed_units", OPERATIONS, f"absorbed_units ~ {QTY}")
    op.drop_constraint(f"ck_{OPERATIONS}_within", OPERATIONS, type_="check")
    op.create_check_constraint(f"ck_{OPERATIONS}_within", OPERATIONS, f"mode = 'actual' OR {WITHIN}")
    op.create_unique_constraint("uq_mfg_work_order_operation_order", OPERATIONS, ["company_id", "order_id", "id"])
    op.add_column(COMPLETION, sa.Column("lot", sa.String(60)))
    op.add_column(COMPLETION, sa.Column("serial", sa.String(60)))
    # A restore builds the empty manufacturing schema before stock, then restores the saved rows.
    if op.get_bind().execute(sa.text(f"SELECT 1 FROM {COMPLETION} LIMIT 1")).first() is not None:
        op.execute(f"ALTER TABLE {COMPLETION} DISABLE TRIGGER {COMPLETION}_no_change")
        op.execute(f"""UPDATE {COMPLETION} AS completion SET lot = lot.number, serial = serial.number
            FROM stock_ledger_entry AS receipt
            LEFT JOIN stock_lot AS lot ON lot.company_id = receipt.company_id AND lot.id = receipt.lot_id
            LEFT JOIN stock_serial AS serial ON serial.company_id = receipt.company_id AND serial.id = receipt.serial_id
            WHERE receipt.company_id = completion.company_id AND receipt.voucher_id = completion.id
              AND receipt.voucher_type = 'mfg_completion' AND receipt.line_no = completion.finished_line_no
              AND receipt.direction = 'in' AND (receipt.lot_id IS NOT NULL OR receipt.serial_id IS NOT NULL)""")
        op.execute(f"ALTER TABLE {COMPLETION} ENABLE TRIGGER {COMPLETION}_no_change")
    op.execute(DDL)
    op.execute(f"CREATE TRIGGER {OPERATIONS}_mode_fixed BEFORE UPDATE OF mode ON {OPERATIONS} FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute(f"CREATE TRIGGER {LOG}_no_change BEFORE UPDATE OR DELETE ON {LOG} FOR EACH ROW "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")
    op.execute(f"CREATE TRIGGER {LOG}_no_truncate BEFORE TRUNCATE ON {LOG} FOR EACH STATEMENT "
               "EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    conn = op.get_bind()
    for query in (
        f"SELECT 1 FROM {LOG} LIMIT 1",
        f"SELECT 1 FROM {BILL} WHERE mode <> 'planned' LIMIT 1",
        f"SELECT 1 FROM {OPERATIONS} WHERE mode <> 'planned' OR absorbed_units::numeric <> 0 "
        f"OR NOT ({WITHIN}) LIMIT 1",
        f"SELECT 1 FROM {COMPLETION} WHERE lot IS NOT NULL OR serial IS NOT NULL LIMIT 1",
    ):
        if conn.execute(sa.text(query)).first() is not None:
            raise RuntimeError("this downgrade would lose operation costing or finished tracking data")
    op.drop_table(LOG)
    op.drop_column(COMPLETION, "serial")
    op.drop_column(COMPLETION, "lot")
    op.execute(f"DROP TRIGGER {OPERATIONS}_mode_fixed ON {OPERATIONS}")
    op.drop_constraint("uq_mfg_work_order_operation_order", OPERATIONS, type_="unique")
    op.drop_constraint(f"ck_{OPERATIONS}_within", OPERATIONS, type_="check")
    op.create_check_constraint(f"ck_{OPERATIONS}_within", OPERATIONS, WITHIN)
    op.drop_constraint(f"ck_{OPERATIONS}_absorbed_units", OPERATIONS, type_="check")
    op.drop_column(OPERATIONS, "absorbed_units")
    for table in (OPERATIONS, BILL):
        op.drop_constraint(f"ck_{table}_mode", table, type_="check")
        op.drop_column(table, "mode")
