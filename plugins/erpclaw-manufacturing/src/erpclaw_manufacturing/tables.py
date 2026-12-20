"""Append-only bills of materials and their operation keys, the kit builds and unbuilds made from them, and the
work orders with their frozen lines and their completions; the work centers and operations, each revision's
append-only operations list, and each work order's operations as frozen at its release."""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer,
                        String, Table, Text, UniqueConstraint)
from erpclaw_core.db import APPEND, Runtime, metadata, rate_check

revision = Table(
    "mfg_bom_rev", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("finished_item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("rev_no", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "finished_item_id"], ["item.company_id", "item.id"]),
    UniqueConstraint("company_id", "id"),
    UniqueConstraint("company_id", "finished_item_id", "rev_no"),
    CheckConstraint("rev_no > 0", name="mfg_bom_rev_rev_no_check"),
)
line = Table(
    "mfg_bom_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("rev_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("component_item_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    ForeignKeyConstraint(["company_id", "component_item_id"], ["item.company_id", "item.id"]),
    UniqueConstraint("rev_id", "line_no"), UniqueConstraint("rev_id", "component_item_id"),
    CheckConstraint("line_no > 0", name="mfg_bom_line_line_no_check"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_bom_line_qty_positive"),
)
operation = Table(
    "mfg_bom_operation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("operation_key", String(100), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("rev_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    UniqueConstraint("company_id", "operation_key"),
)
VALUE = r"^(0|[1-9][0-9]*)(\.[0-9]+)?$"  # a value as exact text: plain, never negative
kit_build = Table(  # one per build voucher: its kit, quantity and cost, and where the kit's stock line is
    "mfg_kit_build", metadata,
    Column("id", String(36), primary_key=True),  # the build voucher's id, which its stock rows and posting carry
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("kit_item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),
    Column("total_cost", String(40), nullable=False),
    Column("rev_id", String(36), nullable=False),
    Column("posting_id", String(36), ForeignKey("posting.id")),  # none when the components cost nothing
    Column("kit_line_no", Integer, nullable=False),
    Column("components", Text, nullable=False),  # each component's item, quantity, cost and lot, as JSON
    Column("posting_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "kit_item_id"], ["item.company_id", "item.id"]),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "number"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_kit_build_qty_positive"),
    CheckConstraint(f"total_cost ~ '{VALUE}'", name="ck_mfg_kit_build_total_cost"),
    CheckConstraint("kit_line_no > 0", name="ck_mfg_kit_build_kit_line_no"),
)
kit_unbuild = Table(  # one per unbuild voucher, against one build
    "mfg_kit_unbuild", metadata,
    Column("id", String(36), primary_key=True),  # the unbuild voucher's id
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("build_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),
    Column("value", String(40), nullable=False),
    Column("posting_id", String(36), ForeignKey("posting.id")),
    Column("posting_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "build_id"], ["mfg_kit_build.company_id", "mfg_kit_build.id"]),
    UniqueConstraint("company_id", "number"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_kit_unbuild_qty_positive"),
    CheckConstraint(f"value ~ '{VALUE}'", name="ck_mfg_kit_unbuild_value"),
)
ORDER_STATES = ("draft", "released", "closed", "cancelled")
work_order = Table(  # one per work order; only its state moves, from draft to released to closed, or to cancelled
    "mfg_work_order", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("finished_item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),  # the quantity ordered, in the finished item's stock unit
    Column("rev_id", String(36)),  # the pinned bill of materials revision; none when the lines were given by hand
    Column("status", String(16), nullable=False),
    Column("order_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "finished_item_id"], ["item.company_id", "item.id"]),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "number"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_work_order_qty_positive"),
    CheckConstraint("status IN ('draft', 'released', 'closed', 'cancelled')", name="ck_mfg_work_order_status"),
)
work_order_line = Table(  # what one finished unit of the order consumes, written when the order is made
    "mfg_work_order_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("component_item_id", String(36), nullable=False),
    Column("qty", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "order_id"], ["mfg_work_order.company_id", "mfg_work_order.id"]),
    ForeignKeyConstraint(["company_id", "component_item_id"], ["item.company_id", "item.id"]),
    UniqueConstraint("order_id", "line_no"), UniqueConstraint("order_id", "component_item_id"),
    CheckConstraint("line_no > 0", name="ck_mfg_work_order_line_line_no"),
    CheckConstraint(rate_check("qty"), name="ck_mfg_work_order_line_qty_positive"),
)
QTY_OR_ZERO = r"^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$"  # a quantity that may be zero: the scrapped units
work_order_completion = Table(  # one per completion voucher: its good and scrapped units, and what they cost
    "mfg_work_order_completion", metadata,
    Column("id", String(36), primary_key=True),  # the completion voucher's id, which its stock rows and posting carry
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("completion_no", Integer, nullable=False),
    Column("good", String(40), nullable=False),
    Column("scrapped", String(40), nullable=False),
    # what the good units are received at: the consumed stock cost, whole, and the operations' share, if any
    Column("value", String(40), nullable=False),
    Column("posting_id", String(36), ForeignKey("posting.id")),  # none when the components cost nothing
    Column("finished_line_no", Integer, nullable=False),
    Column("components", Text, nullable=False),  # each component's item, quantity, cost and lot, as JSON
    Column("posting_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("lot", String(60)),
    Column("serial", String(60)),
    Column("lot_id", String(36)),
    Column("serial_id", String(36)),
    ForeignKeyConstraint(["company_id", "order_id"], ["mfg_work_order.company_id", "mfg_work_order.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("order_id", "completion_no"),
    CheckConstraint("completion_no > 0", name="ck_mfg_work_order_completion_no"),
    CheckConstraint(rate_check("good"), name="ck_mfg_work_order_completion_good"),
    CheckConstraint(f"scrapped ~ '{QTY_OR_ZERO}'", name="ck_mfg_work_order_completion_scrapped"),
    CheckConstraint(f"value ~ '{VALUE}'", name="ck_mfg_work_order_completion_value"),
    CheckConstraint("finished_line_no > 0", name="ck_mfg_work_order_completion_line_no"),
)
work_center = Table(  # where an operation runs: its hour rate of machine and overhead cost, and where that is absorbed
    "mfg_work_center", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(100), nullable=False),
    Column("hour_rate", String(40), nullable=False),  # in the books currency, at its scale, as exact text
    Column("expense_account_id", String(36), nullable=False),
    Column("active", Boolean, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "expense_account_id"], ["account.company_id", "account.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "name"),
    CheckConstraint(f"hour_rate ~ '{VALUE}'", name="ck_mfg_work_center_hour_rate"),
)
operation_master = Table(  # a named step with the work center and minutes a bill of materials takes by default
    "mfg_operation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(100), nullable=False),
    Column("default_work_center_id", String(36), nullable=False),
    Column("default_minutes", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "default_work_center_id"],
                         ["mfg_work_center.company_id", "mfg_work_center.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("company_id", "name"),
    CheckConstraint(rate_check("default_minutes"), name="ck_mfg_operation_default_minutes"),
)
bom_operation_line = Table(  # one revision's operations, in order: never a rate, which the read takes from today
    "mfg_bom_operation_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("rev_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("operation", String(100), nullable=False),
    Column("operation_id", String(36)),  # the saved operation the line names, if it names one
    Column("work_center_id", String(36), nullable=False),
    Column("minutes", String(40), nullable=False),  # for one unit, or once for the order when fixed-time
    Column("fixed_time", Boolean, nullable=False),
    Column("mode", String(7), nullable=False, server_default="planned"),
    ForeignKeyConstraint(["company_id", "rev_id"], ["mfg_bom_rev.company_id", "mfg_bom_rev.id"]),
    ForeignKeyConstraint(["company_id", "operation_id"], ["mfg_operation.company_id", "mfg_operation.id"]),
    ForeignKeyConstraint(["company_id", "work_center_id"], ["mfg_work_center.company_id", "mfg_work_center.id"]),
    UniqueConstraint("rev_id", "line_no"),
    CheckConstraint("line_no > 0", name="ck_mfg_bom_operation_line_line_no"),
    CheckConstraint("sequence > 0", name="ck_mfg_bom_operation_line_sequence"),
    CheckConstraint(rate_check("minutes"), name="ck_mfg_bom_operation_line_minutes"),
    CheckConstraint("mode IN ('planned', 'actual')", name="ck_mfg_bom_operation_line_mode"),
)
work_order_operation = Table(  # an order's operations as frozen at its release, and what its completions absorbed
    "mfg_work_order_operation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("operation", String(100), nullable=False),
    Column("work_center_id", String(36), nullable=False),
    Column("hour_rate", String(40), nullable=False),  # the work center's rate on the day of the release
    Column("expense_account_id", String(36), nullable=False),  # the work center's account that day: the one credited
    Column("minutes", String(40), nullable=False),  # for the whole order: one unit's times the quantity, or once
    Column("fixed_time", Boolean, nullable=False),
    Column("planned_cost", String(40), nullable=False),  # rate x minutes / 60, rounded once
    Column("absorbed", String(40), nullable=False),  # the shares the completions posted, net of a cancel
    Column("mode", String(7), nullable=False, server_default="planned"),
    Column("absorbed_units", String(40), nullable=False, server_default="0"),  # logged units taken into stock
    ForeignKeyConstraint(["company_id", "order_id"], ["mfg_work_order.company_id", "mfg_work_order.id"]),
    ForeignKeyConstraint(["company_id", "work_center_id"], ["mfg_work_center.company_id", "mfg_work_center.id"]),
    ForeignKeyConstraint(["company_id", "expense_account_id"], ["account.company_id", "account.id"]),
    UniqueConstraint("company_id", "id"), UniqueConstraint("order_id", "line_no"),
    UniqueConstraint("company_id", "order_id", "id", name="uq_mfg_work_order_operation_order"),
    CheckConstraint("line_no > 0", name="ck_mfg_work_order_operation_line_no"),
    CheckConstraint("sequence > 0", name="ck_mfg_work_order_operation_sequence"),
    CheckConstraint(f"hour_rate ~ '{VALUE}'", name="ck_mfg_work_order_operation_hour_rate"),
    CheckConstraint(f"minutes ~ '{VALUE}'", name="ck_mfg_work_order_operation_minutes"),
    CheckConstraint(f"planned_cost ~ '{VALUE}'", name="ck_mfg_work_order_operation_planned_cost"),
    CheckConstraint(f"absorbed ~ '{VALUE}'", name="ck_mfg_work_order_operation_absorbed"),
    CheckConstraint("mode IN ('planned', 'actual')", name="ck_mfg_work_order_operation_mode"),
    CheckConstraint(f"absorbed_units ~ '{QTY_OR_ZERO}'", name="ck_mfg_work_order_operation_absorbed_units"),
    CheckConstraint("mode = 'actual' OR absorbed::numeric <= planned_cost::numeric",
                    name="ck_mfg_work_order_operation_within"),
)
time_log = Table(
    "mfg_time_log", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("order_id", String(36), nullable=False),
    Column("operation_id", String(36), nullable=False),
    Column("log_no", Integer, nullable=False),
    Column("operation_key", String(100), nullable=False),
    Column("minutes", String(40), nullable=False),
    Column("good", String(40), nullable=False),
    Column("cost", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "order_id", "operation_id"],
                         ["mfg_work_order_operation.company_id", "mfg_work_order_operation.order_id",
                          "mfg_work_order_operation.id"], name="fk_mfg_time_log_operation"),
    UniqueConstraint("order_id", "log_no"), UniqueConstraint("company_id", "operation_key"),
    CheckConstraint("log_no > 0", name="ck_mfg_time_log_no"),
    CheckConstraint(rate_check("minutes"), name="ck_mfg_time_log_minutes"),
    CheckConstraint(rate_check("good"), name="ck_mfg_time_log_good"),
    CheckConstraint(f"cost ~ '{VALUE}'", name="ck_mfg_time_log_cost"),
)
planning_settings = Table(
    "mfg_planning_settings", metadata,
    Column("company_id", String(36), ForeignKey("company.id"), primary_key=True),
    Column("lead_days", Integer, nullable=False),
    Column("horizon_days", Integer, nullable=False),
    CheckConstraint("lead_days >= 0", name="ck_mfg_planning_lead_days"),
    CheckConstraint("horizon_days >= 1", name="ck_mfg_planning_horizon_days"),
)
TABLES = (revision, line, operation, kit_build, kit_unbuild, work_order, work_order_line, work_order_completion,
          work_center, operation_master, bom_operation_line, work_order_operation, planning_settings, time_log)
for _table in TABLES:
    _table.info["owner"] = "manufacturing"
    _table.info["runtime"] = APPEND
work_order.info["runtime"] = Runtime(insert=True, update=("status",))  # release, close and cancel move the state
# a completion adds its shares to what is absorbed, and a cancel takes them back; nothing else of the row changes
work_order_operation.info["runtime"] = Runtime(insert=True, update=("absorbed", "absorbed_units"))
# the change and archive cards write these columns, and nothing else ever changes a work center
work_center.info["runtime"] = Runtime(insert=True, update=("name", "hour_rate", "expense_account_id", "active"))
planning_settings.info["runtime"] = Runtime(insert=True, update=("lead_days", "horizon_days"))
