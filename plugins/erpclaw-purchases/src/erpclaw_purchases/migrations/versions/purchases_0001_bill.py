"""the purchases bill tables, to the core books rules, and the triggers that keep a submitted document fixed

Revision ID: purchases_0001
Revises: (base of the purchases branch)
Create Date: 2026-11-17
Data class: schema

The base of the purchases plugin's branch:
its own base, no depends_on; the engine checks that the books' core revision
is at or after the manifest's (0026, which gives the expense accounts).
Composite company keys on every reference, amounts at the currency's scale,
numbers unique per company. Triggers, the second layer behind the runtime
role's privileges (the books run on PostgreSQL only):
- a bill is inserted only as a draft, and a line only into a draft
  (on PostgreSQL the line reads its bill FOR SHARE, so it waits for a
  submission holding the row and then sees it submitted);
- a bill's status only moves forward, and once it is not a draft only
  its status and submit key change; a line is never updated or deleted,
  a bill is deleted only as a draft; ON CONFLICT DO UPDATE fires the update
  rule;
- TRUNCATE is refused, and the trigger functions resolve tables
  in the books' schema only, never a session's temporary tables.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import scale_check, sign_check

revision = 'purchases_0001'
down_revision = None
branch_labels = ('purchases',)
depends_on = None
creates = ('purchase_bill', 'purchase_bill_line')

TABLES = creates
BILL_FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'draft' AND NEW.status = 'submitted')")
# once a bill is not a draft, only status and the submit key change
BILL_FIXED = ("number", "supplier_id", "bill_date", "due_date", "reference", "currency", "total", "operation_key",
              "submit_operation_key", "created_at")


def _sign(column, sign):
    return sign_check(column, sign)


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


def _tables() -> None:
    op.create_table('purchase_bill',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('supplier_id', sa.String(length=36), nullable=False),
        sa.Column('bill_date', sa.Date(), nullable=False),
        sa.Column('due_date', sa.Date(), nullable=False),
        sa.Column('reference', sa.Text(), nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=14), nullable=False),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('submit_operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'supplier_id'], ['party.company_id', 'party.id'],
                                name='fk_purchase_bill_supplier'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_bill_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_purchase_bill_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_purchase_bill_number'),
        sa.UniqueConstraint('operation_key', name='uq_purchase_bill_operation_key'),
        sa.UniqueConstraint('submit_operation_key', name='uq_purchase_bill_submit_key'),
        sa.CheckConstraint("status in ('draft','submitted')", name='ck_purchase_bill_status'),
        *_amount('purchase_bill', 'total', 'positive'),
    )
    op.create_table('purchase_bill_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('bill_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('account_id', sa.String(length=36), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('line_no', sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'bill_id', 'currency'],
                                ['purchase_bill.company_id', 'purchase_bill.id', 'purchase_bill.currency'],
                                name='fk_purchase_bill_line_bill'),
        sa.ForeignKeyConstraint(['company_id', 'account_id'], ['account.company_id', 'account.id'],
                                name='fk_purchase_bill_line_account'),
        sa.UniqueConstraint('company_id', 'id', name='uq_purchase_bill_line_company_id'),
        *_amount('purchase_bill_line', 'amount', 'positive'),
    )


def _changed(columns, op_new="NEW", op_old="OLD", distinct="IS NOT") -> str:
    return " OR ".join(f"{op_new}.{c} {distinct} {op_old}.{c}" for c in columns)


def _postgres_triggers(schema: str) -> None:
    # Pinned search_path: the books' schema, then pg_temp last, so a session's temporary table can never
    # stand in for purchase_bill (PostgreSQL searches pg_temp first unless it is named).
    path = f"SET search_path = {schema}, pg_temp"

    def function(name, body):
        op.execute(f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql {path} AS $$ BEGIN {body} END $$")

    def trigger(name, timing, table, fn, level="ROW"):
        op.execute(f"CREATE TRIGGER {name} {timing} ON {table} FOR EACH {level} EXECUTE FUNCTION {fn}()")

    function("erpclaw_purchases_refuse", "RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP;")
    function("erpclaw_purchase_bill_insert",
             "IF NEW.status <> 'draft' THEN RAISE EXCEPTION 'purchase_bill: a bill is created as a draft'; "
             "END IF; RETURN NEW;")
    function("erpclaw_purchase_bill_update",
             f"IF NOT ({BILL_FORWARD}) OR {_changed(('id', 'company_id'), distinct='IS DISTINCT FROM')} "
             f"OR (OLD.status <> 'draft' AND ({_changed(BILL_FIXED, distinct='IS DISTINCT FROM')})) "
             "THEN "
             "RAISE EXCEPTION 'purchase_bill: that change is refused once it is submitted, and status only moves "
             "forward'; END IF; RETURN NEW;")
    function("erpclaw_purchase_bill_delete",
             "IF OLD.status <> 'draft' THEN RAISE EXCEPTION 'purchase_bill: only a draft can be deleted'; END IF; "
             "RETURN OLD;")
    function("erpclaw_purchase_bill_line_into_draft",
             "IF (SELECT status FROM purchase_bill WHERE company_id = NEW.company_id AND id = NEW.bill_id "
             "FOR SHARE) IS DISTINCT FROM 'draft' THEN "
             "RAISE EXCEPTION 'purchase_bill_line: a line goes only into a draft bill'; END IF; RETURN NEW;")
    trigger("purchase_bill_insert_draft", "BEFORE INSERT", "purchase_bill", "erpclaw_purchase_bill_insert")
    trigger("purchase_bill_update", "BEFORE UPDATE", "purchase_bill", "erpclaw_purchase_bill_update")
    trigger("purchase_bill_delete", "BEFORE DELETE", "purchase_bill", "erpclaw_purchase_bill_delete")
    trigger("purchase_bill_line_into_draft", "BEFORE INSERT", "purchase_bill_line",
            "erpclaw_purchase_bill_line_into_draft")
    trigger("purchase_bill_line_no_change", "BEFORE UPDATE OR DELETE", "purchase_bill_line",
            "erpclaw_purchases_refuse")
    for table in TABLES:  # TRUNCATE fires no row triggers
        trigger(f"{table}_no_truncate", "BEFORE TRUNCATE", table, "erpclaw_purchases_refuse", level="STATEMENT")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _tables()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    _postgres_triggers(schema)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
