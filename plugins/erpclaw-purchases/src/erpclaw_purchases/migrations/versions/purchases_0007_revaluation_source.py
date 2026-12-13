"""the payable-source backstop admits the exchange revaluation

Revision ID: purchases_0007
Revises: purchases_0006
Data class: schema

The payable-source backstop (core 0015, widened by core 0027 and 0034 and by
purchases_0005) allows only the voucher types it names. An exchange
revaluation posts home-currency lines on the payable with the supplier, dated
the period's last day, and their mirror the next day, so its two voucher types
are admitted beside the others. The function is stated here, in this branch,
because new books install the currency branch before this one: a later
statement of the same function would drop types an earlier branch added.
No downgrade: it holds books.
"""
from alembic import op

revision = 'purchases_0007'
down_revision = 'purchases_0006'
branch_labels = None
depends_on = None
creates = ()


def upgrade() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_payable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
        "AND a.account_type = 'payable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
        "AND (p.voucher_type IN ('stock_goods_received', 'stock_goods_received:reversal', "
        "'supplier_payment', 'supplier_payment:reversal', 'supplier_bill', 'supplier_bill:reversal', "
        "'supplier_credit', 'currency_revaluation', 'currency_revaluation_reversal') "
        "OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'payable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
