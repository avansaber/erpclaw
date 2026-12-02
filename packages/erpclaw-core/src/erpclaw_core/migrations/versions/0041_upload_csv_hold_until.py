"""Held uploads take CSV; a supplier payable gains its hold release date.

Revision ID: 0041
Revises: 0040
Data class: schema

What it changes:
- `ck_upload_media_type` on `upload` admits `text/csv`: bytes a plugin reads from the hold stay there for their
  24 hours, outside the books. The file store's own check is unchanged: a CSV never enters the books.
- `supplier_payable` gains a nullable `hold_until` date; nothing sets it in this version.
- The payable row guard (`erpclaw_supplier_payable_update`) admits `hold_until` next to `on_hold`: setting the
  hold or its release date passes, any other change is still refused.
Its downgrade deletes held `text/csv` rows first, then restores the three-type check, drops the column, and
reinstalls the guard admitting `on_hold`.
"""
from alembic import op
import sqlalchemy as sa

revision = '0041'
down_revision = '0040'
branch_labels = None
depends_on = None

_THREE_TYPES = "media_type in ('application/pdf','image/png','image/jpeg')"
_FOUR_TYPES = "media_type in ('application/pdf','image/png','image/jpeg','text/csv')"

# The payable row guard as this revision makes it (admitting the hold and its release date) and as the revision
# below has it (admitting the hold), each written out so a later change never changes this revision.
_GUARD_HEAD = (
    "CREATE OR REPLACE FUNCTION erpclaw_supplier_payable_update() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE n jsonb := to_jsonb(NEW); o jsonb := to_jsonb(OLD); BEGIN "
    "IF OLD.source_type = 'stock_goods_received' AND NEW.source_type = 'stock_goods_received' "
    "AND OLD.source_id = NEW.source_id AND OLD.status = 'open' AND NEW.status = 'open' "
    "AND OLD.source_number LIKE 'GR-%' AND NEW.source_number LIKE 'BILL-%' "
    "AND (n - 'source_number') IS NOT DISTINCT FROM (o - 'source_number') "
    "THEN RETURN NEW; END IF; ")
_GUARD_WITH_HOLD = (
    _GUARD_HEAD
    + "n := n - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold' - 'hold_until'; "
    "o := o - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold' - 'hold_until'; "
    "IF n IS DISTINCT FROM o THEN RAISE EXCEPTION 'table %: only outstanding, functional_outstanding, "
    "status, on_hold, hold_until may change', TG_TABLE_NAME; END IF; RETURN NEW; END $$")
_GUARD_WITHOUT_HOLD = (
    _GUARD_HEAD
    + "n := n - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold'; "
    "o := o - 'outstanding' - 'functional_outstanding' - 'status' - 'on_hold'; "
    "IF n IS DISTINCT FROM o THEN RAISE EXCEPTION 'table %: only outstanding, functional_outstanding, "
    "status, on_hold may change', TG_TABLE_NAME; END IF; RETURN NEW; END $$")


def upgrade() -> None:
    op.drop_constraint('ck_upload_media_type', 'upload', type_='check')
    op.create_check_constraint('ck_upload_media_type', 'upload', _FOUR_TYPES)
    op.add_column('supplier_payable', sa.Column('hold_until', sa.Date(), nullable=True))
    op.execute(_GUARD_WITH_HOLD)


def downgrade() -> None:
    op.execute("DELETE FROM upload WHERE media_type = 'text/csv'")
    op.drop_constraint('ck_upload_media_type', 'upload', type_='check')
    op.create_check_constraint('ck_upload_media_type', 'upload', _THREE_TYPES)
    op.drop_column('supplier_payable', 'hold_until')
    op.execute(_GUARD_WITHOUT_HOLD)
