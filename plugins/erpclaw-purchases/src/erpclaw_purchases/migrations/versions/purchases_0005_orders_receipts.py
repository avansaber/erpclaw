"""Purchase orders, receipts, returns, supplier credits and match settings.

Revision ID: purchases_0005
Revises: purchases_0004
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- Eleven new tables: the order with its lines and revisions, the receipt
  with its lines, the return with its lines, the supplier credit with its
  lines and allocations, and the match settings. Numbers are unique per
  company; lines carry their document's currency; amounts are at the
  currency's scale.
- `purchase_bill` gains `hold_reason` (nullable, the words only; the hold
  itself is the payable item's mark, set through the core payables
  functions). `purchase_bill_line` gains the goods columns (all nullable):
  the item with its quantity and rate, the order and receipt links, and
  the cleared share.
- The order trigger: number, supplier, currency, order date and the audit
  columns never change; the follow dates are set once; revision only
  grows; a cancelled order and an order with a close date never change
  again; cancelled comes only from submitted, sent or confirmed. Every
  other status move is allowed, including moves back to earlier statuses
  when a return or later billing changes the progress: code recomputes
  the status from the rows, as sales_0011 admitted the sales back case.
- A credit allocation names its payable item as a value with no key, as
  the bank's posting link: a key on the payables would answer a TRUNCATE
  of them before their own refusal does. An insert trigger checks that
  the item is the company's in the allocation's currency (payable rows
  are never deleted, and the allocation is never changed).
- The insert-only tables refuse update and delete; the receipt allows
  only its open to cancelled move with its cancel key; the order line
  allows its named update and the delete of a clean line (a receipt or a
  bill link refuses the delete through its key); no truncate.
- The bill update guard admits a change of `hold_reason` alone on a
  submitted bill. The bill line admits two updates and no other: a
  submitted service line takes its order link with item, quantity and
  rate once from null, and a goods line takes its clearing once from
  null.
- The payable-source backstop admits the supplier credit posting, so a
  credit's payable line posts; every other source rule stays as it was.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'purchases_0005'
down_revision = 'purchases_0004'
branch_labels = None
depends_on = None
creates = ('purchase_order', 'purchase_order_line', 'purchase_order_revision', 'purchase_receipt',
           'purchase_receipt_line', 'purchase_return', 'purchase_return_line', 'supplier_credit',
           'supplier_credit_line', 'supplier_credit_allocation', 'purchase_match_settings')

ORDER_STATUS = ("status in ('submitted','sent','confirmed','partly_received','received','partly_billed','billed',"
                "'closed','cancelled')")
RECEIPT_STATUS = "status in ('open','cancelled')"
# As purchases_0003 made them, written out so a later change never changes this revision.
BILL_FORWARD = ("NEW.status = OLD.status "
                "OR (OLD.status = 'draft' AND NEW.status = 'submitted') "
                "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled')")
BILL_FIXED = ("number", "supplier_id", "bill_date", "due_date", "reference", "currency", "total",
              "rate", "functional_currency", "functional_total",
              "operation_key", "submit_operation_key", "created_at")
LIVE = ("COALESCE((SELECT sum(a.amount::numeric) FROM supplier_payment_allocation a "
        "JOIN supplier_payment p ON p.company_id = a.company_id AND p.id = a.payment_id "
        "WHERE a.company_id = NEW.company_id AND a.payable_id = "
        "(SELECT id FROM supplier_payable WHERE company_id = NEW.company_id "
        "AND source_type = 'supplier_bill' AND source_id = NEW.id) "
        "AND p.status = 'posted'), 0)")
REVERSED = ("EXISTS (SELECT 1 FROM posting o JOIN posting r ON r.company_id = o.company_id "
            "AND r.reverses_posting_id = o.id WHERE o.company_id = NEW.company_id "
            "AND o.voucher_type = 'supplier_bill' AND o.voucher_id = NEW.id)")
PAYABLE_REVERSED = ("EXISTS (SELECT 1 FROM supplier_payable WHERE company_id = NEW.company_id "
                    "AND source_type = 'supplier_bill' AND source_id = NEW.id AND status = 'reversed')")

ORDER_ALL = ("id", "company_id", "number", "supplier_id", "order_date", "delivery_date", "currency", "untaxed",
             "tax", "total", "payment_days", "terms_note", "delivery_note", "requester", "supplier_ref",
             "status", "revision", "sent_at", "confirmed_at", "confirmation_no", "closed_at",
             "cancelled_at", "operation_key", "created_at")
ORDER_FIXED = ("id", "company_id", "number", "supplier_id", "currency", "order_date", "created_at",
               "operation_key")
ORDER_ONCE = ("sent_at", "confirmed_at", "closed_at", "cancelled_at")
ORDER_LINE_FIXED = ("id", "company_id", "order_id", "currency", "line_no", "item_id", "warehouse_id")
RECEIPT_ALL = ("id", "company_id", "number", "order_id", "supplier_id", "receipt_date", "warehouse_id",
               "currency", "total", "status", "operation_key", "cancel_operation_key", "created_at")
RECEIPT_FIXED = ("id", "company_id", "number", "order_id", "supplier_id", "receipt_date", "warehouse_id",
                 "currency", "total", "operation_key", "created_at")
BILL_LINE_ALL = ("id", "company_id", "bill_id", "currency", "account_id", "amount", "note", "line_no",
                 "item_id", "order_line_id", "receipt_line_id", "quantity", "rate", "cleared")
COVER_SAME = ("id", "company_id", "bill_id", "currency", "account_id", "amount", "note", "line_no",
              "receipt_line_id", "cleared")
CLEARED_SAME = ("id", "company_id", "bill_id", "currency", "account_id", "amount", "note", "line_no",
                "item_id", "order_line_id", "receipt_line_id", "quantity", "rate")
INSERT_ONLY = ('purchase_order_revision', 'purchase_receipt_line', 'purchase_return', 'purchase_return_line',
               'supplier_credit', 'supplier_credit_line', 'supplier_credit_allocation')


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(sign_check(column, sign), name=f"ck_{table}_{column}_sign")]


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def _same(columns) -> str:
    return " AND ".join(f"NEW.{c} IS NOT DISTINCT FROM OLD.{c}" for c in columns)


def _percent_shape(column: str) -> str:
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,2}})?$'"


def _qty_shape(column: str) -> str:
    return f"{column} ~ '^(0|[1-9][0-9]*)(\\.[0-9]{{1,4}})?$'"


def _tables() -> None:
    op.create_table(
        'purchase_order',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('order_date', sa.Date(), nullable=False),
        sa.Column('delivery_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('untaxed', sa.String(length=40), nullable=False),
        sa.Column('tax', sa.String(length=40), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('payment_days', sa.Integer(), nullable=True),
        sa.Column('terms_note', sa.Text(), nullable=True),
        sa.Column('delivery_note', sa.Text(), nullable=True),
        sa.Column('requester', sa.String(length=120), nullable=True),
        sa.Column('supplier_ref', sa.String(length=60), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('sent_at', sa.Date(), nullable=True),
        sa.Column('confirmed_at', sa.Date(), nullable=True),
        sa.Column('confirmation_no', sa.String(length=60), nullable=True),
        sa.Column('closed_at', sa.Date(), nullable=True),
        sa.Column('cancelled_at', sa.Date(), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_purchase_order_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_order_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_purchase_order_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_purchase_order_number'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_order_operation_key'),
        sa.CheckConstraint(ORDER_STATUS, name='ck_purchase_order_status'),
        *_amount('purchase_order', 'untaxed', 'positive'),
        *_amount('purchase_order', 'tax', 'not_negative'),
        *_amount('purchase_order', 'total', 'positive'),
        sa.CheckConstraint('revision >= 1', name='ck_purchase_order_revision'),
    )
    op.create_table(
        'purchase_order_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('order_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('quantity', sa.String(length=40), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.Column('discount_percent', sa.String(length=12), nullable=True),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=True),
        sa.Column('warehouse_id', sa.String(length=36), nullable=True),
        sa.Column('expected_date', sa.Date(), nullable=False),
        sa.Column('dimension_set_id', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'order_id', 'currency'],
                                ['purchase_order.company_id', 'purchase_order.id', 'purchase_order.currency'],
                                name='fk_purchase_order_line_order'),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'],
                                name='fk_purchase_order_line_item'),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_purchase_order_line_account'),
        sa.ForeignKeyConstraint(['company_id', 'dimension_set_id'],
                                ['dimension_set.company_id', 'dimension_set.id'],
                                name='fk_purchase_order_line_dimension_set'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_order_line_company_id'),
        sa.UniqueConstraint('order_id', 'line_no', name='uq_purchase_order_line_no'),
        sa.CheckConstraint(rate_check('quantity'), name='ck_purchase_order_line_quantity'),
        sa.CheckConstraint(rate_check('rate'), name='ck_purchase_order_line_rate'),
        sa.CheckConstraint(_percent_shape('discount_percent'),
                           name='ck_purchase_order_line_discount_percent_shape'),
        sa.CheckConstraint('discount_percent::numeric >= 0 AND discount_percent::numeric < 100',
                           name='ck_purchase_order_line_discount_percent_range'),
        *_amount('purchase_order_line', 'amount', 'positive'),
    )
    op.create_table(
        'purchase_order_revision',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('order_id', sa.String(length=36), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(length=40), nullable=False),
        sa.Column('snapshot', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'order_id'], ['purchase_order.company_id', 'purchase_order.id'],
                                name='fk_purchase_order_revision_order'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_order_revision_company_id'),
        sa.UniqueConstraint('order_id', 'revision', name='uq_purchase_order_revision_revision'),
    )
    op.create_table(
        'purchase_receipt',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('order_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('receipt_date', sa.Date(), nullable=False),
        sa.Column('warehouse_id', sa.String(length=36), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('cancel_operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'order_id'], ['purchase_order.company_id', 'purchase_order.id'],
                                name='fk_purchase_receipt_order'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_purchase_receipt_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_receipt_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_purchase_receipt_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_purchase_receipt_number'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_receipt_operation_key'),
        sa.UniqueConstraint('cancel_operation_key', name='uq_purchase_receipt_cancel_key'),
        sa.CheckConstraint(RECEIPT_STATUS, name='ck_purchase_receipt_status'),
        *_amount('purchase_receipt', 'total', 'not_negative'),
    )
    op.create_table(
        'purchase_receipt_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('receipt_id', sa.String(length=36), nullable=False),
        sa.Column('order_line_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('received', sa.String(length=40), nullable=False),
        sa.Column('rejected', sa.String(length=40), nullable=False, server_default='0'),
        sa.Column('accepted', sa.String(length=40), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('stock_entry_id', sa.String(length=36), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'receipt_id', 'currency'],
                                ['purchase_receipt.company_id', 'purchase_receipt.id',
                                 'purchase_receipt.currency'],
                                name='fk_purchase_receipt_line_receipt'),
        sa.ForeignKeyConstraint(['company_id', 'order_line_id'],
                                ['purchase_order_line.company_id', 'purchase_order_line.id'],
                                name='fk_purchase_receipt_line_order_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_receipt_line_company_id'),
        sa.CheckConstraint(rate_check('received'), name='ck_purchase_receipt_line_received'),
        sa.CheckConstraint(_qty_shape('rejected'), name='ck_purchase_receipt_line_rejected'),
        sa.CheckConstraint(_qty_shape('accepted'), name='ck_purchase_receipt_line_accepted'),
        sa.CheckConstraint('accepted::numeric = received::numeric - rejected::numeric',
                           name='ck_purchase_receipt_line_accepted_math'),
        sa.CheckConstraint(rate_check('rate'), name='ck_purchase_receipt_line_rate'),
        *_amount('purchase_receipt_line', 'amount', 'not_negative'),
    )
    op.create_table(
        'purchase_return',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('receipt_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('return_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'receipt_id'],
                                ['purchase_receipt.company_id', 'purchase_receipt.id'],
                                name='fk_purchase_return_receipt'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_purchase_return_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_return_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_purchase_return_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_purchase_return_number'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_return_operation_key'),
        *_amount('purchase_return', 'total', 'positive'),
    )
    op.create_table(
        'purchase_return_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('return_id', sa.String(length=36), nullable=False),
        sa.Column('receipt_line_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.String(length=40), nullable=False),
        sa.Column('value', sa.String(length=40), nullable=False),
        sa.Column('cost', sa.String(length=40), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('stock_entry_id', sa.String(length=36), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'return_id', 'currency'],
                                ['purchase_return.company_id', 'purchase_return.id', 'purchase_return.currency'],
                                name='fk_purchase_return_line_return'),
        sa.ForeignKeyConstraint(['company_id', 'receipt_line_id'],
                                ['purchase_receipt_line.company_id', 'purchase_receipt_line.id'],
                                name='fk_purchase_return_line_receipt_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_return_line_company_id'),
        sa.CheckConstraint(rate_check('quantity'), name='ck_purchase_return_line_quantity'),
        *_amount('purchase_return_line', 'value', 'positive'),
        *_amount('purchase_return_line', 'cost', 'positive'),
    )
    op.create_table(
        'supplier_credit',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('bill_id', sa.String(length=36), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('credit_date', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'bill_id'], ['purchase_bill.company_id', 'purchase_bill.id'],
                                name='fk_supplier_credit_bill'),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_supplier_credit_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_supplier_credit_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_supplier_credit_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_supplier_credit_number'),
        sa.UniqueConstraint('operation_key', name='uq_supplier_credit_operation_key'),
        *_amount('supplier_credit', 'total', 'positive'),
    )
    op.create_table(
        'supplier_credit_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('credit_id', sa.String(length=36), nullable=False),
        sa.Column('bill_line_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('clearing', sa.String(length=40), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'credit_id', 'currency'],
                                ['supplier_credit.company_id', 'supplier_credit.id', 'supplier_credit.currency'],
                                name='fk_supplier_credit_line_credit'),
        sa.ForeignKeyConstraint(['company_id', 'bill_line_id'],
                                ['purchase_bill_line.company_id', 'purchase_bill_line.id'],
                                name='fk_supplier_credit_line_bill_line'),
        sa.UniqueConstraint('company_id', 'id', name='uq_supplier_credit_line_company_id'),
        sa.CheckConstraint(rate_check('quantity'), name='ck_supplier_credit_line_quantity'),
        *_amount('supplier_credit_line', 'amount', 'positive'),
        *_amount('supplier_credit_line', 'clearing', 'positive'),
    )
    op.create_table(
        'supplier_credit_allocation',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('credit_id', sa.String(length=36), nullable=False),
        sa.Column('payable_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'credit_id', 'currency'],
                                ['supplier_credit.company_id', 'supplier_credit.id', 'supplier_credit.currency'],
                                name='fk_supplier_credit_allocation_credit'),
        sa.UniqueConstraint('company_id', 'id', name='uq_supplier_credit_allocation_company_id'),
        *_amount('supplier_credit_allocation', 'amount', 'positive'),
    )
    op.create_table(
        'purchase_match_settings',
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('quantity_percent', sa.String(length=12), nullable=False, server_default='0'),
        sa.Column('price_percent', sa.String(length=12), nullable=False, server_default='0'),
        sa.Column('bill_needs_order', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('bill_needs_receipt', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('company_id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.CheckConstraint(_percent_shape('quantity_percent'),
                           name='ck_purchase_match_settings_quantity_percent_shape'),
        sa.CheckConstraint('quantity_percent::numeric >= 0 AND quantity_percent::numeric <= 1000',
                           name='ck_purchase_match_settings_quantity_percent_range'),
        sa.CheckConstraint(_percent_shape('price_percent'),
                           name='ck_purchase_match_settings_price_percent_shape'),
        sa.CheckConstraint('price_percent::numeric >= 0 AND price_percent::numeric <= 1000',
                           name='ck_purchase_match_settings_price_percent_range'),
    )


def _bill_changes() -> None:
    op.add_column("purchase_bill", sa.Column("hold_reason", sa.Text(), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("item_id", sa.String(length=36), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("order_line_id", sa.String(length=36), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("receipt_line_id", sa.String(length=36), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("quantity", sa.String(length=40), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("rate", sa.String(length=40), nullable=True))
    op.add_column("purchase_bill_line", sa.Column("cleared", sa.String(length=40), nullable=True))
    op.create_foreign_key("fk_purchase_bill_line_item", "purchase_bill_line", "item",
                          ["company_id", "item_id"], ["company_id", "id"])
    op.create_foreign_key("fk_purchase_bill_line_order_line", "purchase_bill_line", "purchase_order_line",
                          ["company_id", "order_line_id"], ["company_id", "id"])
    op.create_foreign_key("fk_purchase_bill_line_receipt_line", "purchase_bill_line", "purchase_receipt_line",
                          ["company_id", "receipt_line_id"], ["company_id", "id"])
    op.create_check_constraint("ck_purchase_bill_line_quantity", "purchase_bill_line", rate_check("quantity"))
    op.create_check_constraint("ck_purchase_bill_line_rate", "purchase_bill_line", rate_check("rate"))
    op.create_check_constraint("ck_purchase_bill_line_cleared_scale", "purchase_bill_line",
                               scale_check("cleared", "currency"))
    op.create_check_constraint("ck_purchase_bill_line_cleared_sign", "purchase_bill_line",
                               sign_check("cleared", "positive"))
    op.create_check_constraint("ck_purchase_bill_line_item_group", "purchase_bill_line",
                               "((item_id IS NOT NULL AND quantity IS NOT NULL AND rate IS NOT NULL) OR "
                               "(item_id IS NULL AND quantity IS NULL AND rate IS NULL))")
    op.create_check_constraint("ck_purchase_bill_line_order_needs_item", "purchase_bill_line",
                               "order_line_id IS NULL OR item_id IS NOT NULL")
    op.create_check_constraint("ck_purchase_bill_line_receipt_needs_order", "purchase_bill_line",
                               "receipt_line_id IS NULL OR order_line_id IS NOT NULL")
    op.create_check_constraint("ck_purchase_bill_line_cleared_needs_order", "purchase_bill_line",
                               "cleared IS NULL OR order_line_id IS NOT NULL")


def _triggers(schema: str) -> None:
    path = f"SET search_path = {schema}, pg_temp"
    once = " ".join(
        f"IF OLD.{c} IS NOT NULL AND NEW.{c} IS DISTINCT FROM OLD.{c} THEN "
        f"RAISE EXCEPTION 'purchase_order: {c} is set once'; END IF;"
        for c in ORDER_ONCE)
    op.execute(
        f"CREATE FUNCTION erpclaw_purchase_order_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NOT ({_changed(ORDER_ALL)}) THEN RETURN NEW; END IF; "
        f"IF OLD.status = 'cancelled' THEN "
        f"RAISE EXCEPTION 'purchase_order: a cancelled order never changes again'; END IF; "
        f"IF OLD.closed_at IS NOT NULL THEN "
        f"RAISE EXCEPTION 'purchase_order: an order with a close date never changes again'; END IF; "
        f"IF {_changed(ORDER_FIXED)} THEN "
        f"RAISE EXCEPTION 'purchase_order: number, supplier, currency, order date and the audit columns "
        f"never change'; END IF; "
        f"{once} "
        f"IF NEW.revision < OLD.revision THEN "
        f"RAISE EXCEPTION 'purchase_order: revision only grows'; END IF; "
        f"IF NEW.status = 'cancelled' AND OLD.status NOT IN ('submitted','sent','confirmed') THEN "
        f"RAISE EXCEPTION 'purchase_order: cancelled only from submitted, sent or confirmed'; END IF; "
        f"RETURN NEW; END $$")
    op.execute(
        f"CREATE FUNCTION erpclaw_purchase_order_line_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF {_changed(ORDER_LINE_FIXED)} THEN "
        f"RAISE EXCEPTION 'purchase_order_line: only quantity, rate, discount, amount, dates, description, "
        f"account and tags change'; END IF; "
        f"RETURN NEW; END $$")
    op.execute(
        f"CREATE FUNCTION erpclaw_purchase_receipt_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NOT ({_changed(RECEIPT_ALL)}) THEN RETURN NEW; END IF; "
        f"IF {_changed(RECEIPT_FIXED)} THEN "
        f"RAISE EXCEPTION 'purchase_receipt: only its status and cancel key change'; END IF; "
        f"IF OLD.status = 'cancelled' THEN "
        f"RAISE EXCEPTION 'purchase_receipt: a cancelled receipt never changes again'; END IF; "
        f"IF NOT (OLD.status = 'open' AND NEW.status = 'cancelled' "
        f"AND OLD.cancel_operation_key IS NULL AND NEW.cancel_operation_key IS NOT NULL) THEN "
        f"RAISE EXCEPTION 'purchase_receipt: open to cancelled once, with its cancel key'; END IF; "
        f"RETURN NEW; END $$")
    op.execute(
        f"CREATE FUNCTION erpclaw_supplier_credit_allocation_payable() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NOT EXISTS (SELECT 1 FROM supplier_payable WHERE company_id = NEW.company_id "
        f"AND id = NEW.payable_id AND currency = NEW.currency) THEN "
        f"RAISE EXCEPTION 'supplier_credit_allocation: the payable item is not the company''s in this currency'; "
        f"END IF; "
        f"RETURN NEW; END $$")
    op.execute(
        f"CREATE FUNCTION erpclaw_purchase_match_settings_update() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF NEW.company_id IS DISTINCT FROM OLD.company_id THEN "
        f"RAISE EXCEPTION 'purchase_match_settings: the company never changes'; END IF; "
        f"RETURN NEW; END $$")
    op.execute("CREATE TRIGGER purchase_order_update BEFORE UPDATE ON purchase_order "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchase_order_update()")
    op.execute("CREATE TRIGGER purchase_order_no_delete BEFORE DELETE ON purchase_order "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    op.execute("CREATE TRIGGER purchase_order_line_update BEFORE UPDATE ON purchase_order_line "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchase_order_line_update()")
    op.execute("CREATE TRIGGER purchase_receipt_update BEFORE UPDATE ON purchase_receipt "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchase_receipt_update()")
    op.execute("CREATE TRIGGER purchase_receipt_no_delete BEFORE DELETE ON purchase_receipt "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    op.execute("CREATE TRIGGER supplier_credit_allocation_payable BEFORE INSERT ON supplier_credit_allocation "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_supplier_credit_allocation_payable()")
    op.execute("CREATE TRIGGER purchase_match_settings_update BEFORE UPDATE ON purchase_match_settings "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchase_match_settings_update()")
    op.execute("CREATE TRIGGER purchase_match_settings_no_delete BEFORE DELETE ON purchase_match_settings "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    for table in INSERT_ONLY:
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchases_refuse()")
    for table in creates:
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_purchases_refuse()")


def _bill_triggers(schema: str) -> None:
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_purchase_bill_update() RETURNS trigger "
        f"LANGUAGE plpgsql SECURITY DEFINER {path} AS $$ BEGIN "
        f"IF NOT ({BILL_FORWARD}) OR {_changed(('id', 'company_id'))} "
        f"OR (OLD.status <> 'draft' AND ({_changed(BILL_FIXED)})) "
        f"OR (NEW.hold_reason IS DISTINCT FROM OLD.hold_reason "
        f"AND NOT (OLD.status = 'draft' OR (OLD.status = 'submitted' AND NEW.status = 'submitted'))) "
        f"OR (OLD.cancel_operation_key IS NOT NULL "
        f"AND NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key) "
        f"OR (NEW.cancel_operation_key IS DISTINCT FROM OLD.cancel_operation_key "
        f"AND NOT (OLD.status = 'submitted' AND NEW.status = 'cancelled')) "
        f"THEN "
        f"RAISE EXCEPTION 'purchase_bill: that change is refused once it is submitted, and status only moves "
        f"forward'; END IF; "
        f"IF NEW.status = 'cancelled' AND OLD.status = 'submitted' "
        f"AND ({LIVE} <> 0 OR NOT {REVERSED} OR NOT {PAYABLE_REVERSED}) THEN "
        f"RAISE EXCEPTION 'purchase_bill: a submitted bill is cancelled only with no payment standing, "
        f"its payable reversed and its posting reversed'; END IF; "
        f"RETURN NEW; END $$")
    cover = (
        "(SELECT status FROM purchase_bill WHERE company_id = OLD.company_id AND id = OLD.bill_id FOR SHARE) "
        "= 'submitted' "
        "AND OLD.order_line_id IS NULL AND NEW.order_line_id IS NOT NULL "
        "AND OLD.item_id IS NULL AND NEW.item_id IS NOT NULL "
        "AND OLD.quantity IS NULL AND NEW.quantity IS NOT NULL "
        "AND OLD.rate IS NULL AND NEW.rate IS NOT NULL "
        "AND OLD.receipt_line_id IS NULL AND OLD.cleared IS NULL "
        f"AND {_same(COVER_SAME)}")
    cleared = (
        "OLD.order_line_id IS NOT NULL AND OLD.cleared IS NULL AND NEW.cleared IS NOT NULL "
        f"AND {_same(CLEARED_SAME)} "
        "AND (SELECT status FROM purchase_bill WHERE company_id = OLD.company_id AND id = OLD.bill_id "
        "FOR SHARE) IN ('draft','submitted')")
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_purchase_bill_line_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"IF {cover} THEN RETURN NEW; END IF; "
        f"IF {cleared} THEN RETURN NEW; END IF; "
        f"RAISE EXCEPTION 'purchase_bill_line: UPDATE refused'; END IF; "
        f"IF (SELECT status FROM purchase_bill WHERE company_id = OLD.company_id AND id = OLD.bill_id "
        f"FOR SHARE) IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'purchase_bill_line: DELETE refused'; END IF; "
        f"RETURN OLD; END $$")


def _backstop() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_payable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
        "AND a.account_type = 'payable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
        "AND (p.voucher_type IN ('stock_goods_received', 'stock_goods_received:reversal', "
        "'supplier_payment', 'supplier_payment:reversal', 'supplier_bill', 'supplier_bill:reversal', "
        "'supplier_credit') "
        "OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'payable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _tables()
    _bill_changes()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    _triggers(schema)
    _bill_triggers(schema)
    _backstop()


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
