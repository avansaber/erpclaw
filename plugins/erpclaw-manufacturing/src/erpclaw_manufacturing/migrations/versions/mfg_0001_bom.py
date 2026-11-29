"""Create append-only bills of materials."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0001_bom"
down_revision = None
branch_labels = ("manufacturing",)
depends_on = None
creates = ("mfg_bom_rev", "mfg_bom_line", "mfg_bom_operation")

DDL = (
    """CREATE TABLE mfg_bom_rev (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        finished_item_id VARCHAR(36) NOT NULL, warehouse_id VARCHAR(36) NOT NULL,
        rev_no INTEGER NOT NULL CHECK (rev_no > 0), created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        UNIQUE (company_id, id), UNIQUE (company_id, finished_item_id, rev_no),
        FOREIGN KEY (company_id, finished_item_id) REFERENCES item(company_id, id))""",
    r"""CREATE TABLE mfg_bom_line (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL, rev_id VARCHAR(36) NOT NULL,
        line_no INTEGER NOT NULL CHECK (line_no > 0), component_item_id VARCHAR(36) NOT NULL,
        qty VARCHAR(40) NOT NULL,
        FOREIGN KEY (company_id, rev_id) REFERENCES mfg_bom_rev(company_id, id),
        FOREIGN KEY (company_id, component_item_id) REFERENCES item(company_id, id),
        UNIQUE (rev_id, line_no), UNIQUE (rev_id, component_item_id),
        CONSTRAINT ck_mfg_bom_line_qty_positive CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND qty ~ '[1-9]'))""",
    """CREATE TABLE mfg_bom_operation (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        operation_key VARCHAR(100) NOT NULL, payload_hash VARCHAR(64) NOT NULL, rev_id VARCHAR(36) NOT NULL,
        FOREIGN KEY (company_id, rev_id) REFERENCES mfg_bom_rev(company_id, id),
        UNIQUE (company_id, operation_key))""",
)


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for ddl in DDL:
        op.execute(ddl)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    op.execute(f"CREATE FUNCTION erpclaw_mfg_refuse() RETURNS trigger LANGUAGE plpgsql SET search_path = {schema}, pg_temp AS $$ BEGIN RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP; END $$")
    for table in creates:
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION erpclaw_mfg_refuse()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    raise NotImplementedError("revisions that hold books do not downgrade")
