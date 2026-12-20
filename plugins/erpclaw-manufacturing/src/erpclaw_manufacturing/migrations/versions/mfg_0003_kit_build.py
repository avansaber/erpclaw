"""Create the append-only kit builds and unbuilds."""
from alembic import op
import sqlalchemy as sa

revision = "mfg_0003_kit_build"
down_revision = "mfg_0002_bom_warehouse"
branch_labels = None
depends_on = None
creates = ("mfg_kit_build", "mfg_kit_unbuild")

VALUE = r"'^(0|[1-9][0-9]*)(\.[0-9]+)?$'"
QTY = r"'^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$'"

DDL = (
    f"""CREATE TABLE mfg_kit_build (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, kit_item_id VARCHAR(36) NOT NULL, warehouse_id VARCHAR(36) NOT NULL,
        qty VARCHAR(40) NOT NULL, total_cost VARCHAR(40) NOT NULL, rev_id VARCHAR(36) NOT NULL,
        posting_id VARCHAR(36) REFERENCES posting(id), kit_line_no INTEGER NOT NULL, components TEXT NOT NULL,
        posting_date DATE NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, kit_item_id) REFERENCES item(company_id, id),
        FOREIGN KEY (company_id, rev_id) REFERENCES mfg_bom_rev(company_id, id),
        UNIQUE (company_id, id), UNIQUE (company_id, number),
        CONSTRAINT ck_mfg_kit_build_qty_positive CHECK (qty ~ {QTY} AND qty ~ '[1-9]'),
        CONSTRAINT ck_mfg_kit_build_total_cost CHECK (total_cost ~ {VALUE}),
        CONSTRAINT ck_mfg_kit_build_kit_line_no CHECK (kit_line_no > 0))""",
    f"""CREATE TABLE mfg_kit_unbuild (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, build_id VARCHAR(36) NOT NULL, qty VARCHAR(40) NOT NULL,
        value VARCHAR(40) NOT NULL, posting_id VARCHAR(36) REFERENCES posting(id), posting_date DATE NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        FOREIGN KEY (company_id, build_id) REFERENCES mfg_kit_build(company_id, id),
        UNIQUE (company_id, number),
        CONSTRAINT ck_mfg_kit_unbuild_qty_positive CHECK (qty ~ {QTY} AND qty ~ '[1-9]'),
        CONSTRAINT ck_mfg_kit_unbuild_value CHECK (value ~ {VALUE}))""",
)


def upgrade():
    for ddl in DDL:
        op.execute(ddl)
    for table in creates:  # append-only, as the bills of materials are (mfg_0001_bom's refusal function)
        op.execute(f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION erpclaw_mfg_refuse()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION erpclaw_mfg_refuse()")


def downgrade():
    # Refused while a kit was built or unbuilt (the books would lose it); else the two tables go. A Python guard, as the
    # core revisions read with op.get_bind(): the migration lint leaves a downgrade's refusal out by design.
    bind = op.get_bind()
    for table in creates:
        if bind.execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first() is not None:
            raise RuntimeError("a kit build is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.execute(f"DROP TABLE {table}")
