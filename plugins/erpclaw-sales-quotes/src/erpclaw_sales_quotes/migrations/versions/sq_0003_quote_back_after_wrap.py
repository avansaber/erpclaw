"""The quote rule's same-transaction test rebuilds the full transaction id, so it holds after wraparound.

Revision ID: sq_0003
Revises: sq_0002
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- New `erpclaw_estimate_full_id(xmin32, current_id)`: the 64-bit id of a row's 32-bit `xmin` in the epoch
  that puts it nearest the current top-level id (`pg_current_xact_id`), within half the 32-bit range either
  way. A row written under a savepoint carries the subtransaction's id, just above its parent's, so the
  nearest epoch is still its own, including when the wrap falls between the parent and the subtransaction.
  The sales plugin holds its own copy of the rebuild for its order rule; the two stay separate so neither
  plugin's migrations depend on the other's functions.
- The quote rule (`erpclaw_sales_estimate_update`) is rewritten from sq_0002's text with only its one
  same-transaction test changed: `pg_xact_status(erpclaw_estimate_full_id(inv.xmin::text::bigint,
  pg_current_xact_id())) = 'in progress'` in place of the epoch-free status test on the bare cast.
  The status test itself is unchanged, so a direct update without a cancel in the same transaction is
  still refused. The forward rule and the backward move's shape stay word for word as sq_0002 made them,
  and the conversion record is untouched.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'sq_0003'
down_revision = 'sq_0002'
branch_labels = None
depends_on = None
creates = ()  # two functions only: the rebuild and the quote rule it serves


def _full_id_function(path: str) -> str:
    return f"""CREATE OR REPLACE FUNCTION erpclaw_estimate_full_id(xmin32 bigint, current_id xid8)
RETURNS xid8 LANGUAGE sql IMMUTABLE {path}
AS $$ SELECT (CASE WHEN base + xmin32 - cur > 2147483648 THEN base + xmin32 - 4294967296
WHEN base + xmin32 - cur < -2147483648 THEN base + xmin32 + 4294967296
ELSE base + xmin32 END)::text::xid8
FROM (SELECT (current_id::text::bigint / 4294967296) * 4294967296 AS base,
current_id::text::bigint AS cur) AS s $$"""


# As sq_0002 made them.
ESTIMATE_FORWARD = ("NEW.status = OLD.status OR (OLD.status = 'open' "
                    "AND NEW.status IN ('open','ordered','lost'))")
ESTIMATE_FIXED = ("number", "customer_id", "posting_date", "currency", "created_at")
ESTIMATE_ALL = ESTIMATE_FIXED + ("valid_till", "total", "status", "converted_invoice_id", "operation_key")
# The move back changes only the status and the link: every other column stays.
BACK_KEPT = ("id", "company_id") + ESTIMATE_FIXED + ("valid_till", "total", "operation_key")
# The linked invoice, cancelled in the current transaction: it stands cancelled and its row is still in
# progress (pg_xact_status on the epoch-correct id sees through the approval's savepoint, and holds after
# the 32-bit id wraps). A row of another open transaction is never visible here, so "in progress" is this
# transaction's own cancel.
CANCELLED_NOW = ("EXISTS (SELECT 1 FROM sales_invoice inv WHERE inv.company_id = OLD.company_id "
                 "AND OLD.converted_invoice_id IN (inv.id, inv.number) AND inv.status = 'cancelled' "
                 "AND pg_xact_status(erpclaw_estimate_full_id(inv.xmin::text::bigint, pg_current_xact_id())) = 'in progress')")


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


# sq_0002's rules, word for word.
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


def upgrade() -> None:
    path = _path(op.get_bind())
    op.execute(_full_id_function(path))
    op.execute(_function(path, "erpclaw_sales_estimate_update", BACK_RULE + FORWARD_RULE))


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
