"""Check that BOM warehouses belong to the same company."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0002_bom_warehouse"
down_revision = "mfg_0001_bom"
branch_labels = None
depends_on = None
creates = ()


def upgrade():
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(f"""CREATE FUNCTION erpclaw_mfg_bom_warehouse() RETURNS trigger
        LANGUAGE plpgsql SET search_path = {schema}, pg_temp AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM stock_warehouse
                           WHERE id = NEW.warehouse_id AND company_id = NEW.company_id) THEN
                RAISE EXCEPTION 'BOM warehouse does not belong to company';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER mfg_bom_rev_warehouse BEFORE INSERT ON mfg_bom_rev
        FOR EACH ROW EXECUTE FUNCTION erpclaw_mfg_bom_warehouse()""")


def downgrade():
    op.execute("DROP TRIGGER mfg_bom_rev_warehouse ON mfg_bom_rev")
    op.execute("DROP FUNCTION erpclaw_mfg_bom_warehouse()")
