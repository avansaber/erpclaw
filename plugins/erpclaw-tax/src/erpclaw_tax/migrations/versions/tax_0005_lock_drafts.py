"""a tax delete locks its draft, as a bill line delete locks its bill

Revision ID: tax_0005
Revises: tax_0004
Create Date: 2026-11-19
Data class: schema

tax_0003 lets a DELETE of `tax_line` and `tax_line_tax` through while the
voucher has no posting, but does not lock the voucher's row. A raw DELETE
running at the same time as a submit of the same draft can remove the rows
of a voucher that is being posted. The app path is safe: the bill line
trigger locks the bill, and the submit rolls back.

What it changes, as `purchases_0003_bill_cancel.py` does for a draft's
lines:
- `tax_line`: a DELETE locks its document row FOR SHARE and requires it to
  be a draft (supplier_bill from purchase_bill, sales_invoice from
  sales_invoice), then still requires no posting. A sales_credit_note row
  locks its credit note and requires no posting (a credit note is never a
  draft). Any other voucher type keeps the posting check. A row whose
  voucher is already gone goes through, so an orphan can be cleaned.
- `tax_line_tax`: a DELETE finds its owning line, then locks that line's
  document FOR SHARE and requires a draft with no posting, as above. A row
  whose owning line is already gone goes through, as tax_0003 did.
- UPDATE stays refused, TRUNCATE stays refused, and the refusal text stays
  "DELETE refused".
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tax_0005'
down_revision = 'tax_0004'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_tax_line_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ DECLARE v_status text; BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'tax_line: UPDATE refused'; END IF; "
        f"IF OLD.voucher_type = 'supplier_bill' THEN "
        f"SELECT status INTO v_status FROM purchase_bill "
        f"WHERE company_id = OLD.company_id AND id = OLD.voucher_id FOR SHARE; "
        f"IF FOUND THEN "
        f"IF v_status IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = OLD.voucher_type AND voucher_id = OLD.voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"END IF; "
        f"ELSIF OLD.voucher_type = 'sales_invoice' THEN "
        f"SELECT status INTO v_status FROM sales_invoice "
        f"WHERE company_id = OLD.company_id AND id = OLD.voucher_id FOR SHARE; "
        f"IF FOUND THEN "
        f"IF v_status IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = OLD.voucher_type AND voucher_id = OLD.voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"END IF; "
        f"ELSIF OLD.voucher_type = 'sales_credit_note' THEN "
        f"PERFORM 1 FROM sales_credit_note "
        f"WHERE company_id = OLD.company_id AND id = OLD.voucher_id FOR SHARE; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = OLD.voucher_type AND voucher_id = OLD.voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"ELSE "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = OLD.voucher_type AND voucher_id = OLD.voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"END IF; "
        f"RETURN OLD; END $$")
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_tax_line_tax_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ DECLARE v_voucher_id text; v_status text; BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: UPDATE refused'; END IF; "
        f"IF OLD.owner_type = 'bill_line' THEN "
        f"SELECT bill_id INTO v_voucher_id FROM purchase_bill_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"SELECT status INTO v_status FROM purchase_bill "
        f"WHERE company_id = OLD.company_id AND id = v_voucher_id FOR SHARE; "
        f"IF FOUND THEN "
        f"IF v_status IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'supplier_bill' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"END IF; "
        f"ELSIF OLD.owner_type = 'sales_invoice_line' THEN "
        f"SELECT invoice_id INTO v_voucher_id FROM sales_invoice_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"SELECT status INTO v_status FROM sales_invoice "
        f"WHERE company_id = OLD.company_id AND id = v_voucher_id FOR SHARE; "
        f"IF FOUND THEN "
        f"IF v_status IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'sales_invoice' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"END IF; "
        f"ELSIF OLD.owner_type = 'sales_credit_note_line' THEN "
        f"SELECT credit_note_id INTO v_voucher_id FROM sales_credit_note_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"PERFORM 1 FROM sales_credit_note "
        f"WHERE company_id = OLD.company_id AND id = v_voucher_id FOR SHARE; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'sales_credit_note' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"END IF; "
        f"RETURN OLD; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
