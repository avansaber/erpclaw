"""Tables owned by the stock plugin (prefix stock_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the core books rules: every reference to a
company-owned row is a composite key with `company_id`; values are `MoneyText` at the company currency's scale, zero
or positive; quantities are canonical decimals of at most four places, never rounded to money scale. The stock ledger,
its FIFO layers and their takes are append only (the branch's triggers refuse an update or a delete, as for
`ledger_entry`); every other table is insert only. A head is the row the service rewrites: the latest sequence,
quantity, value and date of an item in a warehouse, rewritten by the stock service under the chain head's lock.
Where a serial is and what it did come from its entries, never from a status column; a move's lines are its stock
ledger entries, an `out` at the source and an `in` at the target with the same `line_no`.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        Integer, String, Table, UniqueConstraint)

from erpclaw_core.db import APPEND, MoneyText, Qty, Runtime, metadata, rate_check, scale_check, sign_check

METHODS = ("fifo", "moving_average")


def qty_check(column: str) -> str:
    """CHECK for a quantity left on hand: canonical decimal text (no trailing zeros), zero or positive, at most four
    places."""
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{0,3}}[1-9])?$'"


def _value(table: str, column: str) -> list:
    return [CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            CheckConstraint(sign_check(column, "not_negative"), name=f"ck_{table}_{column}_sign")]


def _qty(table: str, column: str) -> list:  # a moved quantity: positive, canonical, at most four places
    return [CheckConstraint(rate_check(column), name=f"ck_{table}_{column}_positive"),
            CheckConstraint(qty_check(column), name=f"ck_{table}_{column}_canonical")]


warehouse = Table(
    "stock_warehouse", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(140), nullable=False),
    Column("account_id", String(36), nullable=False),  # its inventory account (role stock)
    Column("is_default", Boolean, nullable=False),  # the company's default warehouse: at most one
    Column("position", Integer, nullable=False),  # its order of creation in the company: lists and options follow it
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_stock_warehouse_account"),
    UniqueConstraint("company_id", "id", name="uq_stock_warehouse_company_id"),
    UniqueConstraint("company_id", "name", name="uq_stock_warehouse_name"),
    UniqueConstraint("company_id", "position", name="uq_stock_warehouse_position"),
    CheckConstraint("position > 0", name="ck_stock_warehouse_position"),
    Index("uq_stock_warehouse_default", "company_id", unique=True, postgresql_where="is_default"),
)

stock_item = Table(
    "stock_item", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("method", String(14), nullable=False),
    Column("default_warehouse_id", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_item_item"),
    ForeignKeyConstraint(["company_id", "default_warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_item_default_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_item_company_id"),
    UniqueConstraint("company_id", "item_id", name="uq_stock_item_item"),
    CheckConstraint(f"method in {METHODS!r}", name="ck_stock_item_method"),
)

head = Table(
    "stock_head", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("last_seq", Integer, nullable=False),
    Column("qty", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("last_date", Date, nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_head_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_head_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_head_company_id"),
    UniqueConstraint("company_id", "item_id", "warehouse_id", name="uq_stock_head_pair"),
    CheckConstraint("last_seq > 0", name="ck_stock_head_seq"),
    CheckConstraint(qty_check("qty"), name="ck_stock_head_qty"),
    *_value("stock_head", "value"),
    CheckConstraint("qty::numeric > 0 OR value::numeric = 0", name="ck_stock_head_nothing_left_is_worth_nothing"),
)

entry = Table(
    "stock_ledger_entry", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("seq", Integer, nullable=False),
    Column("direction", String(3), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("qty_after", Qty, nullable=False),
    Column("value_after", MoneyText, nullable=False),
    Column("voucher_type", String(40), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("against_entry_id", String(36), nullable=True),  # a return: the issue it comes back against
    Column("reverses_entry_id", String(36), nullable=True),  # a reversal's mirror: the entry it mirrors
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("lot_id", String(36), nullable=True),
    Column("serial_id", String(36), nullable=True),
    Column("unit", String(20), nullable=True),  # the named unit the quantity below is in, if any
    Column("unit_qty", Qty, nullable=True),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_entry_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_entry_warehouse"),
    ForeignKeyConstraint(["company_id", "against_entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_entry_against"),
    ForeignKeyConstraint(["company_id", "reverses_entry_id"],
                         ["stock_ledger_entry.company_id", "stock_ledger_entry.id"], name="fk_stock_entry_reverses"),
    ForeignKeyConstraint(["company_id", "lot_id"], ["stock_lot.company_id", "stock_lot.id"],
                         name="fk_stock_entry_lot"),
    ForeignKeyConstraint(["company_id", "serial_id"], ["stock_serial.company_id", "stock_serial.id"],
                         name="fk_stock_entry_serial"),
    UniqueConstraint("company_id", "id", name="uq_stock_entry_company_id"),
    UniqueConstraint("company_id", "item_id", "warehouse_id", "seq", name="uq_stock_entry_seq"),
    UniqueConstraint("reverses_entry_id", name="uq_stock_entry_reversed_once"),
    CheckConstraint("seq > 0", name="ck_stock_entry_seq"),
    CheckConstraint("line_no > 0", name="ck_stock_entry_line"),
    CheckConstraint("direction in ('in','out','adj','cut')", name="ck_stock_entry_direction"),
    CheckConstraint("(unit is null) = (unit_qty is null)", name="ck_stock_entry_unit"),
    CheckConstraint(qty_check("unit_qty"), name="ck_stock_entry_unit_qty"),
    CheckConstraint("(serial_id is null or qty = '1')", name="ck_stock_entry_serial"),
    CheckConstraint("(direction in ('adj','cut') AND qty = '0') OR (direction not in ('adj','cut') AND " +
                    rate_check("qty") + ")", name="ck_stock_ledger_entry_qty_positive"),
    CheckConstraint(qty_check("qty"), name="ck_stock_ledger_entry_qty_canonical"),
    # a value-only entry: no quantity, a value above zero, against the entry it revalues; `adj` raises the value,
    # `cut` lowers it (the undo of a freight takes it back where the goods are now)
    CheckConstraint("direction not in ('adj','cut') OR (qty = '0' AND against_entry_id IS NOT NULL AND " +
                    sign_check("value", "positive") + ")",
                    name="ck_stock_entry_adj"),
    CheckConstraint(qty_check("qty_after"), name="ck_stock_ledger_entry_qty_after"),
    *_value("stock_ledger_entry", "value"),
    *_value("stock_ledger_entry", "value_after"),
)

layer = Table(  # FIFO only: one per incoming entry
    "stock_layer", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("entry_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("group_id", String(36), nullable=False),  # the layer it merged into, or its own id
    Column("lot_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_layer_entry"),
    ForeignKeyConstraint(["company_id", "group_id"], ["stock_layer.company_id", "stock_layer.id"],
                         name="fk_stock_layer_group"),
    ForeignKeyConstraint(["company_id", "lot_id"], ["stock_lot.company_id", "stock_lot.id"],
                         name="fk_stock_layer_lot"),
    UniqueConstraint("company_id", "id", name="uq_stock_layer_company_id"),
    UniqueConstraint("entry_id", name="uq_stock_layer_entry"),
    *_qty("stock_layer", "qty"),
    *_value("stock_layer", "value"),
)

take = Table(  # FIFO only: what an issue took from a group, or what a reversal gave back to it
    "stock_layer_take", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("entry_id", String(36), nullable=False),
    Column("group_id", String(36), nullable=False),
    Column("layer_id", String(36), nullable=True),  # a reversed receipt: its own layer
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("kind", String(9), nullable=False),
    ForeignKeyConstraint(["company_id", "entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_take_entry"),
    ForeignKeyConstraint(["company_id", "group_id"], ["stock_layer.company_id", "stock_layer.id"],
                         name="fk_stock_take_group"),
    ForeignKeyConstraint(["company_id", "layer_id"], ["stock_layer.company_id", "stock_layer.id"],
                         name="fk_stock_take_layer"),
    UniqueConstraint("company_id", "id", name="uq_stock_take_company_id"),
    CheckConstraint("kind in ('take','give_back')", name="ck_stock_take_kind"),
    *_qty("stock_layer_take", "qty"),
    *_value("stock_layer_take", "value"),
)

# Stock-owned vouchers. Count-only columns are a
# nullable storage foundation; only opening has a producer in this release slice.
voucher = Table(
    "stock_voucher", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("number", String(40), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("reason", String(140), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("count_plan_id", String(36), nullable=True),  # the count plan this voucher closes, if any
    ForeignKeyConstraint(["company_id", "count_plan_id"], ["stock_count_plan.company_id", "stock_count_plan.id"],
                         name="fk_stock_voucher_count_plan"),
    UniqueConstraint("company_id", "id", name="uq_stock_voucher_company_id"),
    UniqueConstraint("company_id", "number", name="uq_stock_voucher_number"),
    UniqueConstraint("company_id", "count_plan_id", name="uq_stock_voucher_count_plan"),
    CheckConstraint("kind in ('opening','count','write_off','goods_received','move')", name="ck_stock_voucher_kind"),
)

voucher_line = Table(
    "stock_voucher_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("qty_moved", Qty, nullable=False),
    Column("counted_qty", Qty, nullable=True),
    Column("books_qty", Qty, nullable=True),
    Column("rate", Qty, nullable=True),
    Column("direction", String(3), nullable=False),
    Column("value", MoneyText, nullable=False),
    Column("lot_id", String(36), nullable=True),
    Column("unit", String(20), nullable=True),
    Column("unit_qty", Qty, nullable=True),
    Column("bin_id", String(36), nullable=True),  # the bin this line counts, writes off or puts away into, if any
    ForeignKeyConstraint(["company_id", "voucher_id"], ["stock_voucher.company_id", "stock_voucher.id"],
                         name="fk_stock_voucher_line_voucher"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_voucher_line_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_voucher_line_warehouse"),
    ForeignKeyConstraint(["company_id", "lot_id"], ["stock_lot.company_id", "stock_lot.id"],
                         name="fk_stock_voucher_line_lot"),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_voucher_line_bin"),
    UniqueConstraint("company_id", "id", name="uq_stock_voucher_line_company_id"),
    UniqueConstraint("voucher_id", "line_no", name="uq_stock_voucher_line_number"),
    # one line for each lot, or for each place of an item: a count holds two bins of one item on two lines
    UniqueConstraint("voucher_id", "item_id", "warehouse_id", "lot_id", "bin_id", name="uq_stock_voucher_line_pair",
                     postgresql_nulls_not_distinct=True),
    CheckConstraint("line_no > 0", name="ck_stock_voucher_line_number"),
    CheckConstraint("direction in ('in','out')", name="ck_stock_voucher_line_direction"),
    CheckConstraint(qty_check("qty_moved"), name="ck_stock_voucher_line_qty"),
    CheckConstraint(qty_check("counted_qty"), name="ck_stock_voucher_line_counted_qty"),
    CheckConstraint(qty_check("books_qty"), name="ck_stock_voucher_line_books_qty"),
    *_qty("stock_voucher_line", "rate"),
    *_value("stock_voucher_line", "value"),
)

# Goods-received header; its ordered lines are stock ledger entries.
goods_received = Table(
    "stock_goods_received", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("supplier_id", String(36), nullable=False),
    Column("settlement", String(12), nullable=False),
    Column("account_id", String(36), nullable=False),
    Column("number", String(40), nullable=False),
    ForeignKeyConstraint(["company_id", "voucher_id"], ["stock_voucher.company_id", "stock_voucher.id"],
                         name="fk_stock_goods_received_voucher"),
    ForeignKeyConstraint(["company_id", "supplier_id"], ["party.company_id", "party.id"],
                         name="fk_stock_goods_received_supplier"),
    ForeignKeyConstraint(["company_id", "account_id"], ["account.company_id", "account.id"],
                         name="fk_stock_goods_received_account"),
    UniqueConstraint("company_id", "id", name="uq_stock_goods_received_company_id"),
    UniqueConstraint("company_id", "voucher_id", name="uq_stock_goods_received_voucher"),
    UniqueConstraint("company_id", "number", name="uq_stock_goods_received_number"),
    CheckConstraint("settlement in ('paid_now','still_owed')", name="ck_stock_goods_received_settlement"),
)

# Lots and serials. One lot belongs to one item; the same number may name lots of two items.
lot = Table(
    "stock_lot", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("number", String(60), nullable=False),
    Column("expiry_date", Date, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_lot_item"),
    UniqueConstraint("company_id", "id", name="uq_stock_lot_company_id"),
    UniqueConstraint("company_id", "item_id", "number", name="uq_stock_lot_number"),
    CheckConstraint("number <> ''", name="ck_stock_lot_number"),
)

serial = Table(
    "stock_serial", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("number", String(60), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_serial_item"),
    UniqueConstraint("company_id", "id", name="uq_stock_serial_company_id"),
    UniqueConstraint("company_id", "item_id", "number", name="uq_stock_serial_number"),
    CheckConstraint("number <> ''", name="ck_stock_serial_number"),
)

# Store requests and their lines. What was sent comes from live moves, so no sent column.
request = Table(
    "stock_request", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("request_date", Date, nullable=False),
    Column("source_warehouse_id", String(36), nullable=False),
    Column("target_warehouse_id", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "source_warehouse_id"],
                         ["stock_warehouse.company_id", "stock_warehouse.id"], name="fk_stock_request_source"),
    ForeignKeyConstraint(["company_id", "target_warehouse_id"],
                         ["stock_warehouse.company_id", "stock_warehouse.id"], name="fk_stock_request_target"),
    UniqueConstraint("company_id", "id", name="uq_stock_request_company_id"),
    UniqueConstraint("company_id", "number", name="uq_stock_request_number"),
    CheckConstraint("source_warehouse_id <> target_warehouse_id", name="ck_stock_request_warehouses"),
)

request_line = Table(
    "stock_request_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("request_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    ForeignKeyConstraint(["company_id", "request_id"], ["stock_request.company_id", "stock_request.id"],
                         name="fk_stock_request_line_request"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_request_line_item"),
    UniqueConstraint("company_id", "id", name="uq_stock_request_line_company_id"),
    UniqueConstraint("request_id", "line_no", name="uq_stock_request_line_number"),
    UniqueConstraint("request_id", "item_id", name="uq_stock_request_line_item"),
    CheckConstraint("line_no > 0", name="ck_stock_request_line_number"),
    *_qty("stock_request_line", "qty"),
)

# Moves between warehouses. A move's lines are its stock ledger entries, an `out` at the source and an `in`
# at the target with the same `line_no`.
move = Table(
    "stock_move", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("voucher_id", String(36), nullable=False),
    Column("source_warehouse_id", String(36), nullable=False),
    Column("target_warehouse_id", String(36), nullable=False),
    Column("request_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "voucher_id"], ["stock_voucher.company_id", "stock_voucher.id"],
                         name="fk_stock_move_voucher"),
    ForeignKeyConstraint(["company_id", "source_warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_move_source"),
    ForeignKeyConstraint(["company_id", "target_warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_move_target"),
    ForeignKeyConstraint(["company_id", "request_id"], ["stock_request.company_id", "stock_request.id"],
                         name="fk_stock_move_request"),
    UniqueConstraint("company_id", "id", name="uq_stock_move_company_id"),
    UniqueConstraint("company_id", "voucher_id", name="uq_stock_move_voucher"),
    CheckConstraint("source_warehouse_id <> target_warehouse_id", name="ck_stock_move_warehouses"),
)

# Count plans and their frozen lines. "Entered" is the count voucher that names the plan, so no status column.
# `head_seq` is the pair's `last_seq` when the plan froze it.
count_plan = Table(
    "stock_count_plan", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("plan_date", Date, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_count_plan_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_count_plan_company_id"),
    UniqueConstraint("company_id", "number", name="uq_stock_count_plan_number"),
)

count_line = Table(
    "stock_count_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("plan_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("lot_id", String(36), nullable=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("expected_qty", Qty, nullable=False),
    Column("expected_value", MoneyText, nullable=False),
    Column("head_seq", Integer, nullable=False),
    # the line's place: one bin; or, with no bin, the stock outside bins (`outside_bins`) or else the whole
    # warehouse, as every line stored before plans knew bins
    Column("bin_id", String(36), nullable=True),
    Column("outside_bins", Boolean, nullable=False, server_default="false"),
    ForeignKeyConstraint(["company_id", "plan_id"], ["stock_count_plan.company_id", "stock_count_plan.id"],
                         name="fk_stock_count_line_plan"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_count_line_item"),
    ForeignKeyConstraint(["company_id", "lot_id"], ["stock_lot.company_id", "stock_lot.id"],
                         name="fk_stock_count_line_lot"),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_count_line_bin"),
    UniqueConstraint("company_id", "id", name="uq_stock_count_line_company_id"),
    UniqueConstraint("plan_id", "line_no", name="uq_stock_count_line_number"),
    UniqueConstraint("plan_id", "item_id", "lot_id", "bin_id", name="uq_stock_count_line_item",
                     postgresql_nulls_not_distinct=True),
    CheckConstraint("line_no > 0", name="ck_stock_count_line_number"),
    CheckConstraint("head_seq > 0", name="ck_stock_count_line_head_seq"),
    CheckConstraint("bin_id is null or not outside_bins", name="ck_stock_count_line_place"),
    *_qty("stock_count_line", "expected_qty"),
    *_value("stock_count_line", "expected_value"),
)

# Barcodes: several rows per item, one row per unit; or one row per bin. Exactly one of the two targets
# is set. The column order appends the bin at the physical end, as the migration adds it.
barcode = Table(
    "stock_barcode", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("code", String(64), nullable=False),
    Column("kind", String(10), nullable=False),
    Column("item_id", String(36), nullable=True),
    Column("unit", String(20), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("bin_id", String(36), nullable=True),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"], name="fk_stock_barcode_item"),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_barcode_bin"),
    UniqueConstraint("company_id", "id", name="uq_stock_barcode_company_id"),
    UniqueConstraint("company_id", "code", name="uq_stock_barcode_code"),
    CheckConstraint("kind in ('EAN-13','EAN-8','UPC-A','CODE-39','plain')", name="ck_stock_barcode_kind"),
    CheckConstraint("(item_id is null) <> (bin_id is null)", name="ck_stock_barcode_target"),
)

# Item categories: a tree, and an item's places in it. One item may sit in several categories.
category = Table(
    "stock_category", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("name", String(140), nullable=False),
    Column("parent_id", String(36), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "parent_id"], ["stock_category.company_id", "stock_category.id"],
                         name="fk_stock_category_parent"),
    UniqueConstraint("company_id", "id", name="uq_stock_category_company_id"),
    UniqueConstraint("company_id", "parent_id", "name", name="uq_stock_category_name",
                     postgresql_nulls_not_distinct=True),
)

category_item = Table(
    "stock_category_item", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("category_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    ForeignKeyConstraint(["company_id", "category_id"], ["stock_category.company_id", "stock_category.id"],
                         name="fk_stock_category_item_category"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_category_item_item"),
    UniqueConstraint("company_id", "id", name="uq_stock_category_item_company_id"),
    UniqueConstraint("category_id", "item_id", name="uq_stock_category_item_pair"),
)

# Reservations: stock promised to an order, a job or a named need. Available is on hand less the open
# reservations; what is used or freed comes from the use and release rows, never from a status column. The
# order number is the sales order's number as text; stock keeps no reference to the sales order row.
reservation = Table(
    "stock_reservation", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("purpose", String(200), nullable=False),
    Column("order_number", String(40), nullable=True),
    Column("wanted_date", Date, nullable=True),
    Column("operation_key", String(36), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_reservation_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_reservation_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_reservation_company_id"),
    UniqueConstraint("company_id", "number", name="uq_stock_reservation_number"),
    UniqueConstraint("operation_key", name="uq_stock_reservation_operation_key"),
    CheckConstraint("purpose <> ''", name="ck_stock_reservation_purpose"),
    *_qty("stock_reservation", "qty"),
)

# What an issue took from a reservation: one row per issue entry, so an entry uses a reservation once.
reservation_use = Table(
    "stock_reservation_use", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("reservation_id", String(36), nullable=False),
    Column("entry_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "reservation_id"], ["stock_reservation.company_id", "stock_reservation.id"],
                         name="fk_stock_reservation_use_reservation"),
    ForeignKeyConstraint(["company_id", "entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_reservation_use_entry"),
    UniqueConstraint("company_id", "id", name="uq_stock_reservation_use_company_id"),
    UniqueConstraint("entry_id", name="uq_stock_reservation_use_entry"),
    *_qty("stock_reservation_use", "qty"),
)

# What the owner freed back from a reservation, by card.
reservation_release = Table(
    "stock_reservation_release", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("reservation_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("operation_key", String(36), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "reservation_id"], ["stock_reservation.company_id", "stock_reservation.id"],
                         name="fk_stock_reservation_release_reservation"),
    UniqueConstraint("company_id", "id", name="uq_stock_reservation_release_company_id"),
    UniqueConstraint("operation_key", name="uq_stock_reservation_release_operation_key"),
    *_qty("stock_reservation_release", "qty"),
)

# Landed cost: a freight charge spread over receipt lines. The on-hand share raises the stock value; the
# sold share stays in the freight expense account. The bill is the purchases bill's number as text; stock
# keeps no reference to a purchases row.
landed_cost = Table(
    "stock_landed_cost", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("number", String(40), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("charge", MoneyText, nullable=False),
    Column("bill_number", String(40), nullable=False),
    Column("expense_account_id", String(36), nullable=False),
    Column("split", String(8), nullable=False),
    Column("operation_key", String(36), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "expense_account_id"], ["account.company_id", "account.id"],
                         name="fk_stock_landed_cost_expense_account"),
    UniqueConstraint("company_id", "id", name="uq_stock_landed_cost_company_id"),
    UniqueConstraint("company_id", "number", name="uq_stock_landed_cost_number"),
    UniqueConstraint("operation_key", name="uq_stock_landed_cost_operation_key"),
    CheckConstraint("split in ('by_value','by_qty','equal')", name="ck_stock_landed_cost_split"),
    CheckConstraint(scale_check("charge", "currency"), name="ck_stock_landed_cost_charge_scale"),
    CheckConstraint(sign_check("charge", "positive"), name="ck_stock_landed_cost_charge_sign"),
)

landed_cost_line = Table(
    "stock_landed_cost_line", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), nullable=False),
    Column("landed_cost_id", String(36), nullable=False),
    Column("line_no", Integer, nullable=False),
    Column("receipt_entry_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("received_qty", Qty, nullable=False),
    Column("on_hand_qty", Qty, nullable=False),
    Column("share", MoneyText, nullable=False),
    Column("on_hand_share", MoneyText, nullable=False),
    Column("sold_share", MoneyText, nullable=False),
    # how many reversed landed costs already covered the receipt entry when this line was added: one live
    # landed cost a receipt line, and a corrected one after each reversal
    Column("round", Integer, nullable=False, server_default="0"),
    ForeignKeyConstraint(["company_id", "landed_cost_id"], ["stock_landed_cost.company_id", "stock_landed_cost.id"],
                         name="fk_stock_landed_cost_line_landed_cost"),
    ForeignKeyConstraint(["company_id", "receipt_entry_id"],
                         ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_landed_cost_line_receipt_entry"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_landed_cost_line_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_landed_cost_line_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_landed_cost_line_company_id"),
    UniqueConstraint("receipt_entry_id", "round", name="uq_stock_landed_cost_line_receipt_entry"),
    UniqueConstraint("landed_cost_id", "line_no", name="uq_stock_landed_cost_line_number"),
    CheckConstraint("line_no > 0", name="ck_stock_landed_cost_line_number"),
    CheckConstraint(qty_check("received_qty"), name="ck_stock_landed_cost_line_received_qty"),
    CheckConstraint(qty_check("on_hand_qty"), name="ck_stock_landed_cost_line_on_hand_qty"),
    *_value("stock_landed_cost_line", "share"),
    *_value("stock_landed_cost_line", "on_hand_share"),
    *_value("stock_landed_cost_line", "sold_share"),
)

# A landed cost's reversal: the mark that it was taken back, once. The landed cost and its lines stay as
# they were; the stock mirrors and the posting's reversal carry the figures.
landed_cost_reversal = Table(
    "stock_landed_cost_reversal", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("landed_cost_id", String(36), nullable=False),
    Column("posting_date", Date, nullable=False),
    Column("operation_key", String(36), nullable=False),
    Column("created_by", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "landed_cost_id"], ["stock_landed_cost.company_id", "stock_landed_cost.id"],
                         name="fk_stock_landed_cost_reversal_landed_cost"),
    UniqueConstraint("landed_cost_id", name="uq_stock_landed_cost_reversal_landed_cost"),
    UniqueConstraint("operation_key", name="uq_stock_landed_cost_reversal_operation_key"),
)

# What the undo of a freight took back from an issue that had taken goods with that freight: the issue, the
# quantity of it that had not come back yet, and the value taken back to the freight account. Goods of that issue
# that come back later come back without it, and the issue can no longer be cancelled.
landed_cost_undone = Table(
    "stock_landed_cost_undone", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("landed_cost_id", String(36), nullable=False),
    Column("issue_entry_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("qty", Qty, nullable=False),
    Column("value", MoneyText, nullable=False),
    ForeignKeyConstraint(["company_id", "landed_cost_id"], ["stock_landed_cost.company_id", "stock_landed_cost.id"],
                         name="fk_stock_landed_cost_undone_landed_cost"),
    ForeignKeyConstraint(["company_id", "issue_entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_landed_cost_undone_issue"),
    UniqueConstraint("company_id", "id", name="uq_stock_landed_cost_undone_company_id"),
    UniqueConstraint("landed_cost_id", "issue_entry_id", name="uq_stock_landed_cost_undone_issue"),
    *_qty("stock_landed_cost_undone", "qty"),
    *_value("stock_landed_cost_undone", "value"),
)

# Bins: named places inside a warehouse. The code is unique in its warehouse; the kind names what the
# place is for. A bin's quantities live in the table below; its value is computed on read, pro rata from
# the head, and is never stored. What has no bin is unassigned stock: the head less the bins, computed
# and never stored.
BIN_KINDS = ("bin", "shelf", "rack", "cold_room", "stage", "quarantine")

bin = Table(
    "stock_bin", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("code", String(40), nullable=False),
    Column("kind", String(10), nullable=False, server_default="bin"),
    Column("active", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_bin_warehouse"),
    UniqueConstraint("company_id", "id", name="uq_stock_bin_company_id"),
    UniqueConstraint("warehouse_id", "code", name="uq_stock_bin_code"),
    CheckConstraint("code <> ''", name="ck_stock_bin_code"),
    CheckConstraint(f"kind in {BIN_KINDS!r}", name="ck_stock_bin_kind"),
)

bin_stock = Table(
    "stock_bin_stock", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("bin_id", String(36), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_bin_stock_bin"),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_bin_stock_item"),
    UniqueConstraint("company_id", "id", name="uq_stock_bin_stock_company_id"),
    UniqueConstraint("bin_id", "item_id", name="uq_stock_bin_stock_pair"),
    CheckConstraint(qty_check("qty"), name="ck_stock_bin_stock_qty"),
)

# The default bin of an item in a warehouse: where a receipt line of the item into the warehouse that names no bin
# puts its goods away. One row for each item and warehouse; a second set changes its bin. The bin is a bin of that
# warehouse, which the card that sets it checks.
default_bin = Table(
    "stock_default_bin", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("item_id", String(36), nullable=False),
    Column("warehouse_id", String(36), nullable=False),
    Column("bin_id", String(36), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "item_id"], ["item.company_id", "item.id"],
                         name="fk_stock_default_bin_item"),
    ForeignKeyConstraint(["company_id", "warehouse_id"], ["stock_warehouse.company_id", "stock_warehouse.id"],
                         name="fk_stock_default_bin_warehouse"),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_default_bin_bin"),
    UniqueConstraint("company_id", "id", name="uq_stock_default_bin_company_id"),
    UniqueConstraint("company_id", "item_id", "warehouse_id", name="uq_stock_default_bin_pair"),
)


# Where an entry's goods went: one row for each stock ledger entry and bin, with the quantity of the entry that
# entered the bin (an `in` entry) or left it (an `out` entry). Only the bin move writes a row, in the entry's own
# commit, so a row and a bin figure never disagree. The part of an entry with no row moved the stock outside bins;
# an entry written before this table has no row. Append only, like the ledger it describes.
entry_bin = Table(
    "stock_entry_bin", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("entry_id", String(36), nullable=False),
    Column("bin_id", String(36), nullable=False),
    Column("qty", Qty, nullable=False),
    ForeignKeyConstraint(["company_id", "entry_id"], ["stock_ledger_entry.company_id", "stock_ledger_entry.id"],
                         name="fk_stock_entry_bin_entry"),
    ForeignKeyConstraint(["company_id", "bin_id"], ["stock_bin.company_id", "stock_bin.id"],
                         name="fk_stock_entry_bin_bin"),
    UniqueConstraint("company_id", "id", name="uq_stock_entry_bin_company_id"),
    UniqueConstraint("entry_id", "bin_id", name="uq_stock_entry_bin_pair"),
    *_qty("stock_entry_bin", "qty"),
)

TABLES = (warehouse, stock_item, head, entry, layer, take, voucher, voucher_line, goods_received, lot, serial,
          request, request_line, move, count_plan, count_line, barcode, category, category_item,
          reservation, reservation_use, reservation_release, landed_cost, landed_cost_line,
          bin, bin_stock, landed_cost_reversal, default_bin, entry_bin, landed_cost_undone)
for _table in TABLES:
    _table.info["owner"] = "stock"
    _table.info["runtime"] = APPEND  # the PostgreSQL runtime role's privileges
# the one row that changes; listed in a card's read set, so approval locks it (the runtime UPDATE mark)
head.info["runtime"] = Runtime(insert=True, update=("last_seq", "qty", "value", "last_date"))
# a warehouse keeps its name and its default flag changeable, nothing else
warehouse.info["runtime"] = Runtime(insert=True, update=("name", "is_default"))
# a barcode is added and removed, never changed
barcode.info["runtime"] = Runtime(insert=True, delete=True)
# a bin keeps its code and its active mark changeable, and bin stock its quantity; nothing is removed.
# Listed in a card's read set, so approval locks the bin rows (the runtime UPDATE mark)
bin.info["runtime"] = Runtime(insert=True, update=("code", "active"))
bin_stock.info["runtime"] = Runtime(insert=True, update=("qty",))
# a default bin keeps its bin changeable, nothing else; listed in a receipt card's read set, so approval locks it
default_bin.info["runtime"] = Runtime(insert=True, update=("bin_id",))
