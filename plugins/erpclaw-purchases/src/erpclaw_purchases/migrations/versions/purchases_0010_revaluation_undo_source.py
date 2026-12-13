"""the payable-source backstop admits the revaluation's reversal under its new name

Revision ID: purchases_0010
Revises: purchases_0009
Data class: schema

The exchange revaluation's reversal is renamed from currency_revaluation_reversal
(29 characters) to currency_revaluation_undo (25): a voucher type leaves room in
the ledger's 40 characters for the longest reversal suffix the ledger reserves,
":fx_reversal". The payable-source backstop, last stated in purchases_0007, is
stated again with the new name in place of the old one, every other type and the
opening rule kept as they were. No book holds the old name: no release posted it.
No downgrade: it holds books.
"""
from alembic import op

revision = 'purchases_0010'
down_revision = 'purchases_0009'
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
        "'supplier_credit', 'currency_revaluation', 'currency_revaluation_undo') "
        "OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'payable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
