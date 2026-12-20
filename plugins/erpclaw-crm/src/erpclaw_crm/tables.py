"""Company-scoped records owned by CRM."""
from sqlalchemy import (
    CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, String, Table, UniqueConstraint,
)

from erpclaw_core.db import APPEND, MoneyText, Runtime, metadata, scale_check, sign_check


def _record(name):
    return (
        Column("id", String(36), primary_key=True),
        Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
        Column("number", String(30), nullable=False),
        Column("created_at", DateTime(timezone=True), nullable=False),
        UniqueConstraint("company_id", "id", name=f"uq_{name}_company_id"),
        UniqueConstraint("company_id", "number", name=f"uq_{name}_number"),
    )


def _link(column, table):
    return ForeignKeyConstraint(["company_id", column], [f"{table}.company_id", f"{table}.id"])


def _person_fields():
    return (
        Column("name", String(200), nullable=False),
        Column("name_key", String, nullable=False),
        Column("email", String(200)),
        Column("phone", String(80)),
        Column("city", String(100)),
        Column("note", String(500)),
    )


lead = Table(
    "crm_lead", metadata, *_record("crm_lead"), *_person_fields(),
    Column("company", String(200)),
    Column("status", String(9), nullable=False),
    Column("created_on", Date, nullable=False),
    Column("closed_on", Date),
    Column("customer_id", String(36)),
    _link("customer_id", "party"),
    CheckConstraint("status IN ('open', 'converted', 'lost')", name="ck_crm_lead_status"),
    CheckConstraint("(status = 'open') = (closed_on IS NULL)", name="ck_crm_lead_closed_on"),
    CheckConstraint("(status = 'converted') = (customer_id IS NOT NULL)", name="ck_crm_lead_customer"),
    info={"owner": "crm", "runtime": Runtime(insert=True, update=("status", "note", "closed_on", "customer_id"))},
)

contact = Table(
    "crm_contact", metadata, *_record("crm_contact"), *_person_fields(),
    Column("lead_id", String(36)),
    Column("customer_id", String(36)),
    _link("lead_id", "crm_lead"),
    _link("customer_id", "party"),
    CheckConstraint("num_nonnulls(lead_id, customer_id) <= 1", name="ck_crm_contact_link"),
    info={"owner": "crm", "runtime": APPEND},
)

opportunity = Table(
    "crm_opportunity", metadata, *_record("crm_opportunity"),
    Column("title", String(200), nullable=False),
    Column("stage", String(11), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("expected_amount", MoneyText, nullable=False),
    Column("expected_closing_date", Date),
    Column("created_on", Date, nullable=False),
    Column("lead_id", String(36)),
    Column("customer_id", String(36)),
    Column("contact_id", String(36)),
    Column("latest_estimate_id", String(36)),
    Column("latest_estimate_number", String(30)),
    _link("lead_id", "crm_lead"),
    _link("customer_id", "party"),
    _link("contact_id", "crm_contact"),
    CheckConstraint("stage IN ('new', 'qualified', 'proposal', 'negotiation', 'won', 'lost')",
                    name="ck_crm_opportunity_stage"),
    CheckConstraint(scale_check("expected_amount", "currency"), name="ck_crm_opportunity_amount_scale"),
    CheckConstraint(sign_check("expected_amount", "not_negative"), name="ck_crm_opportunity_amount_sign"),
    CheckConstraint("lead_id IS NOT NULL OR customer_id IS NOT NULL", name="ck_crm_opportunity_party"),
    CheckConstraint("(latest_estimate_id IS NULL) = (latest_estimate_number IS NULL)",
                    name="ck_crm_opportunity_estimate"),
    info={"owner": "crm", "runtime": Runtime(
        insert=True, update=("stage", "expected_amount", "expected_closing_date", "latest_estimate_id",
                             "latest_estimate_number"))},
)

activity = Table(
    "crm_activity", metadata, *_record("crm_activity"),
    Column("subject", String(200), nullable=False),
    Column("kind", String(7), nullable=False),
    Column("status", String(4), nullable=False),
    Column("due_date", Date),
    Column("note", String(500)),
    Column("recorded_on", Date, nullable=False),
    Column("done_on", Date),
    Column("lead_id", String(36)),
    Column("opportunity_id", String(36)),
    Column("contact_id", String(36)),
    _link("lead_id", "crm_lead"),
    _link("opportunity_id", "crm_opportunity"),
    _link("contact_id", "crm_contact"),
    CheckConstraint("kind IN ('call', 'meeting', 'email', 'task')", name="ck_crm_activity_kind"),
    CheckConstraint("status IN ('open', 'done')", name="ck_crm_activity_status"),
    CheckConstraint("(status = 'done') = (done_on IS NOT NULL)", name="ck_crm_activity_done_on"),
    CheckConstraint("num_nonnulls(lead_id, opportunity_id, contact_id) = 1", name="ck_crm_activity_link"),
    info={"owner": "crm", "runtime": Runtime(insert=True, update=("status", "done_on"))},
)
