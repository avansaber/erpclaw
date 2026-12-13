"""the receivable-source backstop admits the revaluation's reversal under its new name

Revision ID: sales_0022
Revises: sales_0021
Data class: schema

The exchange revaluation's reversal is renamed from currency_revaluation_reversal
(29 characters) to currency_revaluation_undo (25): a voucher type leaves room in
the ledger's 40 characters for the longest reversal suffix the ledger reserves,
":fx_reversal". The receivable-source backstop, last stated in sales_0020, is
stated again with the new name in place of the old one, every other type and the
opening rule kept as they were. No book holds the old name: no release posted it.
No downgrade: it holds books.
"""
from alembic import op

revision = 'sales_0022'
down_revision = 'sales_0021'
branch_labels = None
depends_on = None
creates = ()

# As sales_0020 wrote it, with the revaluation's reversal under its new name.
RECEIVABLE_SOURCE = (
    "CREATE OR REPLACE FUNCTION erpclaw_receivable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
    "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
    "AND a.account_type = 'receivable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
    "AND (p.voucher_type IN ('sales_invoice', 'sales_payment', 'sales_payment:reversal', 'sales_credit_note', "
    "'sales_invoice:reversal', 'sales_discount', 'sales_write_off', 'sales_refund', "
    "'currency_revaluation', 'currency_revaluation_undo', "
    "'sales_credit_note:reversal', 'sales_discount:reversal', 'sales_write_off:reversal', "
    "'sales_refund:reversal') OR (p.voucher_type = 'opening' "
    "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
    "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
    "AND a.status = 'consumed')))) THEN "
    "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'receivable_source_not_allowed'; "
    "END IF; RETURN NEW; END $$")


def upgrade() -> None:
    op.execute(RECEIVABLE_SOURCE)


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
