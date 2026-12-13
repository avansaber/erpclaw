"""A provider result whose document the owner undid reads undone.

The results card posts a staged row as a payment, a refund or a transfer and marks it posted with that document's
number. When the owner then undoes that document (`reverse_payment`, `reverse_refund`, `reverse_transfer`), the
undo calls this service in its approved commit: each posted row that names the document turns `undone`. It keeps
its posting reference, never posts again and is never staged again (the check finds it by its provider id), and no
card, list or daily count reads it as standing: a later card for its charge sees no posted payment. A failed payout
staged to reverse a transfer that the owner undid by hand has nothing left to reverse, so it reads undone too.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field
from sqlalchemy import or_, select

from erpclaw_core.common import Ctx, audit
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t

UNDONE = "undone"
# The voucher type of each document a provider row posts as, and the kinds of the rows that name it.
KINDS = {"sales_payment": ("paid",), "sales_refund": ("refund",), "transfer": ("payout", "payout_failed")}


class DocumentUndoneIn(ServiceModel):
    voucher_type: Literal["sales_payment", "sales_refund", "transfer"]
    number: str = Field(min_length=1, max_length=60, description="The number of the document the owner undid.")


class DocumentUndoneOut(ServiceModel):
    rows: int = Field(ge=0, description="Provider rows that now read undone.")


def document_undone(ctx: Ctx, inp: DocumentUndoneIn) -> dict:
    """Mark undone each posted provider row that names the undone document; no row names it, nothing changes."""
    f = t.finding
    stands = f.c.state == "posted"
    if inp.voucher_type == "transfer":
        stands = or_(stands, (f.c.state == "staged") & (f.c.kind == "payout_failed"))
    rows = [dict(r) for r in ctx.conn.execute(select(f).where(
        f.c.company_id == ctx.company_id, f.c.posted_ref == inp.number, f.c.kind.in_(KINDS[inp.voucher_type]),
        stands).order_by(f.c.staged_at, f.c.id)).mappings()]
    for row in rows:
        t.set_finding(ctx.conn, row["id"], row["kind"], row["amount"], row["fee"], row["arrival_on"], UNDONE,
                      row["posted_ref"], row["posted_at"], row["link_id"], row["invoice_number"])
        audit(ctx, "document_undone", "pay_finding", row["id"],
              detail={"provider": row["provider"], "object": row["object_id"], "number": inp.number,
                      "from": row["state"]})
    return {"rows": len(rows)}


SERVICES = [Service("document_undone", "write", DocumentUndoneIn, DocumentUndoneOut, document_undone)]
