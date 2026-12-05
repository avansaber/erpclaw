"""PayPal reads: each pay link's invoice by its id, and each paid one's fee by the transaction search.

One read, `invoices`, goes through the watch's PayPal links. A link with
PayPal's id is read by one GET of its invoice; a link whose create had no
answer is first found by its invoice number. A paid invoice gives a `paid`
finding with its fee; a live, cancelled or draft one gives a link update, the
shape the card provider's link list gives, so the check settles both alike. A
draft of a live link is sent now: the send the person approved, made after a
read showed it never happened.

PayPal has no payout list here: its withdrawals are not read, and there is no
balance read, so the check compares no PayPal balance. The person moves money
from PayPal's clearing account to the bank with a journal entry.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import money
from erpclaw_core.common import Refusal

from . import paypal_links as links
from .findings import Finding, Page, Watch, answer_bad

RESOURCES = ("invoices",)

_PAID = ("PAID", "MARKED_AS_PAID")
_LIVE = ("SENT", "UNPAID", "PARTIALLY_PAID", "SCHEDULED")
_SEARCH_PATH = "/v2/invoicing/search-invoices"
_TRANSACTIONS_PATH = "/v1/reporting/transactions"


class _Run:
    """What one read gathers: findings, link updates and the count of each kind of call."""

    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.updates: list[dict] = []
        self.invoices = 0
        self.searches = 0


def _row_keys(ctx) -> tuple[dict, dict]:
    """The PayPal link rows' idempotency keys: by PayPal's id, and by invoice number for rows with none."""
    from . import tables as t

    by_id: dict = {}
    by_invoice: dict = {}
    rows = ctx.conn.execute(select(
        t.link.c.provider_link_id, t.link.c.invoice_number, t.link.c.idempotency_key).where(
        t.link.c.company_id == ctx.company_id, t.link.c.provider == "paypal",
        t.link.c.state.in_(("unknown", "made", "off"))).order_by(t.link.c.created_at, t.link.c.id))
    for link_id, number, key in rows:
        if link_id:
            by_id[str(link_id)] = str(key)
        else:
            by_invoice.setdefault(str(number), str(key))
    return by_id, by_invoice


def _update(link_id, active: bool, url: str, invoice: str, key, *, paid: bool = False) -> dict:
    return {"provider_link_id": link_id, "active": active, "url": url, "invoice": invoice, "key": key,
            "paid": paid}


def _checked(ans) -> dict:
    """A read answer's body: a refused answer refuses, an unreadable one is a bad answer."""
    found = links.refused(ans)
    if found is not None:
        raise found
    if not isinstance(ans.data, dict):
        raise answer_bad()
    return ans.data


def _text(value) -> str:
    if not isinstance(value, str) or not value:
        raise answer_bad()
    return value


def _money(obj) -> tuple[str, Decimal]:
    """A PayPal money object as (currency, amount at its scale), never from a float."""
    if not isinstance(obj, dict):
        raise answer_bad()
    currency = _text(obj.get("currency_code")).upper()
    if currency not in money.MINOR_UNITS:
        raise answer_bad()
    value = obj.get("value")
    if isinstance(value, (bool, float)) or value is None:
        raise answer_bad()
    try:
        return currency, money.to_amount(money.to_decimal(value), currency, allow_negative=True)
    except money.MoneyError:
        raise answer_bad() from None


def _day(value) -> date:
    try:
        return date.fromisoformat(_text(value)[:10])
    except ValueError:
        raise answer_bad() from None


def _search(ctx, invoice: str) -> tuple[bool, str | None]:
    """PayPal's invoice with this number: (settled, its id).

    No match gives (True, None). No answer, or two matches, gives (False, None): the link stays as it is.
    """
    try:
        ans = links.call(ctx, "POST", _SEARCH_PATH, params={"page_size": "2"},
                         json_body={"invoice_number": invoice}, tag=links.tag(invoice))
    except Refusal as exc:
        if exc.code in ("outside_no_answer", "outside_unavailable"):
            return False, None
        raise
    data = _checked(ans)
    items = data.get("items") or []
    if not isinstance(items, list):
        raise answer_bad()
    ids = []
    for item in items:
        if not isinstance(item, dict):
            raise answer_bad()
        detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        if detail.get("invoice_number") == invoice and links.good_id(item.get("id")):
            ids.append(item["id"])
    if len(ids) > 1:
        return False, None
    return True, (ids[0] if ids else None)


def _fee(ctx, payment_id: str, day: date, currency: str, run: _Run) -> tuple[bool, Decimal | None]:
    """The fee of one PayPal payment from the transaction search: (listed, the fee)."""
    params = {"transaction_id": payment_id,
              "start_date": f"{(day - timedelta(days=1)).isoformat()}T00:00:00Z",
              "end_date": f"{(day + timedelta(days=1)).isoformat()}T23:59:59Z",
              "fields": "transaction_info"}
    run.searches += 1
    data = _checked(links.call(ctx, "GET", _TRANSACTIONS_PATH, params=params,
                               tag=links.tag(f"txn-{payment_id}")))
    details = data.get("transaction_details") or []
    if not isinstance(details, list):
        raise answer_bad()
    for entry in details:
        info = entry.get("transaction_info") if isinstance(entry, dict) else None
        if not isinstance(info, dict) or info.get("transaction_id") != payment_id:
            continue
        found = info.get("fee_amount")
        if found is None:
            return True, money.to_amount(Decimal(0), currency)
        fee_currency, fee = _money(found)
        if fee_currency != currency:
            raise answer_bad()
        return True, abs(fee)
    return False, None


def _paid(ctx, data: dict, invoice_id: str, status: str, run: _Run) -> Finding | None:
    """The paid finding of a paid invoice, with its fee.

    A payment the transaction search does not list yet (PayPal lists one within
    hours) waits for the next check, so its fee is never missed. An invoice
    marked paid by hand may have no PayPal transaction: it is staged with no fee.
    """
    detail = data.get("detail")
    payments = data.get("payments")
    if not isinstance(detail, dict) or not isinstance(payments, dict):
        raise answer_bad()
    number = _text(detail.get("invoice_number"))
    currency, amount = _money(payments.get("paid_amount"))
    if amount <= 0:
        raise answer_bad()
    transactions = payments.get("transactions")
    if not isinstance(transactions, list) or not transactions or not isinstance(transactions[-1], dict):
        raise answer_bad()
    last = transactions[-1]
    payment_id = _text(last.get("payment_id"))
    day = _day(last.get("payment_date"))
    listed, fee = _fee(ctx, payment_id, day, currency, run)
    if not listed and status == "PAID":
        return None
    return Finding(kind="paid", object_id=invoice_id, charge_id=payment_id, invoice=number, currency=currency,
                   amount=amount, fee=fee, occurred_on=day, arrival_on=None)


def _view_url(data: dict) -> str | None:
    detail = data.get("detail")
    meta = detail.get("metadata") if isinstance(detail, dict) else None
    url = meta.get("recipient_view_url") if isinstance(meta, dict) else None
    if isinstance(url, str) and url.startswith("https://") and len(url) <= 2048:
        return url
    return None


def _read_one(ctx, invoice: str, link_id: str, state: str, key, run: _Run) -> None:
    """One GET of a PayPal invoice and what its status gives."""
    run.invoices += 1
    ans = links.call(ctx, "GET", links.invoice_path(link_id))
    if ans.status == 404:
        # PayPal no longer holds the invoice (a deleted draft): it cannot be paid.
        run.updates.append(_update(link_id, False, "", invoice, key))
        return
    data = _checked(ans)
    status = _text(data.get("status"))
    url = _view_url(data)
    if status in _PAID:
        finding = _paid(ctx, data, link_id, status, run)
        if finding is not None:
            run.findings.append(finding)
        if state == "off":
            run.updates.append(_update(link_id, False, "", invoice, key, paid=True))
        elif url is not None:
            run.updates.append(_update(link_id, True, url, invoice, key, paid=True))
    elif status in _LIVE:
        if url is not None:
            run.updates.append(_update(link_id, True, url, invoice, key))
    elif status == "CANCELLED":
        run.updates.append(_update(link_id, False, "", invoice, key))
    elif status == "DRAFT":
        if state == "off":
            # A draft cannot be paid: the switch-off holds with no call.
            run.updates.append(_update(link_id, False, "", invoice, key))
            return
        _, sent_url = links.send(ctx, link_id, key or link_id)
        if sent_url is not None:
            run.updates.append(_update(link_id, True, sent_url, invoice, key))


def _read_link(ctx, invoice: str, link_id, state: str, keys: tuple[dict, dict], run: _Run) -> None:
    by_id, by_invoice = keys
    if link_id:
        _read_one(ctx, invoice, str(link_id), state, by_id.get(str(link_id)), run)
        return
    key = by_invoice.get(invoice)
    answered, found = _search(ctx, invoice)
    if not answered:
        return
    if found is None:
        run.updates.append(_update(None, False, "", invoice, key))
        return
    _read_one(ctx, invoice, found, state, key, run)


def read(ctx, resource: str, cursor, today_start, watch: Watch) -> Page:
    """Read each watched PayPal link's invoice, and return the page of findings and link updates."""
    if resource not in RESOURCES:
        raise ValueError(f"unknown resource {resource!r}")
    run = _Run()
    keys = _row_keys(ctx)
    for invoice, link_id, state in watch.links or ():
        _read_link(ctx, str(invoice), link_id, str(state), keys, run)
    return Page(findings=tuple(run.findings),
                seen={"invoices": run.invoices, "transaction_searches": run.searches},
                cursor=str(cursor), balance=None, link_updates=tuple(run.updates))
