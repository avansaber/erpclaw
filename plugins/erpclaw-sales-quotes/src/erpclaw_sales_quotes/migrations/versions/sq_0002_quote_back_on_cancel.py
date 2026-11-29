"""A cancelled invoice gives its quote back: ordered to open, with the link cleared; each conversion is recorded.

Revision ID: sq_0002
Revises: sq_0001
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `sales_estimate_conversion`, the record of each conversion: one row per
  conversion (the quote, the invoice as the converter linked it, the time),
  written by `mark_ordered` with the flip, in the same transaction. It is
  the reference the books rely on for "this invoice was converted from that
  quote": it outlives the link that a cancel of the invoice clears, and a
  second conversion of the same quote adds a second row. Append-only, as
  core 0001's `_append_only` makes it: every UPDATE and DELETE is refused
  (row trigger), and TRUNCATE (statement trigger). A row goes in only for a
  quote that stands ordered with that invoice linked, so no row records a
  conversion that did not happen. No reference to the invoice table (the
  sales plugin owns it): the invoice is kept as linked, an id or a number.
- The fill: each quote already ordered with a link gets its row from that
  link. Its time is unknown (`converted_at` null: converted before the
  record began); every later row carries its time.
- The quote trigger (`erpclaw_sales_estimate_update`) also allows one
  backward move, `ordered` to `open` with the invoice link cleared, and
  nothing else in the row changed. It is allowed only while the linked
  invoice stands cancelled and was cancelled in the current transaction
  (its row still in progress, by txid_status, the pattern of sales_0011):
  `cancel_invoice` makes the move through the quotes plugin's service in
  the cancel's own transaction, and a direct update without that cancel
  finds none and stays refused. The invoice is matched by the link as it
  is stored (an id or a number). The invoice table is read only on this
  move, so the books of a quote that never moves back never read it. The
  move never touches the conversion record; the audit log keeps the event
  (`reopen_estimate`: the quote, the cancelled invoice, the time).
- Every other quote rule stays as sq_0001 made it: the forward moves, the
  frozen columns of an ordered or lost quote, a set link never replaced by
  another link, the line and delete rules.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sq_0002'
down_revision = 'sq_0001'
branch_labels = None
depends_on = None
creates = ('sales_estimate_conversion',)

CONVERSION = "sales_estimate_conversion"

# As sq_0001 made them.
ESTIMATE_FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'open' "
                    "AND NEW.status IN ('open','ordered','lost'))")
ESTIMATE_FIXED = ("number", "customer_id", "posting_date", "currency", "created_at")
ESTIMATE_ALL = ESTIMATE_FIXED + ("valid_till", "total", "status", "converted_invoice_id", "operation_key")
# The move back changes only the status and the link: every other column stays.
BACK_KEPT = ("id", "company_id") + ESTIMATE_FIXED + ("valid_till", "total", "operation_key")
# The linked invoice, cancelled in the current transaction: it stands cancelled and its row is still in
# progress (txid_status sees through the approval's savepoint, as in sales_0011). A row of another open
# transaction is never visible here, so "in progress" is this transaction's own cancel.
CANCELLED_NOW = ("EXISTS (SELECT 1 FROM sales_invoice inv WHERE inv.company_id = OLD.company_id "
                 "AND OLD.converted_invoice_id IN (inv.id, inv.number) AND inv.status = 'cancelled' "
                 "AND txid_status(inv.xmin::text::bigint) = 'in progress')")

# A conversion row names a quote that stands ordered with that invoice linked (the flip comes first).
CONVERSION_INSERT = ("IF NOT EXISTS (SELECT 1 FROM sales_estimate e WHERE e.company_id = NEW.company_id "
                     "AND e.id = NEW.estimate_id AND e.status = 'ordered' "
                     "AND e.converted_invoice_id = NEW.invoice_id) THEN "
                     "RAISE EXCEPTION 'sales_estimate_conversion: a conversion is recorded only for a quote ordered "
                     "with that invoice linked'; END IF; RETURN NEW;")
# The fill: the quotes already ordered, each from its link; the time of those conversions is unknown.
FILL = (f"INSERT INTO {CONVERSION} (id, company_id, estimate_id, invoice_id, converted_at) "
        "SELECT gen_random_uuid()::text, company_id, id, converted_invoice_id, NULL FROM sales_estimate "
        "WHERE status = 'ordered' AND converted_invoice_id IS NOT NULL ORDER BY company_id, number")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


# sq_0001's rule, word for word.
FORWARD_RULE = (f"IF NOT ({ESTIMATE_FORWARD}) OR {_changed(('id', 'company_id'))} "
                f"OR (OLD.status <> 'open' AND ({_changed(ESTIMATE_ALL)})) "
                f"OR {_changed(ESTIMATE_FIXED)} "
                "OR (NEW.converted_invoice_id IS DISTINCT FROM OLD.converted_invoice_id "
                "AND (OLD.converted_invoice_id IS NOT NULL OR NEW.status IS DISTINCT FROM 'ordered')) THEN "
                "RAISE EXCEPTION 'sales_estimate: that change is refused once it is ordered or lost, and status only "
                "moves forward'; END IF; RETURN NEW;")
# The one backward move, checked in two steps: the shape first, then the cancel (planned only when reached).
BACK_RULE = ("IF OLD.status = 'ordered' AND NEW.status = 'open' THEN "
             f"IF OLD.converted_invoice_id IS NULL OR NEW.converted_invoice_id IS NOT NULL OR {_changed(BACK_KEPT)} "
             "THEN RAISE EXCEPTION 'sales_estimate: an ordered quote goes back to open only with its invoice link "
             "cleared and nothing else changed'; END IF; "
             f"IF NOT {CANCELLED_NOW} THEN "
             "RAISE EXCEPTION 'sales_estimate: an ordered quote goes back to open only when its invoice is "
             "cancelled in the same transaction'; END IF; "
             "RETURN NEW; END IF; ")


def _function(path: str, name: str, body: str) -> str:
    return (f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql {path} "
            f"AS $$ BEGIN {body} END $$")


def _path(bind) -> str:
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    # Pinned search_path, as sq_0001: the books' schema, then pg_temp last.
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    return f"SET search_path = {schema}, pg_temp"


def _conversion_table() -> None:
    op.create_table(CONVERSION,
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('company_id', sa.String(length=36), nullable=False),
        sa.Column('estimate_id', sa.String(length=36), nullable=False),
        sa.Column('invoice_id', sa.String(length=36), nullable=False),
        sa.Column('converted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.ForeignKeyConstraint(['company_id'], ['company.id']),
        sa.ForeignKeyConstraint(['company_id', 'estimate_id'], ['sales_estimate.company_id', 'sales_estimate.id'],
                                name='fk_sales_estimate_conversion_estimate'),
        sa.UniqueConstraint('company_id', 'estimate_id', 'invoice_id', name='uq_sales_estimate_conversion'),
    )
    op.create_index('ix_sales_estimate_conversion_invoice', CONVERSION, ['company_id', 'invoice_id'])


def _conversion_triggers(path: str) -> None:
    op.execute(_function(path, "erpclaw_sales_estimate_conversion_insert", CONVERSION_INSERT))
    op.execute(f"CREATE TRIGGER {CONVERSION}_insert_ordered BEFORE INSERT ON {CONVERSION} "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_sales_estimate_conversion_insert()")
    # Append-only, as core 0001's _append_only: sq_0001's refusal function (pinned path) for every UPDATE and
    # DELETE, and a statement trigger for TRUNCATE, which fires no row triggers.
    op.execute(f"CREATE TRIGGER {CONVERSION}_append_only BEFORE UPDATE OR DELETE ON {CONVERSION} "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_estimate_refuse()")
    op.execute(f"CREATE TRIGGER {CONVERSION}_no_truncate BEFORE TRUNCATE ON {CONVERSION} "
               "FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_estimate_refuse()")


def upgrade() -> None:
    path = _path(op.get_bind())
    _conversion_table()
    _conversion_triggers(path)
    op.execute(FILL)  # through the insert guard: each filled row names a quote ordered with that link
    op.execute(_function(path, "erpclaw_sales_estimate_update", BACK_RULE + FORWARD_RULE))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
