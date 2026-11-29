"""The sales quotes tables, to the core books rules, and the triggers that keep a quoted document fixed.

Revision ID: sq_0001
Revises: (base of the sales_quotes branch)
Data class: schema

The base of the sales quotes plugin's branch: its own base, no
depends_on. A quote (`sales_estimate`) with its lines (`sales_estimate_line`):
composite company keys on every reference, amounts at the currency's scale,
numbers unique per company. Triggers, the second layer behind the runtime
role's privileges (the books run on PostgreSQL only):
- a quote is inserted only as open and unlinked, and a line only into an open
  quote (on PostgreSQL the line reads its quote FOR SHARE, so it waits for a
  change holding the row and then sees it as changed);
- while a quote is open only its total, validity, status, invoice link and
  operation key change, and its status only moves forward to ordered or lost;
  the link is set once, onto ordered; once ordered or lost nothing changes;
- lines are never updated, and leave only an open quote;
- a quote is never deleted; TRUNCATE is refused, and the trigger functions
  resolve tables in the books' schema only, never a session's temporary
  tables.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

from erpclaw_core.db import rate_check, scale_check, sign_check

revision = 'sq_0001'
down_revision = None
branch_labels = ('sales_quotes',)
depends_on = None
creates = ('sales_estimate', 'sales_estimate_line')

TABLES = creates
ESTIMATE_FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'open' "
                    "AND NEW.status IN ('open','ordered','lost'))")
# while a quote is open, everything but these columns is fixed (id and company_id always are)
ESTIMATE_FIXED = ("number", "customer_id", "posting_date", "currency", "created_at")
ESTIMATE_ALL = ESTIMATE_FIXED + ("valid_till", "total", "status", "converted_invoice_id", "operation_key")


def _sign(column, sign):
    return sign_check(column, sign)


def _amount(table, column, sign):
    return [sa.CheckConstraint(scale_check(column, "currency"), name=f"ck_{table}_{column}_scale"),
            sa.CheckConstraint(_sign(column, sign), name=f"ck_{table}_{column}_sign")]


def _tables() -> None:
    op.create_table('sales_estimate',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.String(length=36), nullable=False),
        sa.Column('posting_date', sa.Date(), nullable=False),
        sa.Column('valid_till', sa.Date(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('total', sa.String(length=40), nullable=False),
        sa.Column('status', sa.String(length=8), nullable=False),
        sa.Column('converted_invoice_id', sa.String(length=36), nullable=True),
        sa.Column('operation_key', sa.String(length=36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['currency'], ['currency.code']),
        sa.ForeignKeyConstraint(['company_id', 'customer_id'], ['party.company_id', 'party.id'],
                                name='fk_sales_estimate_customer'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_estimate_company_id'),
        sa.UniqueConstraint('company_id', 'id', 'currency', name='uq_sales_estimate_currency_key'),
        sa.UniqueConstraint('company_id', 'number', name='uq_sales_estimate_number'),
        sa.UniqueConstraint('operation_key', name='uq_sales_estimate_operation_key'),
        sa.CheckConstraint("status in ('open','ordered','lost')", name='ck_sales_estimate_status'),
        *_amount('sales_estimate', 'total', 'positive'),
    )
    op.create_table('sales_estimate_line',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('estimate_id', sa.String(length=36), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('line_no', sa.Integer(), nullable=False),
        sa.Column('item_id', sa.String(length=36), nullable=False),
        sa.Column('quantity', sa.String(length=40), nullable=False),
        sa.Column('rate', sa.String(length=40), nullable=False),
        sa.Column('amount', sa.String(length=40), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id', 'estimate_id', 'currency'],
                                ['sales_estimate.company_id', 'sales_estimate.id', 'sales_estimate.currency'],
                                name='fk_sales_estimate_line_estimate'),
        sa.ForeignKeyConstraint(['company_id', 'item_id'], ['item.company_id', 'item.id'],
                                name='fk_sales_estimate_line_item'),
        sa.UniqueConstraint('company_id', 'id', name='uq_sales_estimate_line_company_id'),
        sa.UniqueConstraint('estimate_id', 'line_no', name='uq_sales_estimate_line_no'),
        sa.CheckConstraint(rate_check('quantity'), name='ck_sales_estimate_line_quantity'),
        sa.CheckConstraint(rate_check('rate'), name='ck_sales_estimate_line_rate'),
        *_amount('sales_estimate_line', 'amount', 'positive'),
    )


def _changed(columns, op_new="NEW", op_old="OLD", distinct="IS NOT") -> str:
    return " OR ".join(f"{op_new}.{c} {distinct} {op_old}.{c}" for c in columns)


def _postgres_triggers(schema: str) -> None:
    # Pinned search_path: the books' schema, then pg_temp last, so a session's temporary table can never
    # stand in for sales_estimate (PostgreSQL searches pg_temp first unless it is named).
    path = f"SET search_path = {schema}, pg_temp"

    def function(name, body):
        op.execute(f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql {path} AS $$ BEGIN {body} END $$")

    def trigger(name, timing, table, fn, level="ROW"):
        op.execute(f"CREATE TRIGGER {name} {timing} ON {table} FOR EACH {level} EXECUTE FUNCTION {fn}()")

    function("erpclaw_estimate_refuse", "RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP;")
    function("erpclaw_sales_estimate_insert",
             "IF NEW.status <> 'open' THEN RAISE EXCEPTION 'sales_estimate: a quote is created open'; END IF; "
             "IF NEW.converted_invoice_id IS NOT NULL THEN "
             "RAISE EXCEPTION 'sales_estimate: a quote is created unlinked'; END IF; RETURN NEW;")
    function("erpclaw_sales_estimate_update",
             f"IF NOT ({ESTIMATE_FORWARD}) OR {_changed(('id', 'company_id'), distinct='IS DISTINCT FROM')} "
             f"OR (OLD.status <> 'open' AND ({_changed(ESTIMATE_ALL, distinct='IS DISTINCT FROM')})) "
             f"OR {_changed(ESTIMATE_FIXED, distinct='IS DISTINCT FROM')} "
             "OR (NEW.converted_invoice_id IS DISTINCT FROM OLD.converted_invoice_id "
             "AND (OLD.converted_invoice_id IS NOT NULL OR NEW.status IS DISTINCT FROM 'ordered')) THEN "
             "RAISE EXCEPTION 'sales_estimate: that change is refused once it is ordered or lost, and status only "
             "moves forward'; END IF; RETURN NEW;")
    function("erpclaw_sales_estimate_line_open",
             "IF (SELECT status FROM sales_estimate WHERE company_id = NEW.company_id AND id = NEW.estimate_id "
             "FOR SHARE) IS DISTINCT FROM 'open' THEN "
             "RAISE EXCEPTION 'sales_estimate_line: a line goes only into an open quote'; END IF; RETURN NEW;")
    function("erpclaw_sales_estimate_line_delete",
             "IF (SELECT status FROM sales_estimate WHERE company_id = OLD.company_id AND id = OLD.estimate_id "
             "FOR SHARE) IS DISTINCT FROM 'open' THEN "
             "RAISE EXCEPTION 'sales_estimate_line: a line leaves only an open quote'; END IF; RETURN OLD;")
    trigger("sales_estimate_insert_open", "BEFORE INSERT", "sales_estimate", "erpclaw_sales_estimate_insert")
    trigger("sales_estimate_update", "BEFORE UPDATE", "sales_estimate", "erpclaw_sales_estimate_update")
    trigger("sales_estimate_delete", "BEFORE DELETE", "sales_estimate", "erpclaw_estimate_refuse")
    trigger("sales_estimate_line_into_open", "BEFORE INSERT", "sales_estimate_line",
            "erpclaw_sales_estimate_line_open")
    trigger("sales_estimate_line_no_update", "BEFORE UPDATE", "sales_estimate_line", "erpclaw_estimate_refuse")
    trigger("sales_estimate_line_delete_open", "BEFORE DELETE", "sales_estimate_line",
            "erpclaw_sales_estimate_line_delete")
    for table in TABLES:  # TRUNCATE fires no row triggers
        trigger(f"{table}_no_truncate", "BEFORE TRUNCATE", table, "erpclaw_estimate_refuse", level="STATEMENT")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    _tables()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    _postgres_triggers(schema)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
