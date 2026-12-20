"""Keep time billed through Sales with a link to its current billing."""
from alembic import op
import sqlalchemy as sa

revision = "proj_0002_billing"
down_revision = "proj_0001_projects"
branch_labels = None
depends_on = None
creates = ("proj_billing",)


def upgrade():
    op.execute("""CREATE TABLE proj_billing (
        id VARCHAR(36) PRIMARY KEY, company_id VARCHAR(36) NOT NULL REFERENCES company(id),
        number VARCHAR(40) NOT NULL, project_id VARCHAR(36) NOT NULL,
        invoice_id VARCHAR(36) NOT NULL, invoice_number VARCHAR(40) NOT NULL,
        posting_date DATE NOT NULL, total VARCHAR(40) NOT NULL, hours TEXT NOT NULL,
        operation_key VARCHAR(64) NOT NULL,
        UNIQUE (company_id, number), UNIQUE (company_id, invoice_id),
        UNIQUE (company_id, operation_key), UNIQUE (company_id, project_id, id),
        FOREIGN KEY (company_id, project_id) REFERENCES proj_project(company_id, id))""")
    op.add_column("proj_time", sa.Column("billing_id", sa.String(36)))
    op.create_foreign_key("fk_proj_time_billing", "proj_time", "proj_billing",
                          ["company_id", "project_id", "billing_id"], ["company_id", "project_id", "id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM proj_billing LIMIT 1")).first() is not None:
        raise RuntimeError("a project billing is in the books; this downgrade would lose it")
    op.drop_constraint("fk_proj_time_billing", "proj_time", type_="foreignkey")
    op.drop_column("proj_time", "billing_id")
    op.drop_table("proj_billing")
