"""Reads of one provider's lists: sessions, refunds, disputes, payouts, balance.

Each read lists one resource from a cursor and turns the provider's
objects into findings. Matching uses the invoice number in the
provider's metadata and the charge id only. Amounts come from the
provider's minor units at the currency's scale. Nothing here writes.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import money, outside

from .findings import Finding, Page, Watch, amount_from_minor, answer_bad, company_day, stripe_get, stripe_pages

RESOURCES = ("sessions", "refunds", "disputes", "payouts", "balance")

_LIMIT = 100

_PATHS = {
    "sessions": "/v1/checkout/sessions",
    "refunds": "/v1/refunds",
    "disputes": "/v1/disputes",
    "payouts": "/v1/payouts",
    "balance": "/v1/balance",
}

_EXPAND = "data.payment_intent.latest_charge.balance_transaction"


def _as_int(value) -> int:
    if isinstance(value, bool):
        raise answer_bad()
    if isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise answer_bad()
        out = int(value)
    elif isinstance(value, int):
        out = value
    elif isinstance(value, str):
        try:
            out = int(value.strip())
        except ValueError:
            raise answer_bad() from None
    else:
        raise answer_bad()
    if out < 0:
        raise answer_bad()
    return out


def _invoice_of(obj) -> str | None:
    meta = obj.get("metadata")
    if meta is None:
        return None
    if not isinstance(meta, dict):
        raise answer_bad()
    invoice = meta.get("erpclaw_invoice")
    if invoice is None:
        return None
    if not isinstance(invoice, str):
        raise answer_bad()
    return invoice


def _charge_id_of(obj) -> str | None:
    charge = obj.get("charge")
    if isinstance(charge, str):
        return charge or None
    if isinstance(charge, dict):
        cid = charge.get("id")
        return cid if isinstance(cid, str) and cid else None
    if charge is None:
        return None
    raise answer_bad()


def _charge_fee(charge: dict, currency: str) -> tuple[str, Decimal]:
    cid = charge.get("id")
    if not isinstance(cid, str) or not cid:
        raise answer_bad()
    txn = charge.get("balance_transaction")
    if not isinstance(txn, dict):
        raise answer_bad()
    fee_raw = txn.get("fee")
    if fee_raw is None:
        raise answer_bad()
    fee = amount_from_minor(fee_raw, currency, allow_negative=False, require_positive=False)
    return cid, fee


def _session_charge(session: dict, currency: str) -> tuple[str, Decimal]:
    intent = session.get("payment_intent")
    if not isinstance(intent, dict):
        raise answer_bad()
    charges = intent.get("charges")
    if isinstance(charges, dict):
        data = charges.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return _charge_fee(data[0], currency)
    latest = intent.get("latest_charge")
    if isinstance(latest, dict):
        return _charge_fee(latest, currency)
    raise answer_bad()


def _session_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    invoices = set(watch.invoices or ())
    out: list[Finding] = []
    for session in objects:
        created = _as_int(session.get("created"))
        invoice = _invoice_of(session)
        if invoice not in invoices:
            continue
        payment_status = session.get("payment_status")
        if payment_status is None:
            raise answer_bad()
        if payment_status != "paid":
            continue
        sid = session.get("id")
        total = session.get("amount_total")
        currency = session.get("currency")
        if not isinstance(sid, str) or not sid or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        charge_id, fee = _session_charge(session, currency)
        out.append(
            Finding(
                kind="paid",
                object_id=sid,
                charge_id=charge_id,
                invoice=invoice,
                currency=currency.upper(),
                amount=amount,
                fee=fee,
                occurred_on=company_day(ctx, created),
                arrival_on=None,
            )
        )
    return out


def _refund_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    charges = set(watch.charges or ())
    out: list[Finding] = []
    for refund in objects:
        created = _as_int(refund.get("created"))
        charge_id = _charge_id_of(refund)
        if charge_id not in charges:
            continue
        status = refund.get("status")
        if status is None:
            raise answer_bad()
        if status != "succeeded":
            continue
        rid = refund.get("id")
        total = refund.get("amount")
        currency = refund.get("currency")
        if not isinstance(rid, str) or not rid or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        out.append(
            Finding(
                kind="refund",
                object_id=rid,
                charge_id=charge_id,
                invoice=_invoice_of(refund),
                currency=currency.upper(),
                amount=amount,
                fee=None,
                occurred_on=company_day(ctx, created),
                arrival_on=None,
            )
        )
    return out


def _dispute_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    charges = set(watch.charges or ())
    out: list[Finding] = []
    for dispute in objects:
        created = _as_int(dispute.get("created"))
        status = dispute.get("status")
        if not isinstance(status, str):
            raise answer_bad()
        charge_id = _charge_id_of(dispute)
        if charge_id not in charges:
            continue
        did = dispute.get("id")
        total = dispute.get("amount")
        currency = dispute.get("currency")
        if not isinstance(did, str) or not did or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        fee: Decimal | None = None
        if status == "lost":
            txns = dispute.get("balance_transactions")
            if not isinstance(txns, list):
                raise answer_bad()
            minor: Decimal = Decimal(0)
            for txn in txns:
                if not isinstance(txn, dict) or txn.get("fee") is None:
                    raise answer_bad()
                try:
                    minor += money.to_decimal(txn["fee"])
                except money.MoneyError:
                    raise answer_bad() from None
            fee = amount_from_minor(minor, currency, allow_negative=False, require_positive=False)
            kind = "dispute_lost"
        elif status == "won":
            kind = "dispute_won"
        else:
            kind = "dispute_opened"
        out.append(
            Finding(
                kind=kind,
                object_id=did,
                charge_id=charge_id,
                invoice=_invoice_of(dispute),
                currency=currency.upper(),
                amount=amount,
                fee=fee,
                occurred_on=company_day(ctx, created),
                arrival_on=None,
            )
        )
    return out


def _payout_findings(objects: list, ctx) -> list[Finding]:
    out: list[Finding] = []
    for payout in objects:
        created = _as_int(payout.get("created"))
        status = payout.get("status")
        if not isinstance(status, str):
            raise answer_bad()
        pid = payout.get("id")
        total = payout.get("amount")
        currency = payout.get("currency")
        arrival_raw = payout.get("arrival_date")
        if not isinstance(pid, str) or not pid or total is None or currency is None or arrival_raw is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        arrival = company_day(ctx, _as_int(arrival_raw))
        kind = "payout_failed" if status in ("failed", "canceled") else "payout"
        out.append(
            Finding(
                kind=kind,
                object_id=pid,
                charge_id=None,
                invoice=None,
                currency=currency.upper(),
                amount=amount,
                fee=None,
                occurred_on=company_day(ctx, created),
                arrival_on=arrival,
            )
        )
    return out


def _balance_totals(data: dict) -> dict[str, Decimal]:
    available = data.get("available")
    pending = data.get("pending")
    if not isinstance(available, list) or not isinstance(pending, list):
        raise answer_bad()
    totals: dict[str, Decimal] = {}
    for entry in available + pending:
        if not isinstance(entry, dict):
            raise answer_bad()
        raw = entry.get("amount")
        currency = entry.get("currency")
        if raw is None or currency is None:
            raise answer_bad()
        if not isinstance(currency, str) or currency.upper() not in money.MINOR_UNITS:
            raise answer_bad()
        code = currency.upper()
        value = amount_from_minor(raw, code, allow_negative=True, require_positive=False)
        totals[code] = totals.get(code, Decimal(0)) + value
    out: dict[str, Decimal] = {}
    for code, total in totals.items():
        try:
            out[code] = money.to_amount(total, code, allow_negative=True)
        except money.MoneyError:
            raise answer_bad() from None
    return out


def _newest(objects: list) -> int | None:
    best: int | None = None
    for obj in objects:
        stamp = _as_int(obj.get("created"))
        if best is None or stamp > best:
            best = stamp
    return best


def _oldest_open(objects: list) -> int | None:
    best: int | None = None
    for obj in objects:
        if obj.get("status") in ("won", "lost"):
            continue
        stamp = _as_int(obj.get("created"))
        if best is None or stamp < best:
            best = stamp
    return best


def _oldest_unsettled_payout(objects: list, ctx, today_start: int) -> int | None:
    best: int | None = None
    check_day = company_day(ctx, today_start)
    for obj in objects:
        status = obj.get("status")
        if status in ("pending", "in_transit"):
            stamp = _as_int(obj.get("created"))
            if best is None or stamp < best:
                best = stamp
        elif status == "paid":
            arrival = company_day(ctx, _as_int(obj.get("arrival_date")))
            if arrival > check_day:
                stamp = _as_int(obj.get("created"))
                if best is None or stamp < best:
                    best = stamp
    return best


def read(ctx, resource: str, cursor, today_start, watch: Watch) -> Page:
    """Read one resource from its cursor and return its page of findings."""
    if resource not in RESOURCES:
        raise ValueError(f"unknown resource {resource!r}")
    cursor_text = str(cursor)
    try:
        cursor_int = int(cursor_text)
    except ValueError:
        raise ValueError(f"bad cursor {cursor!r}") from None
    with outside.for_books(ctx.conn):
        if resource == "balance":
            data = stripe_get(_PATHS[resource], None, f"asof-{today_start}")
            return Page(
                findings=(),
                seen={},
                cursor=cursor_text,
                balance=_balance_totals(data),
                link_updates=(),
            )
        base: dict = {"limit": _LIMIT, "created[gte]": cursor_int}
        if resource == "sessions":
            base["expand[]"] = _EXPAND
        objects = stripe_pages(_PATHS[resource], base, f"gte-{cursor_text}")
        if resource == "sessions":
            findings = _session_findings(objects, watch, ctx)
        elif resource == "refunds":
            findings = _refund_findings(objects, watch, ctx)
        elif resource == "disputes":
            findings = _dispute_findings(objects, watch, ctx)
        else:
            findings = _payout_findings(objects, ctx)
        if resource == "disputes":
            opened = _oldest_open(objects)
            if opened is not None:
                nxt = str(opened)
            else:
                newest = _newest(objects)
                nxt = str(newest) if newest is not None else cursor_text
        elif resource == "payouts":
            unsettled = _oldest_unsettled_payout(objects, ctx, today_start)
            if unsettled is not None:
                nxt = str(unsettled)
            else:
                newest = _newest(objects)
                nxt = str(newest) if newest is not None else cursor_text
        else:
            newest = _newest(objects)
            nxt = str(newest) if newest is not None else cursor_text
        return Page(
            findings=tuple(findings),
            seen={resource: len(objects)},
            cursor=nxt,
            balance=None,
            link_updates=(),
        )
