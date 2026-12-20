"""Create projects, tasks and time entries."""
from alembic import op
import sqlalchemy as sa

revision = "proj_0001_projects"
down_revision = None
branch_labels = ("projects",)
depends_on = None
creates = ("proj_project", "proj_task", "proj_time")

DDL = (
    """CREATE TABLE proj_project (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, name VARCHAR(40) NOT NULL, name_key TEXT NOT NULL,
        tag_value_id VARCHAR(36) NOT NULL, customer_id VARCHAR(36), income_account_id VARCHAR(36),
        bill_rate VARCHAR(40) NOT NULL, cost_rate VARCHAR(40) NOT NULL,
        status VARCHAR(12) NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        closed_on DATE, closed_by TEXT,
        UNIQUE (company_id, id), UNIQUE (company_id, number), UNIQUE (company_id, name_key),
        UNIQUE (company_id, tag_value_id),
        FOREIGN KEY (company_id, tag_value_id) REFERENCES dimension_value(company_id, id),
        FOREIGN KEY (company_id, customer_id) REFERENCES party(company_id, id),
        FOREIGN KEY (company_id, income_account_id) REFERENCES account(company_id, id),
        CONSTRAINT ck_proj_project_status CHECK (status IN ('open', 'closed')))""",
    """CREATE TABLE proj_task (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        project_id VARCHAR(36) NOT NULL, name VARCHAR(100) NOT NULL, name_key TEXT NOT NULL,
        UNIQUE (company_id, project_id, id), UNIQUE (company_id, project_id, name_key),
        FOREIGN KEY (company_id, project_id) REFERENCES proj_project(company_id, id))""",
    r"""CREATE TABLE proj_time (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, project_id VARCHAR(36) NOT NULL, task_id VARCHAR(36), date DATE NOT NULL,
        hours VARCHAR(500) NOT NULL, bill_rate VARCHAR(40) NOT NULL, cost_rate VARCHAR(40) NOT NULL,
        billable BOOLEAN NOT NULL, note VARCHAR(500), state VARCHAR(12) NOT NULL,
        cancelled_on DATE, cancelled_by TEXT,
        UNIQUE (company_id, id), UNIQUE (company_id, number),
        FOREIGN KEY (company_id, project_id) REFERENCES proj_project(company_id, id),
        FOREIGN KEY (company_id, project_id, task_id) REFERENCES proj_task(company_id, project_id, id),
        CONSTRAINT ck_proj_time_hours CHECK (
            hours ~ '^(0|[1-9][0-9]*)(\.[0-9]+)?$' AND hours::numeric > 0 AND hours::numeric <= 24),
        CONSTRAINT ck_proj_time_state CHECK (state IN ('recorded', 'cancelled')))""",
)


def upgrade():
    for statement in DDL:
        op.execute(statement)
    op.create_index("ix_proj_time_project_date", "proj_time", ["company_id", "project_id", "date"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM proj_project LIMIT 1")).first() is not None:
        raise RuntimeError("a project is in the books; this downgrade would lose it")
    for table in reversed(creates):
        op.drop_table(table)
