"""a supplier credit line may own tax rows, and a posted credit keeps them

Revision ID: tax_0006
Revises: tax_0005
Create Date: 2026-12-22
Data class: schema

A supplier credit on a bill with tax stores its share of each tax as tax rows of its own, linked to the credit's
line. PostgreSQL only (the books run on PostgreSQL). What it changes:
- `tax_line_tax`'s owner check takes one more owner type, `supplier_credit_line`. No row changes: every row
  already passes the new check.
- `erpclaw_tax_line_tax_change` learns that owner type, as it knows a sales credit note line: a DELETE of the
  link row of a supplier credit line locks its credit FOR SHARE and is refused once the credit has a posting.
  Without this branch the function let such a delete through. A credit is never a draft.
- `erpclaw_tax_line_change` needs nothing: its last branch already refuses a delete of a row whose voucher has a
  posting.
UPDATE stays refused, and the refusal text stays "DELETE refused".
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'tax_0006'
down_revision = 'tax_0005'
branch_labels = None
depends_on = None
creates = ()


def _draft_owner(owner_type: str, table: str, column: str, document: str, voucher_type: str) -> str:
    return (
        f"ELSIF OLD.owner_type = '{owner_type}' THEN "
        f"SELECT {column} INTO v_voucher_id FROM {table} "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"SELECT status INTO v_status FROM {document} "
        f"WHERE company_id = OLD.company_id AND id = v_voucher_id FOR SHARE; "
        f"IF FOUND THEN "
        f"IF v_status IS DISTINCT FROM 'draft' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = '{voucher_type}' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; "
        f"END IF; ")


def _credit_owner(owner_type: str, table: str, column: str, document: str, voucher_type: str) -> str:
    return (
        f"ELSIF OLD.owner_type = '{owner_type}' THEN "
        f"SELECT {column} INTO v_voucher_id FROM {table} "
        f"WHERE company_id = OLD.company_id AND id = OLD.owner_line_id; "
        f"IF FOUND THEN "
        f"PERFORM 1 FROM {document} "
        f"WHERE company_id = OLD.company_id AND id = v_voucher_id FOR SHARE; "
        f"IF EXISTS (SELECT 1 FROM posting WHERE company_id = OLD.company_id "
        f"AND voucher_type = '{voucher_type}' AND voucher_id = v_voucher_id) THEN "
        f"RAISE EXCEPTION 'tax_line_tax: DELETE refused'; END IF; "
        f"END IF; ")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    op.drop_constraint('ck_tax_line_tax_owner', 'tax_line_tax', type_='check')
    op.create_check_constraint(
        'ck_tax_line_tax_owner', 'tax_line_tax',
        "owner_type in ('sales_invoice_line','sales_credit_note_line','bill_line','supplier_credit_line')")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_tax_line_tax_change() RETURNS trigger LANGUAGE plpgsql {path} "
        f"AS $$ DECLARE v_voucher_id text; v_status text; BEGIN "
        f"IF TG_OP = 'UPDATE' THEN "
        f"RAISE EXCEPTION 'tax_line_tax: UPDATE refused'; END IF; "
        f"IF FALSE THEN NULL; "
        + _draft_owner("bill_line", "purchase_bill_line", "bill_id", "purchase_bill", "supplier_bill")
        + _draft_owner("sales_invoice_line", "sales_invoice_line", "invoice_id", "sales_invoice", "sales_invoice")
        + _credit_owner("sales_credit_note_line", "sales_credit_note_line", "credit_note_id", "sales_credit_note",
                        "sales_credit_note")
        + _credit_owner("supplier_credit_line", "supplier_credit_line", "credit_id", "supplier_credit",
                        "supplier_credit")
        + "END IF; RETURN OLD; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
