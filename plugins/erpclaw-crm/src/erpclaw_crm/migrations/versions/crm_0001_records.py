"""Create CRM's leads, contacts, opportunities and activities."""
from alembic import op
from sqlalchemy import text

from erpclaw_core.db import scale_check, sign_check

revision = "crm_0001_records"
down_revision = None
branch_labels = ("crm",)
depends_on = None
creates = ("crm_lead", "crm_contact", "crm_opportunity", "crm_activity")

DDL = (
    """CREATE TABLE crm_lead (
        id VARCHAR(36) NOT NULL,
        company_id VARCHAR(36) NOT NULL,
        number VARCHAR(30) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        name VARCHAR(200) NOT NULL,
        name_key VARCHAR NOT NULL,
        email VARCHAR(200),
        phone VARCHAR(80),
        city VARCHAR(100),
        note VARCHAR(500),
        company VARCHAR(200),
        status VARCHAR(9) NOT NULL,
        created_on DATE NOT NULL,
        closed_on DATE,
        customer_id VARCHAR(36),
        PRIMARY KEY (id),
        CONSTRAINT uq_crm_lead_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_crm_lead_number UNIQUE (company_id, number),
        FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
        CONSTRAINT ck_crm_lead_status CHECK (status IN ('open', 'converted', 'lost')),
        CONSTRAINT ck_crm_lead_closed_on CHECK ((status = 'open') = (closed_on IS NULL)),
        CONSTRAINT ck_crm_lead_customer CHECK ((status = 'converted') = (customer_id IS NOT NULL)),
        FOREIGN KEY(company_id) REFERENCES company (id)
    )""",
    """CREATE TABLE crm_contact (
        id VARCHAR(36) NOT NULL,
        company_id VARCHAR(36) NOT NULL,
        number VARCHAR(30) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        name VARCHAR(200) NOT NULL,
        name_key VARCHAR NOT NULL,
        email VARCHAR(200),
        phone VARCHAR(80),
        city VARCHAR(100),
        note VARCHAR(500),
        lead_id VARCHAR(36),
        customer_id VARCHAR(36),
        PRIMARY KEY (id),
        CONSTRAINT uq_crm_contact_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_crm_contact_number UNIQUE (company_id, number),
        FOREIGN KEY(company_id, lead_id) REFERENCES crm_lead (company_id, id),
        FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
        CONSTRAINT ck_crm_contact_link CHECK (num_nonnulls(lead_id, customer_id) <= 1),
        FOREIGN KEY(company_id) REFERENCES company (id)
    )""",
    f"""CREATE TABLE crm_opportunity (
        id VARCHAR(36) NOT NULL,
        company_id VARCHAR(36) NOT NULL,
        number VARCHAR(30) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        title VARCHAR(200) NOT NULL,
        stage VARCHAR(11) NOT NULL,
        currency VARCHAR(3) NOT NULL,
        expected_amount VARCHAR(40) NOT NULL,
        expected_closing_date DATE,
        created_on DATE NOT NULL,
        lead_id VARCHAR(36),
        customer_id VARCHAR(36),
        contact_id VARCHAR(36),
        latest_estimate_id VARCHAR(36),
        latest_estimate_number VARCHAR(30),
        PRIMARY KEY (id),
        CONSTRAINT uq_crm_opportunity_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_crm_opportunity_number UNIQUE (company_id, number),
        FOREIGN KEY(company_id, lead_id) REFERENCES crm_lead (company_id, id),
        FOREIGN KEY(company_id, customer_id) REFERENCES party (company_id, id),
        FOREIGN KEY(company_id, contact_id) REFERENCES crm_contact (company_id, id),
        CONSTRAINT ck_crm_opportunity_stage CHECK (stage IN ('new', 'qualified', 'proposal', 'negotiation', 'won', 'lost')),
        CONSTRAINT ck_crm_opportunity_amount_scale CHECK ({scale_check("expected_amount", "currency")}),
        CONSTRAINT ck_crm_opportunity_amount_sign CHECK ({sign_check("expected_amount", "not_negative")}),
        CONSTRAINT ck_crm_opportunity_party CHECK (lead_id IS NOT NULL OR customer_id IS NOT NULL),
        CONSTRAINT ck_crm_opportunity_estimate CHECK ((latest_estimate_id IS NULL) = (latest_estimate_number IS NULL)),
        FOREIGN KEY(company_id) REFERENCES company (id),
        FOREIGN KEY(currency) REFERENCES currency (code)
    )""",
    """CREATE TABLE crm_activity (
        id VARCHAR(36) NOT NULL,
        company_id VARCHAR(36) NOT NULL,
        number VARCHAR(30) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        subject VARCHAR(200) NOT NULL,
        kind VARCHAR(7) NOT NULL,
        status VARCHAR(4) NOT NULL,
        due_date DATE,
        note VARCHAR(500),
        recorded_on DATE NOT NULL,
        done_on DATE,
        lead_id VARCHAR(36),
        opportunity_id VARCHAR(36),
        contact_id VARCHAR(36),
        PRIMARY KEY (id),
        CONSTRAINT uq_crm_activity_company_id UNIQUE (company_id, id),
        CONSTRAINT uq_crm_activity_number UNIQUE (company_id, number),
        FOREIGN KEY(company_id, lead_id) REFERENCES crm_lead (company_id, id),
        FOREIGN KEY(company_id, opportunity_id) REFERENCES crm_opportunity (company_id, id),
        FOREIGN KEY(company_id, contact_id) REFERENCES crm_contact (company_id, id),
        CONSTRAINT ck_crm_activity_kind CHECK (kind IN ('call', 'meeting', 'email', 'task')),
        CONSTRAINT ck_crm_activity_status CHECK (status IN ('open', 'done')),
        CONSTRAINT ck_crm_activity_done_on CHECK ((status = 'done') = (done_on IS NOT NULL)),
        CONSTRAINT ck_crm_activity_link CHECK (num_nonnulls(lead_id, opportunity_id, contact_id) = 1),
        FOREIGN KEY(company_id) REFERENCES company (id)
    )""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)


def downgrade():
    conn = op.get_bind()
    conn.exec_driver_sql(f"LOCK TABLE {', '.join(creates)} IN ACCESS EXCLUSIVE MODE")
    for table in creates:
        if conn.execute(text(f"SELECT 1 FROM {table} LIMIT 1")).first() is not None:
            raise RuntimeError("CRM records are in the books; this downgrade would lose them")
    for table in reversed(creates):
        op.drop_table(table)
