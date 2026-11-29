"""A bill that names its goods receipt takes over the receipt's payable.

Revision ID: 0033
Revises: 0032
Data class: schema

What it changes:
- The `supplier_payable` row guard accepts exactly one more change: the
  takeover, where the open item of a goods receipt starts pointing to the
  bill that names it, once. Only the source number moves, from the
  receipt's number to the bill's number; the source type and id stay on
  the receipt, so the item's original posting (which the payables figure
  and every supplier payment recheck) is still the receipt's, and every
  other column stays equal, so the amounts and the supplier cannot move
  with it. The direction is pinned by the two number series the engine
  itself writes (`GR-` to `BILL-`), so a taken-over item cannot move
  again. Every other UPDATE still passes only when no column but
  `outstanding`, `functional_outstanding` and `status` changed, with the
  same message as before. The trigger keeps its name
  (`supplier_payable_columns`); only its function changes, so the shared
  `erpclaw_only_columns` keeps serving the other tables.
- A writer, `erpclaw_takeover_payable`, performs that one conditional
  UPDATE and returns 1 when it moved the row, else 0. It runs as its
  owner (SECURITY DEFINER, with the books' schema pinned), because the
  runtime role holds no UPDATE on the source columns and the core policy
  grants only what the code updates elsewhere. The trigger above is its
  backstop: the writer can only make the takeover-shaped change.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = '0033'
down_revision = '0032'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # SECURITY DEFINER with the books' schema pinned, as the sales invoice
    # rule: no session's temporary table can stand in for the payable table.
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_supplier_payable_update() RETURNS trigger LANGUAGE plpgsql AS $$ "
        "DECLARE n jsonb := to_jsonb(NEW); o jsonb := to_jsonb(OLD); BEGIN "
        "IF OLD.source_type = 'stock_goods_received' AND NEW.source_type = 'stock_goods_received' "
        "AND OLD.source_id = NEW.source_id AND OLD.status = 'open' AND NEW.status = 'open' "
        "AND OLD.source_number LIKE 'GR-%' AND NEW.source_number LIKE 'BILL-%' "
        "AND (n - 'source_number') IS NOT DISTINCT FROM (o - 'source_number') "
        "THEN RETURN NEW; END IF; "
        "n := n - 'outstanding' - 'functional_outstanding' - 'status'; "
        "o := o - 'outstanding' - 'functional_outstanding' - 'status'; "
        "IF n IS DISTINCT FROM o THEN RAISE EXCEPTION 'table %: only outstanding, functional_outstanding, "
        "status may change', TG_TABLE_NAME; END IF; RETURN NEW; END $$")
    op.execute("DROP TRIGGER IF EXISTS supplier_payable_columns ON supplier_payable")
    op.execute("CREATE TRIGGER supplier_payable_columns BEFORE UPDATE ON supplier_payable "
               "FOR EACH ROW EXECUTE FUNCTION erpclaw_supplier_payable_update()")
    op.execute(
        f"CREATE OR REPLACE FUNCTION erpclaw_takeover_payable(p_company_id text, p_payable_id text, "
        f"p_supplier_id text, p_outstanding text, p_bill_number text) "
        f"RETURNS integer LANGUAGE plpgsql SECURITY DEFINER {path} AS $$ "
        f"DECLARE n integer; BEGIN "
        f"UPDATE supplier_payable SET source_number = p_bill_number "
        f"WHERE company_id = p_company_id AND id = p_payable_id AND supplier_id = p_supplier_id "
        f"AND source_type = 'stock_goods_received' AND status = 'open' AND outstanding = p_outstanding "
        f"AND source_number LIKE 'GR-%'; "
        f"GET DIAGNOSTICS n = ROW_COUNT; RETURN n; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
