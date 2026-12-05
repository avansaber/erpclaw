"""Bins, their stock, the bin on a voucher line and the bin target on a barcode.

Revision ID: stock_0007
Revises: stock_0006
Data class: schema

Two new stock tables, frozen literal DDL: stock_bin and stock_bin_stock. The voucher line gains a
nullable bin, and the barcode's item turns nullable with a nullable bin beside it, exactly one of the
two set. Every old row stays valid: voucher lines keep no bin, and every old barcode names an item.
The bin guard refuses DELETE and an UPDATE of any column but the code and the active mark; the
bin-stock guard refuses DELETE and an UPDATE of any column but the quantity. Each new table gets the
no-truncate guard on erpclaw_stock_refuse().
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = "stock_0007"
down_revision = "stock_0006"
branch_labels = None
depends_on = None
creates = (
    "stock_bin",
    "stock_bin_stock",
)

DDL = (
    r"""CREATE TABLE stock_bin (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    warehouse_id VARCHAR(36) NOT NULL,
    code VARCHAR(40) NOT NULL,
    kind VARCHAR(10) DEFAULT 'bin' NOT NULL,
    active BOOLEAN DEFAULT 'true' NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_bin_warehouse FOREIGN KEY(company_id, warehouse_id) REFERENCES stock_warehouse (company_id, id),
    CONSTRAINT uq_stock_bin_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_bin_code UNIQUE (warehouse_id, code),
    CONSTRAINT ck_stock_bin_code CHECK (code <> ''),
    CONSTRAINT ck_stock_bin_kind CHECK (kind in ('bin', 'shelf', 'rack', 'cold_room', 'stage', 'quarantine')),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE stock_bin_stock (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    bin_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    qty VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_stock_bin_stock_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id),
    CONSTRAINT fk_stock_bin_stock_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_stock_bin_stock_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_stock_bin_stock_pair UNIQUE (bin_id, item_id),
    CONSTRAINT ck_stock_bin_stock_qty CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$'),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
)

ALTERS = (
    r"""ALTER TABLE stock_voucher_line ADD COLUMN bin_id VARCHAR(36)""",
    r"""ALTER TABLE stock_voucher_line ADD CONSTRAINT fk_stock_voucher_line_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id)""",
    r"""ALTER TABLE stock_barcode ALTER COLUMN item_id DROP NOT NULL""",
    r"""ALTER TABLE stock_barcode ADD COLUMN bin_id VARCHAR(36)""",
    r"""ALTER TABLE stock_barcode ADD CONSTRAINT fk_stock_barcode_bin FOREIGN KEY(company_id, bin_id) REFERENCES stock_bin (company_id, id)""",
    r"""ALTER TABLE stock_barcode ADD CONSTRAINT ck_stock_barcode_target CHECK ((item_id is null) <> (bin_id is null))""",
)

BIN_COLUMNS = "id, company_id, warehouse_id, kind, created_at"
BIN_STOCK_COLUMNS = "id, company_id, bin_id, item_id"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
        op.execute(statement)
    for statement in ALTERS:
        op.execute(statement)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # Reuse stock_0001's pinned refusal function, explicitly in the books schema.
    op.execute(f"CREATE TRIGGER stock_bin_no_change BEFORE DELETE OR UPDATE OF {BIN_COLUMNS} "
               f"ON {schema}.stock_bin FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute(f"CREATE TRIGGER stock_bin_no_truncate BEFORE TRUNCATE "
               f"ON {schema}.stock_bin FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute(f"CREATE TRIGGER stock_bin_stock_no_change BEFORE DELETE OR UPDATE OF {BIN_STOCK_COLUMNS} "
               f"ON {schema}.stock_bin_stock FOR EACH ROW EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")
    op.execute(f"CREATE TRIGGER stock_bin_stock_no_truncate BEFORE TRUNCATE "
               f"ON {schema}.stock_bin_stock FOR EACH STATEMENT EXECUTE FUNCTION {schema}.erpclaw_stock_refuse()")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
