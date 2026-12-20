"""What the payments check keeps apart from the staged results, and the words it says them in.

The check stages each provider object it can take as one row of `pay_finding`, for the results card. It keeps
three more things as rows of the poll's own state table, `pay_provider_state`, each under a resource name of its own
beside the read cursors, with its facts as JSON:

- A held result (`held-...`): an object of the provider's answer the books cannot take as it is, such as an amount
  the books cannot hold (a TWD fee with cents), a currency Stripe's page of currencies gives no rule for, or an
  answer that cannot be read; or a payment taken through a pay link the owner closed, which waits for the owner's
  check. It is never staged and never posts, now or later: the results card, the list and the
  daily line show it with words that say why, until the owner records it by hand and closes it with
  `close_provider_result`. A later check skips its id, so it never stops the check again and is never taken again.
- A fee in another currency than its result's (`fee-...`): Stripe takes its fee in the balance transaction's own
  currency. A fee in the books currency posts with its result, in books money with no rate. A fee in a third
  currency is held like a held result, with words that name the fee and its result, and its result posts without
  it. The result's staged row keeps no fee then, so the fee is never booked in the result's currency.
- The last check's failure (`check`): the words of a provider's check that could not finish, for the daily line,
  until a check of that provider finishes.

Only the check writes the rows, and the close sets a held row closed; the results card reads a fee row with its
result.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from sqlalchemy import or_, select

from erpclaw_core import dialect
from erpclaw_core.common import Ctx, new_id
from erpclaw_core.money import canonical, fmt, to_decimal

from . import tables as t
from .settings import PROVIDER_WORDS

CLOSE_TOOL = "close_provider_result"
HELD, FEE, CHECK = "held", "fee", "check"
# A held row waits for the owner; a closed one is done; a fee in the books currency posts with its result.
WAITING, CLOSED, WITH_RESULT = "held", "closed", "with_result"


def _resource(kind: str, object_id: str) -> str:
    """A kept row's resource name: its kind and a digest of the provider's id, within the column's 30 letters."""
    return f"{kind}-{hashlib.sha256(object_id.encode('utf-8')).hexdigest()[:24]}"


def _body(raw) -> dict | None:
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _kept(ctx: Ctx, provider: str | None = None) -> list[dict]:
    """Every held row and fee row of the company, oldest first: each body with its row id, provider and time."""
    state = t.provider_state
    query = select(state).where(state.c.company_id == ctx.company_id, or_(
        dialect.starts_with(ctx, state.c.resource, f"{HELD}-"), dialect.starts_with(ctx, state.c.resource, f"{FEE}-")))
    if provider is not None:
        query = query.where(state.c.provider == provider)
    out = []
    for row in ctx.conn.execute(query.order_by(state.c.complete_at, state.c.cursor)).mappings():
        body = _body(row["balance_json"])
        if body is not None and body.get("kind") in (HELD, FEE):
            out.append({**body, "row_id": row["id"], "provider": row["provider"], "object": row["cursor"]})
    return out


def waiting(ctx: Ctx, provider: str | None = None, invoice: str | None = None) -> list[dict]:
    """The held rows the owner has not closed, oldest first: a held result or a fee in a third currency."""
    return [row for row in _kept(ctx, provider) if row.get("state") == WAITING
            and (invoice is None or (row.get("invoice") or "") == invoice)]


def held_ids(ctx: Ctx, provider: str) -> tuple[str, ...]:
    """The provider's ids of every held result, closed or not: the reads skip them."""
    return tuple(row["object"] for row in _kept(ctx, provider) if row["kind"] == HELD)


def fee_with_result(ctx: Ctx, provider: str, object_id: str) -> dict | None:
    """A result's fee in the books currency, which posts with it: {"row_id", "fee" (books money)}; else None."""
    state = t.provider_state
    row = ctx.conn.execute(select(state).where(
        state.c.company_id == ctx.company_id, state.c.provider == provider,
        state.c.resource == _resource(FEE, object_id))).mappings().first()
    body = _body(row["balance_json"]) if row is not None else None
    if body is None or body.get("state") != WITH_RESULT or body.get("fee_currency") != ctx.currency:
        return None
    return {"row_id": row["id"], "fee": to_decimal(body["fee"])}


def _keep(ctx: Ctx, provider: str, kind: str, object_id: str, body: dict, at) -> bool:
    """Insert one kept row unless the object already has one of the kind; whether it was new."""
    resource = _resource(kind, object_id)
    state = t.provider_state
    found = ctx.conn.execute(select(state.c.id).where(
        state.c.company_id == ctx.company_id, state.c.provider == provider,
        state.c.resource == resource)).first()
    if found is not None:
        return False
    ctx.conn.execute(state.insert().values(
        id=new_id(), company_id=ctx.company_id, provider=provider, resource=resource, cursor=object_id,
        complete_at=at, balance_json=json.dumps({"kind": kind, **body}, sort_keys=True)))
    return True


def held_words(provider: str, what: str, object_id: str, why: str) -> str:
    """The words of a held result: what it is, why the books cannot take it, and what the owner does. Its invoice,
    when it names one, is shown before them, as for every result."""
    return (f"{PROVIDER_WORDS[provider]} {what} {object_id} cannot be taken: {why}. Record the {what} by hand, "
            f"then close this row with {CLOSE_TOOL} for {object_id}.")


def hold(ctx: Ctx, provider: str, object_id: str, what: str, invoice: str | None, why: str, at) -> dict | None:
    """Hold one object of the provider's answer apart; its entry ({"id", "invoice", "words"}) when it is new."""
    return keep_held(ctx, provider, object_id, what, invoice, held_words(provider, what, object_id, why), at)


def keep_held(ctx: Ctx, provider: str, object_id: str, what: str, invoice: str | None, words: str,
              at, link: str | None = None) -> dict | None:
    """Hold one object apart with its words; its entry ({"id", "invoice", "words"}) when it is new. ``link`` names
    the closed pay link a payment came through: the results card shows such a row as one that needs the owner's
    check."""
    body = {"what": what, "invoice": invoice, "state": WAITING, "words": words}
    if link is not None:
        body["link"] = link
    if not _keep(ctx, provider, HELD, object_id, body, at):
        return None
    return {"id": object_id, "invoice": invoice, "words": words}


def closed_link_words(provider: str, object_id: str, amount: Decimal, currency: str, link: str,
                      invoice: str | None) -> str:
    """The words of a payment taken through a pay link these books closed: it is held, never posted by itself."""
    of = f" as the payment of {invoice}" if invoice else ""
    return (f"{PROVIDER_WORDS[provider]} payment {object_id} of {fmt(amount, currency)} {currency} came through pay "
            f"link {link}, which was closed, so it is not posted{of}. Check it in {PROVIDER_WORDS[provider]}: record "
            f"it by hand or refund it, then close this row with {CLOSE_TOOL} for {object_id}.")


def fee_words(provider: str, kind: str, fee: Decimal, fee_currency: str, amount: Decimal, currency: str,
              object_id: str) -> str:
    """The words of a fee held in a third currency: the fee and the result it was taken on, and what to do."""
    what, of = ("a dispute fee", "chargeback") if kind == "dispute_lost" else ("a fee", "payment")
    return (f"{PROVIDER_WORDS[provider]} took {what} of {fmt(fee, fee_currency)} {fee_currency} on this "
            f"{fmt(amount, currency)} {currency} {of}. Record the fee by hand, then close this row with {CLOSE_TOOL} "
            f"for {object_id}.")


def keep_fee(ctx: Ctx, provider: str, finding, invoice: str | None, at) -> dict | None:
    """Keep a fee the provider took in another currency than its result's: in the books currency it posts with its
    result; in a third currency it is held. The held entry ({"id", "invoice", "words"}) when it is new."""
    fee_currency = finding.fee_currency
    if fee_currency is None or fee_currency == finding.currency or not finding.fee:
        return None
    body = {"fee": canonical(finding.fee, fee_currency), "fee_currency": fee_currency, "invoice": invoice,
            "result": finding.kind}
    if fee_currency == ctx.currency:
        _keep(ctx, provider, FEE, finding.object_id, {**body, "state": WITH_RESULT}, at)
        return None
    words = fee_words(provider, finding.kind, finding.fee, fee_currency, finding.amount, finding.currency,
                      finding.object_id)
    if not _keep(ctx, provider, FEE, finding.object_id, {**body, "state": WAITING, "words": words}, at):
        return None
    return {"id": finding.object_id, "invoice": invoice, "words": words}


def close(ctx: Ctx, row: dict) -> None:
    """Set one held row closed: it leaves the card, the list and the daily line, and never posts."""
    state = t.provider_state
    saved = ctx.conn.execute(select(state).where(state.c.id == row["row_id"])).mappings().one()
    body = {**(_body(saved["balance_json"]) or {}), "state": CLOSED}
    t.set_provider_state(ctx.conn, saved["id"], saved["cursor"], saved["complete_at"],
                         json.dumps(body, sort_keys=True))


def note_check(ctx: Ctx, provider: str, failed: str | None, at) -> None:
    """Keep why the provider's check could not finish, or clear it when a check of the provider finished."""
    state = t.provider_state
    saved = ctx.conn.execute(select(state).where(
        state.c.company_id == ctx.company_id, state.c.provider == provider,
        state.c.resource == CHECK)).mappings().first()
    body = json.dumps({"kind": CHECK, "failed": failed}, sort_keys=True)
    if saved is None:
        if failed:
            ctx.conn.execute(state.insert().values(
                id=new_id(), company_id=ctx.company_id, provider=provider, resource=CHECK, cursor=None,
                complete_at=at, balance_json=body))
    elif (_body(saved["balance_json"]) or {}).get("failed") != failed:
        t.set_provider_state(ctx.conn, saved["id"], saved["cursor"], at, body)


def failed_checks(ctx: Ctx) -> list[str]:
    """The providers whose last check could not finish, in the providers' order."""
    state = t.provider_state
    failed = {row["provider"] for row in ctx.conn.execute(select(state).where(
        state.c.company_id == ctx.company_id, state.c.resource == CHECK)).mappings()
              if (_body(row["balance_json"]) or {}).get("failed")}
    return [name for name in PROVIDER_WORDS if name in failed]
