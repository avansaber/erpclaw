"""The number lookup of the provider fee and chargeback postings.

A provider fee or chargeback posts under its finding's internal id, never a
document number, so the books need both ways between the two: the number of a
posting (for the general ledger, the transaction list and the recategorize
card) and the posting of a number (so `resolve_posting` finds it). One read
service, `voucher_numbers`, answers both; the transactions and reports
plugins call it through the registry, never this module.

A fee or chargeback carries its payment's number: the payment number the
results card stored on the paid finding. A finding whose payment never
posted answers the provider's own reference instead, so its lines still show
something the owner can place.
"""
from __future__ import annotations

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Service, ServiceModel

from . import tables as t

FEE_VOUCHER = "provider_fee"
CHARGEBACK_VOUCHER = "provider_chargeback"
TYPES = frozenset({FEE_VOUCHER, CHARGEBACK_VOUCHER})


class VoucherPair(ServiceModel):
    voucher_type: str
    voucher_id: str


class VoucherNumbersIn(ServiceModel):
    pairs: list[VoucherPair] = Field(default_factory=list)
    number: str | None = None


class VoucherNumber(ServiceModel):
    voucher_type: str
    voucher_id: str
    number: str


class VoucherPosting(ServiceModel):
    voucher_type: str
    voucher_id: str


class VoucherNumbersOut(ServiceModel):
    numbers: list[VoucherNumber] = Field(default_factory=list)
    posting: VoucherPosting | None = None


def _reference(finding: dict) -> str:
    """The provider's own reference for a finding whose payment never posted."""
    return finding.get("charge_id") or finding.get("object_id") or finding["id"]


def voucher_numbers_fn(ctx: Ctx, inp: VoucherNumbersIn) -> dict:
    """Each asked fee or chargeback pair's number, and the one fee or
    chargeback posting the asked provider reference names. A pair of another
    type, or with no finding of ours, stays out; a number no finding carries
    answers no posting. A payment's own number stays its own plugin's answer:
    the sales lookup names it, so this lookup never answers it."""
    numbers: list[dict] = []
    table = t.finding
    ours = [pair for pair in inp.pairs if pair.voucher_type in TYPES]
    if ours:
        ids = list({pair.voucher_id for pair in ours})
        rows = {row["id"]: dict(row) for row in ctx.conn.execute(
            select(table).where(table.c.company_id == ctx.company_id,
                                table.c.id.in_(ids))).mappings()}
        charges = {(found["provider"], found.get("charge_id")) for found in rows.values()
                   if found["kind"] != "paid" and found.get("charge_id")}
        paid: dict[tuple[str, str | None], str] = {}
        if charges:
            providers = list({provider for provider, _ in charges})
            charge_ids = list({charge for _, charge in charges})
            for row in ctx.conn.execute(select(table).where(
                    table.c.company_id == ctx.company_id, table.c.kind == "paid",
                    table.c.provider.in_(providers),
                    table.c.charge_id.in_(charge_ids))).mappings():
                hit = dict(row)
                key = (hit["provider"], hit.get("charge_id"))
                if key in charges and hit.get("posted_ref"):
                    paid[key] = hit["posted_ref"]
        for pair in ours:
            finding = rows.get(pair.voucher_id)
            if finding is None:
                continue
            if finding["kind"] == "paid":
                number = finding.get("posted_ref") or _reference(finding)
            else:
                number = paid.get((finding["provider"], finding.get("charge_id"))) \
                    or _reference(finding)
            numbers.append({"voucher_type": pair.voucher_type, "voucher_id": pair.voucher_id,
                            "number": number})
    posting = None
    if inp.number is not None:
        row = ctx.conn.execute(select(table.c.id, table.c.kind).where(
            table.c.company_id == ctx.company_id, table.c.object_id == inp.number)).first()
        if row is None:
            row = ctx.conn.execute(select(table.c.id, table.c.kind).where(
                table.c.company_id == ctx.company_id, table.c.kind == "paid",
                table.c.charge_id == inp.number)).first()
        if row is not None:
            voucher_type = CHARGEBACK_VOUCHER if row.kind == "dispute_lost" else FEE_VOUCHER
            posting = {"voucher_type": voucher_type, "voucher_id": row.id}
    return {"numbers": numbers, "posting": posting}


SERVICE = Service("voucher_numbers", "read", VoucherNumbersIn, VoucherNumbersOut, voucher_numbers_fn)
SERVICES = [SERVICE]
CONTRACTS: list = []
