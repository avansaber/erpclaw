"""Pin the original finished receipt's lot and serial IDs on each completion."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0009_finished_tracking_ids"
down_revision = "mfg_0008_time_logs"
branch_labels = None
depends_on = None
creates = ()

COMPLETION = "mfg_work_order_completion"


def upgrade():
    op.add_column(COMPLETION, sa.Column("lot_id", sa.String(36)), if_not_exists=True)
    op.add_column(COMPLETION, sa.Column("serial_id", sa.String(36)), if_not_exists=True)
    # A restore can create the empty manufacturing tables before the stock tables.
    conn = op.get_bind()
    if conn.execute(sa.text(f"SELECT 1 FROM {COMPLETION} LIMIT 1")).first() is None:
        return
    op.execute(f"ALTER TABLE {COMPLETION} DISABLE TRIGGER {COMPLETION}_no_change")
    op.execute(f"""UPDATE {COMPLETION} AS completion
        SET lot_id = receipt.lot_id, serial_id = receipt.serial_id
        FROM stock_ledger_entry AS receipt
        WHERE receipt.company_id = completion.company_id AND receipt.voucher_id = completion.id
          AND receipt.voucher_type = 'mfg_completion' AND receipt.line_no = completion.finished_line_no
          AND receipt.direction = 'in' AND receipt.reverses_entry_id IS NULL
          AND (receipt.lot_id IS NOT NULL OR receipt.serial_id IS NOT NULL)
          AND (completion.lot_id, completion.serial_id) IS DISTINCT FROM (receipt.lot_id, receipt.serial_id)""")
    op.execute(f"ALTER TABLE {COMPLETION} ENABLE TRIGGER {COMPLETION}_no_change")


def downgrade():
    op.drop_column(COMPLETION, "serial_id")
    op.drop_column(COMPLETION, "lot_id")
