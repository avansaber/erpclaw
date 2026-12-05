"""the warehouse pick and package tables, to the core books rules

Revision ID: warehouse_0001
Revises: (base of the warehouse branch)
Data class: schema

The base of the warehouse plugin's branch: its own base, no depends_on; the
engine checks that the books' core revision is at or after the manifest's.
Composite company keys on every reference; a pick number and a package number
are unique per company, as is a package barcode when set; quantities are plain
text, canonical, with at most four places. The warehouse holds no key to a
stock or sales table. Triggers, the second layer behind the runtime role's
privileges (the books run on PostgreSQL only):
- a pick is updated on its status, picker and delivery only, never deleted;
- a pick line is updated on its picked quantity only, never deleted;
- a package is updated on its status only, never deleted;
- a package line is never updated or deleted;
- TRUNCATE is refused, and the trigger function resolves tables in the books'
  schema only.
No downgrade: it holds books.
"""
from alembic import op
import sqlalchemy as sa

revision = 'warehouse_0001'
down_revision = None
branch_labels = ('warehouse',)
depends_on = None
creates = ('warehouse_pick', 'warehouse_pick_line', 'warehouse_package', 'warehouse_package_line')

PICK_COLUMNS = "id, company_id, number, order_id, order_number, warehouse_id, operation_key, created_by, created_at"
PICK_LINE_COLUMNS = "id, company_id, pick_id, line_no, order_line_id, item_id, bin_id, lot_id, serial, to_pick"
PACKAGE_COLUMNS = "id, company_id, number, pick_id, kind, barcode, created_at"

DDL = (
    r"""CREATE TABLE warehouse_pick (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    order_id VARCHAR(36) NOT NULL,
    order_number VARCHAR(40) NOT NULL,
    warehouse_id VARCHAR(36) NOT NULL,
    status VARCHAR(10) NOT NULL,
    picker VARCHAR(60),
    delivery_id VARCHAR(36),
    operation_key VARCHAR(36),
    created_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_warehouse_pick_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_warehouse_pick_number UNIQUE (company_id, number),
    CONSTRAINT uq_warehouse_pick_operation_key UNIQUE (operation_key),
    CONSTRAINT ck_warehouse_pick_status CHECK (status in ('open','picked','done','cancelled')),
    FOREIGN KEY(company_id) REFERENCES company (id)
)""",
    r"""CREATE TABLE warehouse_pick_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    pick_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL,
    order_line_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    bin_id VARCHAR(36),
    lot_id VARCHAR(36),
    serial VARCHAR(60),
    to_pick VARCHAR(40) NOT NULL,
    picked VARCHAR(40) DEFAULT '0' NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_warehouse_pick_line_pick FOREIGN KEY(company_id, pick_id) REFERENCES warehouse_pick (company_id, id),
    CONSTRAINT fk_warehouse_pick_line_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_warehouse_pick_line_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_warehouse_pick_line_number UNIQUE (pick_id, line_no),
    CONSTRAINT ck_warehouse_pick_line_number CHECK (line_no > 0),
    CONSTRAINT ck_warehouse_pick_line_to_pick_positive CHECK (to_pick ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND to_pick ~ '[1-9]'),
    CONSTRAINT ck_warehouse_pick_line_to_pick_canonical CHECK (to_pick ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$'),
    CONSTRAINT ck_warehouse_pick_line_picked CHECK (picked ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$')
)""",
    r"""CREATE TABLE warehouse_package (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    pick_id VARCHAR(36) NOT NULL,
    kind VARCHAR(8) DEFAULT 'box' NOT NULL,
    barcode VARCHAR(64),
    status VARCHAR(8) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_warehouse_package_pick FOREIGN KEY(company_id, pick_id) REFERENCES warehouse_pick (company_id, id),
    CONSTRAINT uq_warehouse_package_company_id UNIQUE (company_id, id),
    CONSTRAINT uq_warehouse_package_number UNIQUE (company_id, number),
    CONSTRAINT uq_warehouse_package_barcode UNIQUE (company_id, barcode),
    CONSTRAINT ck_warehouse_package_kind CHECK (kind in ('box','pallet','envelope')),
    CONSTRAINT ck_warehouse_package_status CHECK (status in ('open','closed'))
)""",
    r"""CREATE TABLE warehouse_package_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    package_id VARCHAR(36) NOT NULL,
    pick_line_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    lot_id VARCHAR(36),
    qty VARCHAR(40) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_warehouse_package_line_package FOREIGN KEY(company_id, package_id) REFERENCES warehouse_package (company_id, id),
    CONSTRAINT fk_warehouse_package_line_pick_line FOREIGN KEY(company_id, pick_line_id) REFERENCES warehouse_pick_line (company_id, id),
    CONSTRAINT fk_warehouse_package_line_item FOREIGN KEY(company_id, item_id) REFERENCES item (company_id, id),
    CONSTRAINT uq_warehouse_package_line_company_id UNIQUE (company_id, id),
    CONSTRAINT ck_warehouse_package_line_qty_positive CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{1,4})?$' AND qty ~ '[1-9]'),
    CONSTRAINT ck_warehouse_package_line_qty_canonical CHECK (qty ~ '^(0|[1-9][0-9]*)(\.[0-9]{0,3}[1-9])?$')
)""",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    for statement in DDL:
        op.execute(statement)
    schema = bind.execute(sa.text("SELECT quote_ident(current_schema())")).scalar_one()
    # Pinned search_path: the books' schema, then pg_temp last, so a session's temporary table can never stand in
    # for a warehouse table (PostgreSQL searches pg_temp first unless it is named).
    path = f"SET search_path = {schema}, pg_temp"
    op.execute(f"CREATE FUNCTION erpclaw_warehouse_refuse() RETURNS trigger LANGUAGE plpgsql {path} AS $$ "
               "BEGIN RAISE EXCEPTION '%: % refused', TG_TABLE_NAME, TG_OP; END $$")

    def trigger(name, timing, table, level="ROW"):
        op.execute(f"CREATE TRIGGER {name} {timing} ON {schema}.{table} FOR EACH {level} "
                   f"EXECUTE FUNCTION {schema}.erpclaw_warehouse_refuse()")

    trigger("warehouse_pick_no_change", f"BEFORE DELETE OR UPDATE OF {PICK_COLUMNS}", "warehouse_pick")
    trigger("warehouse_pick_line_no_change", f"BEFORE DELETE OR UPDATE OF {PICK_LINE_COLUMNS}",
            "warehouse_pick_line")
    trigger("warehouse_package_no_change", f"BEFORE DELETE OR UPDATE OF {PACKAGE_COLUMNS}", "warehouse_package")
    trigger("warehouse_package_line_no_change", "BEFORE UPDATE OR DELETE", "warehouse_package_line")
    for table in creates:  # TRUNCATE fires no row triggers
        trigger(f"{table}_no_truncate", "BEFORE TRUNCATE", table, level="STATEMENT")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
