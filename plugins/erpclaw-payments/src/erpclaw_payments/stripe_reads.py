"""Reads of one provider's lists: sessions, refunds, disputes, payouts, balance.

Each read lists one resource from a cursor and turns the provider's
objects into findings. Matching uses the invoice number in the
provider's metadata and the charge id only. Amounts come from the
provider's minor units by its own rules, at the books' scale of the
currency. A fee is read in its balance transaction's own currency, which
may differ from the sale's. An object whose answer cannot be taken refuses
the read with its id, kind, invoice and why, so the check can hold that one
object apart; the objects the check holds are skipped. A balance currency
the books cannot show is named, not refused. A paid payout in the books'
currency holds the payouts' cursor until it is final (`payouts`), so a
payout that turns to failed inside Stripe's window is read again. Nothing
here writes.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal

from erpclaw_core import money, outside
from erpclaw_core.common import Refusal

from . import payouts
from .findings import Finding, Page, Watch, answer_bad, company_day, stripe_get, stripe_pages
from .stripe_currencies import amount_from_minor, gave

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

# What each list's object is, in the owner's words.
_WHAT = {"sessions": "payment", "refunds": "refund", "disputes": "dispute", "payouts": "payout"}

_UNREAD = "its answer could not be read"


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


def _link_of(session: dict) -> str | None:
    """The id of the pay link a session was paid through, when Stripe names one; else None."""
    found = session.get("payment_link")
    if isinstance(found, dict):
        found = found.get("id")
    return found if isinstance(found, str) and found else None


def _usable_id(obj) -> str | None:
    oid = obj.get("id") if isinstance(obj, dict) else None
    return oid if isinstance(oid, str) and oid else None


def _invoice_hint(obj) -> str | None:
    """The invoice an object names, for the words of a held object; None when it names none or cannot be read."""
    try:
        invoice = _invoice_of(obj)
    except Refusal:
        return None
    return invoice if invoice and len(invoice) <= 40 else None


@contextmanager
def _one(obj, what: str):
    """Read one object of a list. A refusal of its answer names the object: its id, what it is, its invoice and
    why, so the check can hold that one object apart and read the list again without it. An object with no id
    cannot be named and refuses the read as it is."""
    try:
        yield
    except Refusal as exc:
        oid = _usable_id(obj)
        if exc.code != "provider_answer_bad" or oid is None or "object_id" in exc.data:
            raise
        raise Refusal(exc.message, exc.code, object_id=oid, what=what, invoice=_invoice_hint(obj),
                      why=exc.data.get("why") or _UNREAD) from None


def _skip(watch: Watch) -> set[str]:
    return set(watch.held or ())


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


def _fee_code(txn: dict, currency: str) -> str:
    """The currency of a balance transaction, upper case. Stripe gives the fee in it, the account's own, which may
    differ from the sale's. Stripe names it on every balance transaction; an answer that names none is read in the
    sale's currency, as every fee was read before."""
    own = txn.get("currency")
    if own is None:
        return currency.upper()
    if not isinstance(own, str) or not own:
        raise answer_bad()
    return own.upper()


def _own_currency(code: str, currency: str) -> str | None:
    """A fee's currency when it is not the result's, else None."""
    return None if code == currency.upper() else code


def _charge_fee(charge: dict, currency: str) -> tuple[str, Decimal, str | None]:
    """The charge id, its balance transaction's fee in that transaction's own currency, and that currency when it
    is not the sale's."""
    cid = charge.get("id")
    if not isinstance(cid, str) or not cid:
        raise answer_bad()
    txn = charge.get("balance_transaction")
    if not isinstance(txn, dict):
        raise answer_bad()
    fee_raw = txn.get("fee")
    if fee_raw is None:
        raise answer_bad()
    code = _fee_code(txn, currency)
    fee = amount_from_minor(fee_raw, code, allow_negative=False, require_positive=False)
    return cid, fee, _own_currency(code, currency)


def _session_charge(session: dict, currency: str) -> tuple[str, Decimal, str | None]:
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


def _each(objects: list, watch: Watch, what: str, read_one) -> list[Finding]:
    """Each object's finding, in list order: `read_one` gives it, or None for an object that gives none. The objects
    the check holds are skipped; a refusal of one object's answer names it (`_one`)."""
    held = _skip(watch)
    out: list[Finding] = []
    for obj in objects:
        if _usable_id(obj) in held:
            continue
        with _one(obj, what):
            found = read_one(obj)
        if found is not None:
            out.append(found)
    return out


def _session_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    invoices = set(watch.invoices or ())

    def one(session: dict) -> Finding | None:
        created = _as_int(session.get("created"))
        invoice = _invoice_of(session)
        if invoice not in invoices:
            return None
        payment_status = session.get("payment_status")
        if payment_status is None:
            raise answer_bad()
        if payment_status != "paid":
            return None
        sid = session.get("id")
        total = session.get("amount_total")
        currency = session.get("currency")
        if not isinstance(sid, str) or not sid or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        charge_id, fee, fee_currency = _session_charge(session, currency)
        return Finding(
            kind="paid",
            object_id=sid,
            charge_id=charge_id,
            invoice=invoice,
            currency=currency.upper(),
            amount=amount,
            fee=fee,
            occurred_on=company_day(ctx, created),
            arrival_on=None,
            fee_currency=fee_currency,
            payment_link=_link_of(session),
        )

    return _each(objects, watch, _WHAT["sessions"], one)


def _refund_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    """Every succeeded refund, of any charge: one of a charge no paid result of these books names is kept
    too, so the owner can record it by hand or close it."""

    def one(refund: dict) -> Finding | None:
        created = _as_int(refund.get("created"))
        charge_id = _charge_id_of(refund)
        status = refund.get("status")
        if status is None:
            raise answer_bad()
        if status != "succeeded":
            return None
        rid = refund.get("id")
        total = refund.get("amount")
        currency = refund.get("currency")
        if not isinstance(rid, str) or not rid or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        return Finding(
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

    return _each(objects, watch, _WHAT["refunds"], one)


def _dispute_fee(dispute: dict, currency: str) -> tuple[Decimal, str | None]:
    """A lost dispute's fee: the fees of its balance transactions in their own currency, and that currency when it
    is not the dispute's. Fees in two currencies are refused with words, never added up."""
    txns = dispute.get("balance_transactions")
    if not isinstance(txns, list):
        raise answer_bad()
    minors: dict[str, Decimal] = {}
    for txn in txns:
        if not isinstance(txn, dict) or txn.get("fee") is None:
            raise answer_bad()
        code = _fee_code(txn, currency)
        try:
            minors[code] = minors.get(code, Decimal(0)) + money.to_decimal(txn["fee"])
        except money.MoneyError:
            raise answer_bad() from None
    taken = {code: minor for code, minor in minors.items() if minor != 0}
    if len(taken) > 1:
        raise gave(f"Stripe gave the dispute's fee in more than one currency ({', '.join(sorted(taken))})")
    code, minor = next(iter(taken.items()), (currency.upper(), Decimal(0)))
    fee = amount_from_minor(minor, code, allow_negative=False, require_positive=False)
    return fee, _own_currency(code, currency)


def _dispute_findings(objects: list, watch: Watch, ctx) -> list[Finding]:
    charges = set(watch.charges or ())

    def one(dispute: dict) -> Finding | None:
        created = _as_int(dispute.get("created"))
        status = dispute.get("status")
        if not isinstance(status, str):
            raise answer_bad()
        charge_id = _charge_id_of(dispute)
        if charge_id not in charges:
            return None
        did = dispute.get("id")
        total = dispute.get("amount")
        currency = dispute.get("currency")
        if not isinstance(did, str) or not did or total is None or currency is None:
            raise answer_bad()
        amount = amount_from_minor(total, currency, allow_negative=False, require_positive=True)
        fee: Decimal | None = None
        fee_currency: str | None = None
        if status == "lost":
            fee, fee_currency = _dispute_fee(dispute, currency)
            kind = "dispute_lost"
        elif status == "won":
            kind = "dispute_won"
        else:
            kind = "dispute_opened"
        return Finding(
            kind=kind,
            object_id=did,
            charge_id=charge_id,
            invoice=_invoice_of(dispute),
            currency=currency.upper(),
            amount=amount,
            fee=fee,
            occurred_on=company_day(ctx, created),
            arrival_on=None,
            fee_currency=fee_currency,
        )

    return _each(objects, watch, _WHAT["disputes"], one)


def _payout_findings(objects: list, watch: Watch, ctx) -> list[Finding]:

    def one(payout: dict) -> Finding | None:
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
        return Finding(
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

    return _each(objects, watch, _WHAT["payouts"], one)


def _minor_of(raw) -> Decimal:
    """One balance entry's whole number of minor units, never from a float."""
    if raw is None or isinstance(raw, (bool, float)):
        raise answer_bad()
    try:
        value = money.to_decimal(raw)
    except money.MoneyError:
        raise answer_bad() from None
    if not value.is_finite() or value != value.to_integral_value():
        raise answer_bad()
    return value


def _balance_totals(data: dict) -> tuple[dict[str, Decimal], list[str]]:
    """Stripe's balance by currency, available and pending summed in Stripe's minor units, and why each currency
    the books cannot show is left out (800.45 TWD, where the books keep TWD in whole units; any KWD, which Stripe's
    page gives no rule for). Such a currency is named in the answer, never refused."""
    available = data.get("available")
    pending = data.get("pending")
    if not isinstance(available, list) or not isinstance(pending, list):
        raise answer_bad()
    minors: dict[str, Decimal] = {}
    for entry in available + pending:
        if not isinstance(entry, dict):
            raise answer_bad()
        currency = entry.get("currency")
        if not isinstance(currency, str) or not currency:
            raise answer_bad()
        code = currency.upper()
        minors[code] = minors.get(code, Decimal(0)) + _minor_of(entry.get("amount"))
    out: dict[str, Decimal] = {}
    unshown: list[str] = []
    for code, minor in minors.items():
        try:
            out[code] = amount_from_minor(minor, code, allow_negative=True, require_positive=False)
        except Refusal as exc:
            if exc.code != "provider_answer_bad":
                raise
            unshown.append(exc.data.get("why") or f"Stripe's balance in {code} could not be read")
    return out, unshown


def _stamps(objects: list, watch: Watch, what: str, stamp_of) -> list[int]:
    """Each object's cursor stamp from `stamp_of`, or none when it gives None; the held objects are skipped, and a
    refusal of one object's answer names it (`_one`)."""
    held = _skip(watch)
    out: list[int] = []
    for obj in objects:
        if _usable_id(obj) in held:
            continue
        with _one(obj, what):
            stamp = stamp_of(obj)
        if stamp is not None:
            out.append(stamp)
    return out


def _newest(objects: list, watch: Watch, what: str) -> int | None:
    stamps = _stamps(objects, watch, what, lambda obj: _as_int(obj.get("created")))
    return max(stamps) if stamps else None


def _oldest_open(objects: list, final: tuple[str, ...], watch: Watch, what: str) -> int | None:
    """The oldest object whose status is not final yet, or None."""
    stamps = _stamps(objects, watch, what,
                     lambda obj: None if obj.get("status") in final else _as_int(obj.get("created")))
    return min(stamps) if stamps else None


def _oldest_unsettled_payout(objects: list, ctx, today_start: int, watch: Watch) -> int | None:
    """The oldest payout that can still change, or None: one pending or in transit, or one paid in the books'
    currency that is not final yet (`payouts.final_on`), so a payout that turns from paid to failed inside Stripe's
    window is read again before it posts. A payout in another currency never posts, so it holds no cursor once paid."""
    check_day = company_day(ctx, today_start)

    def stamp_of(obj: dict) -> int | None:
        status = obj.get("status")
        if status in ("pending", "in_transit"):
            return _as_int(obj.get("created"))
        if status == "paid" and _books_money(obj, ctx) and not payouts.is_final(
                company_day(ctx, _as_int(obj.get("arrival_date"))), check_day):
            return _as_int(obj.get("created"))
        return None

    stamps = _stamps(objects, watch, _WHAT["payouts"], stamp_of)
    return min(stamps) if stamps else None


def _books_money(obj: dict, ctx) -> bool:
    """Whether a payout is in the books' currency, the only one a payout posts in."""
    currency = obj.get("currency")
    if not isinstance(currency, str) or not currency:
        raise answer_bad()
    return currency.upper() == ctx.currency


# The statuses after which an object never changes: a dispute won or lost; a refund that succeeded, failed or was
# canceled. The read holds its cursor at the oldest object of any other status, so it reads that one again.
_FINAL = {"disputes": ("won", "lost"), "refunds": ("succeeded", "failed", "canceled")}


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
            totals, unshown = _balance_totals(data)
            return Page(
                findings=(),
                seen={},
                cursor=cursor_text,
                balance=totals,
                link_updates=(),
                unshown=tuple(unshown),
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
            findings = _payout_findings(objects, watch, ctx)
        what = _WHAT[resource]
        if resource == "payouts":
            opened = _oldest_unsettled_payout(objects, ctx, today_start, watch)
        else:
            opened = _oldest_open(objects, _FINAL[resource], watch, what) if resource in _FINAL else None
        if opened is not None:
            nxt = str(opened)
        else:
            newest = _newest(objects, watch, what)
            nxt = str(newest) if newest is not None else cursor_text
        return Page(
            findings=tuple(findings),
            seen={resource: len(objects)},
            cursor=nxt,
            balance=None,
            link_updates=(),
        )
