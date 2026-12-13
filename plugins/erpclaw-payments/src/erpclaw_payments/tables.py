"""Tables owned by the payments plugin (prefix pay_). Only this plugin writes them.

Created by the plugin's own migration branch (`migrations/versions/`), to the
core books rules: every reference to a company-owned row is a composite key
with `company_id`. A setting names the clearing account of one provider and
its payout account; a link is one approved link operation for one invoice (closed
when its own card switched it off at the provider); the
provider state holds the poll's cursors and the last complete read; a finding
is one staged provider event (a payment, refund, dispute or payout, or a
posted payout that failed, to reverse) waiting for its card; once posted it names its document, and it reads
undone once the owner undid that document. Link money is plain text with a decimal check, never a money
column, since making a link posts nothing; finding money is at the currency's
scale, since its card posts.
"""
from sqlalchemy import (Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index,
                        String, Table, Text, UniqueConstraint, text)

from erpclaw_core.db import MoneyText, Runtime, metadata, scale_check, sign_check

from . import tables as _self  # the tables through the module, for the update helpers below

PROVIDERS = "provider in ('stripe','paypal')"
LINK_STATES = "state in ('unknown','made','paid','off','failed','closed')"
FINDING_KINDS = "kind in ('paid','refund','dispute_opened','dispute_lost','payout','payout_failed')"
FINDING_STATES = "state in ('staged','posted','closed','undone')"
LINK_LIVE = "state in ('unknown','made')"


def _provider(table: str) -> CheckConstraint:
    return CheckConstraint(PROVIDERS, name=f"ck_{table}_provider")


setting = Table(
    "pay_setting", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", String(10), nullable=False),
    Column("clearing_account_id", String(36), nullable=False),
    Column("payout_account_id", String(36), nullable=True),
    Column("sandbox", Boolean, nullable=False, server_default=text("false")),
    Column("set_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "clearing_account_id"], ["account.company_id", "account.id"],
                         name="fk_pay_setting_clearing_account"),
    ForeignKeyConstraint(["company_id", "payout_account_id"], ["account.company_id", "account.id"],
                         name="fk_pay_setting_payout_account"),
    UniqueConstraint("company_id", "id", name="uq_pay_setting_company_id"),
    UniqueConstraint("company_id", "provider", name="uq_pay_setting_provider"),
    _provider("pay_setting"),
)

link = Table(
    "pay_link", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", String(10), nullable=False),
    Column("invoice_number", String(40), nullable=False),
    Column("customer_id", String(36), nullable=False),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", String(40), nullable=False),
    Column("idempotency_key", String(80), nullable=False),
    Column("provider_link_id", String(200), nullable=True),
    Column("url", String(2048), nullable=True),
    Column("state", String(8), nullable=False),
    Column("off_confirmed", Boolean, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("changed_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["company_id", "customer_id"], ["party.company_id", "party.id"],
                         name="fk_pay_link_customer"),
    UniqueConstraint("company_id", "id", name="uq_pay_link_company_id"),
    UniqueConstraint("idempotency_key", name="uq_pay_link_idempotency_key"),
    UniqueConstraint("company_id", "provider", "provider_link_id", name="uq_pay_link_provider_link"),
    Index("uq_pay_link_live_invoice", "company_id", "invoice_number", unique=True,
          postgresql_where=text(LINK_LIVE)),
    _provider("pay_link"),
    CheckConstraint(LINK_STATES, name="ck_pay_link_state"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_pay_link_amount_scale"),
    CheckConstraint(sign_check("amount", "positive"), name="ck_pay_link_amount_sign"),
    CheckConstraint("(url IS NULL OR url LIKE 'https://%')", name="ck_pay_link_url_https"),
    CheckConstraint("(state = 'off' AND off_confirmed IS NOT NULL) OR "
                    "(state <> 'off' AND off_confirmed IS NULL)", name="ck_pay_link_off_confirmed"),
)

provider_state = Table(
    "pay_provider_state", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", String(10), nullable=False),
    Column("resource", String(30), nullable=False),
    Column("cursor", String(200), nullable=True),
    Column("complete_at", DateTime(timezone=True), nullable=True),
    Column("balance_json", Text, nullable=True),
    UniqueConstraint("company_id", "id", name="uq_pay_provider_state_company_id"),
    UniqueConstraint("company_id", "provider", "resource", name="uq_pay_provider_state_resource"),
    _provider("pay_provider_state"),
)

finding = Table(
    "pay_finding", metadata,
    Column("id", String(36), primary_key=True),
    Column("company_id", String(36), ForeignKey("company.id"), nullable=False),
    Column("provider", String(10), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("object_id", String(200), nullable=False),
    Column("charge_id", String(200), nullable=True),
    Column("link_id", String(36), nullable=True),
    Column("invoice_number", String(40), nullable=True),
    Column("currency", String(3), ForeignKey("currency.code"), nullable=False),
    Column("amount", MoneyText, nullable=False),
    Column("fee", MoneyText, nullable=True),
    Column("occurred_on", Date, nullable=False),
    Column("arrival_on", Date, nullable=True),
    Column("state", String(8), nullable=False),
    Column("posted_ref", String(60), nullable=True),
    Column("staged_at", DateTime(timezone=True), nullable=False),
    Column("posted_at", DateTime(timezone=True), nullable=True),
    ForeignKeyConstraint(["company_id", "link_id"], ["pay_link.company_id", "pay_link.id"],
                         name="fk_pay_finding_link"),
    UniqueConstraint("company_id", "id", name="uq_pay_finding_company_id"),
    UniqueConstraint("company_id", "provider", "object_id", name="uq_pay_finding_object"),
    _provider("pay_finding"),
    CheckConstraint(FINDING_KINDS, name="ck_pay_finding_kind"),
    CheckConstraint(FINDING_STATES, name="ck_pay_finding_state"),
    CheckConstraint(scale_check("amount", "currency"), name="ck_pay_finding_amount_scale"),
    CheckConstraint(scale_check("fee", "currency"), name="ck_pay_finding_fee_scale"),
)

setting.info["owner"] = "payments"
setting.info["runtime"] = Runtime(insert=True, update=("clearing_account_id", "payout_account_id", "sandbox",
                                                      "set_at"))
link.info["owner"] = "payments"
link.info["runtime"] = Runtime(insert=True, update=("provider_link_id", "url", "state", "off_confirmed",
                                                   "changed_at"))
provider_state.info["owner"] = "payments"
provider_state.info["runtime"] = Runtime(insert=True, update=("cursor", "complete_at", "balance_json"))
finding.info["owner"] = "payments"
finding.info["runtime"] = Runtime(insert=True, update=("kind", "amount", "fee", "arrival_on", "state", "posted_ref",
                                                      "posted_at", "link_id", "invoice_number"))


def set_setting(conn, row_id, clearing_account_id, payout_account_id, sandbox, set_at):
    """The setting's accounts and test switch, as the runtime may change them."""
    conn.execute(_self.setting.update().where(_self.setting.c.id == row_id).values(
        clearing_account_id=clearing_account_id, payout_account_id=payout_account_id,
        sandbox=sandbox, set_at=set_at))


def set_link(conn, row_id, provider_link_id, url, state, off_confirmed, changed_at):
    """The link's provider answer and state, as the runtime may change them."""
    conn.execute(_self.link.update().where(_self.link.c.id == row_id).values(
        provider_link_id=provider_link_id, url=url, state=state, off_confirmed=off_confirmed,
        changed_at=changed_at))


def set_provider_state(conn, row_id, cursor, complete_at, balance_json):
    """The poll's cursor and last complete read, as the runtime may change them."""
    conn.execute(_self.provider_state.update().where(_self.provider_state.c.id == row_id).values(
        cursor=cursor, complete_at=complete_at, balance_json=balance_json))


def set_finding(conn, row_id, kind, amount, fee, arrival_on, state, posted_ref, posted_at, link_id,
                invoice_number):
    """The finding's kind, amounts and posting, as the runtime may change them."""
    conn.execute(_self.finding.update().where(_self.finding.c.id == row_id).values(
        kind=kind, amount=amount, fee=fee, arrival_on=arrival_on, state=state, posted_ref=posted_ref,
        posted_at=posted_at, link_id=link_id, invoice_number=invoice_number))
