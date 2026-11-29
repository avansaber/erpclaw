"""Supplier bill source: a bill may change what a supplier is owed.

Revision ID: 0027
Revises: 0026
Data class: schema

The payable-source backstop admits the purchases bill voucher type, so a
supplier bill's payable line posts. The opening clause is kept as is.
No downgrade: it holds books.
"""
from alembic import op

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE OR REPLACE FUNCTION erpclaw_payable_source() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
        "IF NEW.party_id IS NOT NULL AND EXISTS (SELECT 1 FROM account a WHERE a.id = NEW.account_id "
        "AND a.account_type = 'payable') AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.id = NEW.posting_id "
        "AND (p.voucher_type IN ('stock_goods_received', 'stock_goods_received:reversal', "
        "'supplier_payment', 'supplier_payment:reversal', 'supplier_bill') OR (p.voucher_type = 'opening' "
        "AND EXISTS (SELECT 1 FROM approval a WHERE a.operation_key = p.operation_key "
        "AND a.company_id = p.company_id AND a.contract = 'record_opening_position' "
        "AND a.status = 'consumed')))) THEN "
        "RAISE EXCEPTION USING ERRCODE = 'check_violation', MESSAGE = 'payable_source_not_allowed'; "
        "END IF; RETURN NEW; END $$")


def downgrade() -> None:
    raise NotImplementedError('revisions that hold books do not downgrade')
