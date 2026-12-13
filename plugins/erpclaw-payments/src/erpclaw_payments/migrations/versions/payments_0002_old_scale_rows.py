"""Stripe results staged at the old scale in TWD, ISK, UGX or MGA, closed with words

Revision ID: payments_0002
Revises: payments_0001
Create Date: 2026-12-12
Data class: backfill

Before the currency fix, the check read Stripe's minor units at the books' places, not at Stripe's own
(`stripe_currencies`): a payment of 1200 TWD (Stripe's 120000) was staged as 120000 TWD, and ISK and UGX the same
way; 10 MGA (Stripe's 10, MGA being zero-decimal at Stripe) was staged as 0.10 MGA. A factor of 100 either way.

What it changes:
- It finds each Stripe row of `pay_finding` in TWD, ISK, UGX or MGA that is staged, not posted, of any kind, and
  sets it closed, so no card ever posts it with the old scale.
- It holds each one with words, as the payments check holds an object it cannot take (`held`): one row of
  `pay_provider_state` under the resource `held-` and the first 24 hex digits of the SHA-256 of the provider's id,
  the id as its cursor, and as its JSON the kind "held", what it is, its invoice, the state "held" and the words.
  The results card, the list and the daily line show it until the owner checks the payment, records it by hand
  and closes the row with close_provider_result; a later check skips its id, so it is never taken again. An object
  that already has a held row keeps it.
- PayPal rows stay as they are: PayPal gives amounts as decimal text, never in minor units. A row in any other
  currency, and a posted row, stay as they are; an entry posted before the fix in those currencies needs a check by
  hand (the changelog says so).
No downgrade: it holds books.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = 'payments_0002'
down_revision = 'payments_0001'
branch_labels = None
depends_on = None
creates = ()

# The currencies whose Stripe amounts the old scale read wrong: Stripe's two-decimal values for ISK and UGX and its
# two-decimal charges for TWD, which the books keep in whole units, and MGA, which Stripe takes as zero-decimal.
OLD_SCALE = ("TWD", "ISK", "UGX", "MGA")
# What each kind of row is, in the owner's words, as the check names a held object.
WHAT = {"paid": "payment", "refund": "refund", "dispute_opened": "dispute", "dispute_lost": "dispute",
        "payout": "payout"}
CLOSE_TOOL = "close_provider_result"


def words(what: str, object_id: str, currency: str) -> str:
    """The held row's words: what it is, why it never posts, and what the owner does."""
    return (f"Stripe {what} {object_id} was staged before the currency fix, at the wrong scale for {currency}, so it "
            f"never posts: read again after the currency fix; check this payment in Stripe. Record the {what} by "
            f"hand, then close this row with {CLOSE_TOOL} for {object_id}.")


def _resource(object_id: str) -> str:
    """The held row's resource name, as the payments check names it, within the column's 30 letters."""
    return f"held-{hashlib.sha256(object_id.encode('utf-8')).hexdigest()[:24]}"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("the books run on PostgreSQL only")
    rows = [dict(r) for r in bind.execute(sa.text(
        "SELECT id, company_id, kind, object_id, invoice_number, currency FROM pay_finding "
        "WHERE provider = 'stripe' AND state = 'staged' AND currency IN :codes ORDER BY company_id, object_id"
    ).bindparams(sa.bindparam("codes", expanding=True)), {"codes": list(OLD_SCALE)}).mappings()]
    if not rows:
        return
    at = datetime.now(timezone.utc)
    for row in rows:
        bind.execute(sa.text("UPDATE pay_finding SET state = 'closed' WHERE id = :id"), {"id": row["id"]})
        resource = _resource(row["object_id"])
        found = bind.execute(sa.text(
            "SELECT id FROM pay_provider_state WHERE company_id = :company AND provider = 'stripe' "
            "AND resource = :resource"), {"company": row["company_id"], "resource": resource}).first()
        if found is not None:
            continue
        what = WHAT[row["kind"]]
        body = {"kind": "held", "what": what, "invoice": row["invoice_number"], "state": "held",
                "words": words(what, row["object_id"], row["currency"])}
        bind.execute(sa.text(
            "INSERT INTO pay_provider_state (id, company_id, provider, resource, cursor, complete_at, balance_json) "
            "VALUES (:id, :company, 'stripe', :resource, :cursor, :at, :body)"),
            {"id": str(uuid.uuid4()), "company": row["company_id"], "resource": resource,
             "cursor": row["object_id"], "at": at, "body": json.dumps(body, sort_keys=True)})


def downgrade() -> None:
    raise NotImplementedError("revisions that hold books do not downgrade")
