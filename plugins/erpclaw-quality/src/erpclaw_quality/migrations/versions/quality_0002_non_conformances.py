"""Store non-conformances, their actions and the ordered resolutions."""
from alembic import op
import sqlalchemy as sa

revision = "quality_0002_non_conformances"
down_revision = "quality_0001_inspections"
branch_labels = None
depends_on = None
creates = ("quality_non_conformance", "quality_action", "quality_resolution")

DDL = (
    """CREATE TABLE quality_non_conformance (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    company_id VARCHAR(36) NOT NULL REFERENCES company (id),
    number VARCHAR(40) NOT NULL,
    subject VARCHAR(200) NOT NULL,
    details TEXT NOT NULL,
    status VARCHAR(10) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    closed_by VARCHAR(200),
    closed_date DATE,
    inspection_id VARCHAR(36),
    link_kind VARCHAR(20) NOT NULL,
    target_id VARCHAR(36) NOT NULL,
    target_number VARCHAR(200) NOT NULL,
    source_line_id VARCHAR(36),
    source_line_no INTEGER,
    item_id VARCHAR(36) NOT NULL,
    item VARCHAR(200) NOT NULL,
    warehouse_id VARCHAR(36),
    warehouse VARCHAR(140),
    lot_id VARCHAR(36),
    lot VARCHAR(200),
    serial_id VARCHAR(36),
    serial VARCHAR(200),
    raised_state VARCHAR(200),
    UNIQUE (company_id, id),
    UNIQUE (company_id, number),
    FOREIGN KEY (company_id, inspection_id) REFERENCES quality_inspection (company_id, id),
    CONSTRAINT ck_quality_nc_link_kind
        CHECK (link_kind IN ('purchase_receipt', 'stock_receipt', 'lot', 'serial', 'work_order', 'delivery')),
    CONSTRAINT ck_quality_nc_closure CHECK (
        (status = 'open' AND closed_by IS NULL AND closed_date IS NULL)
        OR (status IN ('resolved', 'cancelled') AND closed_by IS NOT NULL AND closed_date IS NOT NULL)),
    CONSTRAINT ck_quality_nc_pin CHECK (
        (source_line_id IS NULL) = (source_line_no IS NULL) AND (source_line_no IS NULL OR source_line_no > 0)
        AND (lot_id IS NULL) = (lot IS NULL) AND (serial_id IS NULL) = (serial IS NULL)
        AND (link_kind = 'work_order' OR source_line_id IS NOT NULL OR lot_id IS NOT NULL OR serial_id IS NOT NULL))
)""",
    """CREATE INDEX ix_quality_nc_newest ON quality_non_conformance (company_id, created_at)""",
    """CREATE UNIQUE INDEX uq_quality_nc_open_pin ON quality_non_conformance
    (company_id, link_kind, target_id, source_line_id, lot_id, serial_id)
    NULLS NOT DISTINCT WHERE status = 'open'""",
    """CREATE TABLE quality_action (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    non_conformance_id VARCHAR(36) NOT NULL,
    kind VARCHAR(10) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    UNIQUE (company_id, id),
    UNIQUE (company_id, number),
    FOREIGN KEY (company_id, non_conformance_id) REFERENCES quality_non_conformance (company_id, id),
    CONSTRAINT ck_quality_action_kind CHECK (kind IN ('corrective', 'preventive'))
)""",
    """CREATE INDEX ix_quality_action_parent ON quality_action (company_id, non_conformance_id, created_at)""",
    """CREATE TABLE quality_resolution (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    company_id VARCHAR(36) NOT NULL,
    action_id VARCHAR(36) NOT NULL,
    position INTEGER NOT NULL,
    problem TEXT NOT NULL,
    who VARCHAR(200) NOT NULL,
    due_date DATE NOT NULL,
    status VARCHAR(8) NOT NULL,
    resolution TEXT,
    completed_date DATE,
    FOREIGN KEY (company_id, action_id) REFERENCES quality_action (company_id, id),
    UNIQUE (company_id, action_id, position),
    CONSTRAINT ck_quality_resolution_position CHECK (position > 0),
    CONSTRAINT ck_quality_resolution_completion CHECK (
        (status = 'open' AND resolution IS NULL AND completed_date IS NULL)
        OR (status = 'complete' AND resolution IS NOT NULL AND completed_date IS NOT NULL))
)""",
)


def upgrade():
    for ddl in DDL:
        op.execute(ddl)


def downgrade():
    conn = op.get_bind()
    for name in creates:
        if conn.execute(sa.text(f"SELECT 1 FROM {name} LIMIT 1")).first() is not None:
            raise RuntimeError("This downgrade would lose quality non-conformance or action data.")
    for name in reversed(creates):
        op.drop_table(name)
