"""Cancel a submitted bill and delete a draft bill's lines with the draft.

Revision ID: purchases_0003
Revises: purchases_0002
Data class: schema

PostgreSQL only (the books run on PostgreSQL). What it changes:
- `purchase_bill` gains `cancel_operation_key` (nullable, unique), set once
  when the bill is cancelled, never changed again.
- The bill status admits `cancelled`, and the update guard allows
  submitted -> cancelled only with no supplier payment standing, the bill's
  payable reversed and its posting reversed (the code posts the mirror and
  closes the payable first, so the database checks it).
- A bill line may be deleted while its bill is a draft, so deleting a
  draft removes its lines first; every update and every other delete is
  still refused, and only a draft bill itself can be deleted (as before).
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'purchases_0003'
down_revision = 'purchases_0002'
branch_labels = None
depends_on = None
creates = ()

BILL_FORWARD = ("NEW.status = OLD.status "
                "OR (OLD.status = 'draft' AND NEW.status = 'submitted') "
                "OR (OLD.status = 'submitted' AND NEW.status = 'cancelled')")
BILL_FIXED = ("number", "supplier_id", "bill_date", "due_date", "reference", "currency", "total",
              "rate", "functional_currency", "functional_total",
              "operation_key", "submit_operation_key", "created_at")
# the allocations to this bill's payable of payments still standing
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


def _changed(columns) -> str:
    return " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.add_column("purchase_bill", sa.Column("cancel_operation_key", sa.String(length=36), nullable=True))
    op.create_unique_constraint("uq_purchase_bill_cancel_key", "purchase_bill", ["cancel_operation_key"])
    op.drop_constraint("ck_purchase_bill_status", "purchase_bill", type_="check")
    op.create_check_constraint("ck_purchase_bill_status", "purchase_bill",
                               "status in ('draft','submitted','cancelled')")
    # SECURITY DEFINER with the books' schema pinned, as the sales invoice
    # rule: the cancel guard reads payments, payables and postings the runtime
    # role may not read in full, and no session's temporary table can stand in.
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_purchase_bill_update() RETURNS trigger "
        f"LANGUAGE plpgsql SECURITY DEFINER {path} AS $$ BEGIN "
        f"IF NOT ({BILL_FORWARD}) OR {_changed(('id', 'company_id'))} "
        f"OR (OLD.status <> 'draft' AND ({_changed(BILL_FIXED)})) "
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
    op.execute("DROP TRIGGER IF EXISTS purchase_bill_line_no_change ON purchase_bill_line")
    op.execute(
        f"CREATE FUNCTION erpclaw_purchase_bill_line_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'purchase_bill_line: UPDATE refused'; END IF; "
        f"IF (SELECT status FROM purchase_bill WHERE company_id = OLD.company_id AND id = OLD.bill_id "
        f"FOR SHARE) IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'purchase_bill_line: DELETE refused'; END IF; "
        f"RETURN OLD; END $$")
    op.execute("CREATE TRIGGER purchase_bill_line_no_change BEFORE UPDATE OR DELETE ON purchase_bill_line "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_purchase_bill_line_change()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
