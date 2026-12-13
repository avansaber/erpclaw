"""the receivable-source backstop admits the exchange revaluation

Revision ID: sales_0018
Revises: sales_0017
Data class: schema

The receivable-source backstop (core 0019, widened by sales_0005) allows only
the voucher types it names. An exchange revaluation posts home-currency lines
on the receivable with the customer, dated the period's last day, and their
mirror the next day, so its two voucher types are admitted beside the sales
ones. The function is stated here, in this branch, because new books install
the currency branch before this one: a later statement of the same function
would drop types an earlier branch added.
No downgrade: it holds books.
"""
from alembic import op

revision = 'sales_0018'
down_revision = 'sales_0017'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_receivable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
        "AND a.account_type = 'receivable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
        "AND (p.voucher_type IN ('sales_invoice', 'sales_payment', 'sales_payment:reversal', 'sales_credit_note', "
        "'sales_invoice:reversal', 'sales_discount', 'sales_write_off', 'sales_refund', "
        "'currency_revaluation', 'currency_revaluation_reversal') OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'receivable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
