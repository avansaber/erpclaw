"""a draft's tax rows go with the draft: DELETE only while the voucher has no posting

Revision ID: tax_0003
Revises: tax_0002
Create Date: 2026-11-19
Data class: schema

Both tables are insert-only today (tax_0002 refuses every UPDATE and DELETE).
A taxed draft bill deleted with `delete_draft_bill` leaves its rows in
`tax_line` and `tax_line_tax`, and then `change_tax_rate` active false is
refused for ever (a tax row whose voucher has no posting means "in use").
Source: Frappe deletes a draft's child rows with the draft, in the same
transaction.

What it changes, as `purchases_0003_bill_cancel.py` does for a draft's lines:
- `tax_line`: DELETE goes through only when no posting exists for the row's
  (voucher_type, voucher_id); UPDATE stays refused.
- `tax_line_tax`: DELETE goes through only when the owning line's voucher has
  no posting (bill_line via purchase_bill_line to supplier_bill, and the two
  sales line types); a row whose owning line is already gone goes through, so
  an orphan from a draft deleted before this revision can be cleaned. UPDATE
  stays refused.
- TRUNCATE stays refused on both tables.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tax_0003'
down_revision = 'tax_0002'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute("DROP TRIGGER IF EXISTS tax_line_no_change ON tax_line")
    op.execute("DROP TRIGGER IF EXISTS tax_line_tax_no_change ON tax_line_tax")
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_tax_line_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'tax_line: UPDATE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = OLD.voucher_type AND voucher_id = OLD.voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line: DELETE refused'; END IF; "
        f"RETURN OLD; END $$")
    op.execute("CREATE TRIGGER tax_line_no_change BEFORE UPDATE OR DELETE ON tax_line "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_tax_line_change()")
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_tax_line_tax_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ DECLARE v_voucher_id text; BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: UPDATE refused'; END IF; "
        f"IF OLD.owner_type = 'bill_line' THEN "
        f"SELECT bill_id INTO v_voucher_id FROM purchase_bill_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'supplier_bill' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"ELSIF OLD.owner_type = 'sales_invoice_line' THEN "
        f"SELECT invoice_id INTO v_voucher_id FROM sales_invoice_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'sales_invoice' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"ELSIF OLD.owner_type = 'sales_credit_note_line' THEN "
        f"SELECT credit_note_id INTO v_voucher_id FROM sales_credit_note_line "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = 'sales_credit_note' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"END IF; "
        f"RETURN OLD; END $$")
    op.execute("CREATE TRIGGER tax_line_tax_no_change BEFORE UPDATE OR DELETE ON tax_line_tax "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_tax_line_tax_change()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
