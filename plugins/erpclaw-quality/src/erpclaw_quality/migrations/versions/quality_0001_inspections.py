"""Store inspection templates, pinned inspections and their ordered checks."""
from alembic import op
import sqlalchemy as sa

revision = "quality_0001_inspections"
down_revision = None
branch_labels = ("quality",)
depends_on = None
creates = ("quality_template", "quality_template_line", "quality_inspection", "quality_inspection_line")


DDL = (
    """CREATE TABLE quality_template (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    name VARCHAR(160) NOT NULL,
    name_key TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    UNIQUE (company_id, item_id, id),
    FOREIGN KEY (company_id) REFERENCES company (id)
)""",
    """CREATE INDEX ix_quality_template_item ON quality_template (company_id, item_id, created_at)""",
    """CREATE TABLE quality_template_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    template_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL,
    check_text VARCHAR(200) NOT NULL,
    specification TEXT NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (company_id, template_id) REFERENCES quality_template (company_id, id),
    UNIQUE (company_id, template_id, line_no),
    CONSTRAINT ck_quality_template_line_number CHECK (line_no > 0)
)""",
    """CREATE TABLE quality_inspection (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    number VARCHAR(40) NOT NULL,
    recorded_date DATE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    item_id VARCHAR(36) NOT NULL,
    item VARCHAR(200) NOT NULL,
    warehouse_id VARCHAR(36),
    warehouse VARCHAR(140),
    link_kind VARCHAR(20) NOT NULL,
    target_id VARCHAR(36) NOT NULL,
    target_number VARCHAR(200) NOT NULL,
    source_line_id VARCHAR(36),
    source_line_no INTEGER,
    pin_kind VARCHAR(6),
    pin_id VARCHAR(36),
    pin_number VARCHAR(200),
    template_id VARCHAR(36),
    state VARCHAR(20) NOT NULL,
    verdict VARCHAR(6),
    note TEXT,
    verdict_actor VARCHAR(200),
    PRIMARY KEY (id),
    UNIQUE (company_id, id),
    UNIQUE (company_id, number),
    FOREIGN KEY (company_id, item_id, template_id) REFERENCES quality_template (company_id, item_id, id),
    CONSTRAINT ck_quality_inspection_link_kind
        CHECK (link_kind IN ('purchase_receipt', 'stock_receipt', 'lot', 'serial', 'work_order')),
    CONSTRAINT ck_quality_inspection_line_pin CHECK (
        (link_kind IN ('purchase_receipt', 'stock_receipt', 'work_order')
         AND source_line_id IS NOT NULL AND source_line_no IS NOT NULL AND source_line_no > 0)
        OR (link_kind IN ('lot', 'serial') AND source_line_id IS NULL AND source_line_no IS NULL)),
    CONSTRAINT ck_quality_inspection_tracking_pin CHECK (
        (link_kind IN ('purchase_receipt', 'stock_receipt')
         AND pin_kind IS NULL AND pin_id IS NULL AND pin_number IS NULL)
        OR (link_kind IN ('lot', 'serial', 'work_order') AND pin_kind IS NOT NULL
            AND pin_kind IN ('lot', 'serial') AND pin_id IS NOT NULL AND pin_number IS NOT NULL
            AND warehouse_id IS NOT NULL AND warehouse IS NOT NULL
            AND (link_kind = 'work_order' OR (pin_kind = link_kind AND pin_id = target_id
                 AND pin_number = target_number)))),
    CONSTRAINT ck_quality_inspection_verdict CHECK (
        (state = 'awaiting verdict' AND verdict IS NULL AND note IS NULL AND verdict_actor IS NULL)
        OR (state = 'verdict recorded' AND verdict_actor IS NOT NULL AND verdict IS NOT NULL
            AND (verdict = 'accept' OR (verdict = 'reject' AND note IS NOT NULL AND note <> '')))),
    FOREIGN KEY (company_id) REFERENCES company (id)
)""",
    """CREATE INDEX ix_quality_inspection_newest ON quality_inspection (company_id, created_at)""",
    """CREATE TABLE quality_inspection_line (
    id VARCHAR(36) NOT NULL,
    company_id VARCHAR(36) NOT NULL,
    inspection_id VARCHAR(36) NOT NULL,
    line_no INTEGER NOT NULL,
    check_text VARCHAR(200) NOT NULL,
    specification TEXT NOT NULL,
    result VARCHAR(4) NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY (company_id, inspection_id) REFERENCES quality_inspection (company_id, id),
    UNIQUE (company_id, inspection_id, line_no),
    CONSTRAINT ck_quality_inspection_line_number CHECK (line_no > 0),
    CONSTRAINT ck_quality_inspection_line_result CHECK (result IN ('pass', 'fail'))
)""",
)


def upgrade():
    for ddl in DDL:
        op.execute(ddl)


def downgrade():
    conn = op.get_bind()
    for name in ("quality_inspection", "quality_template"):
        if conn.execute(sa.text(f"SELECT 1 FROM {name} LIMIT 1")).first() is not None:
            raise RuntimeError("This downgrade would lose quality inspection or template data.")
    for name in reversed(creates):
        op.drop_table(name)
