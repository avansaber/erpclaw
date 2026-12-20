"""A card notes a repeat of a change that posted recently.

When the same action with the same validated input posted for this person in
the last 30 minutes, the new card carries a warning naming the posted
document and how long ago. A warning, not a refusal: a second document can
be right, and the owner decides.

The check compares the action and its stored input (``args_json``, after
defaults and validation), never the owner's words. Customer, supplier, item,
account, warehouse and tax names are compared as the records they resolve
to, so a different spelling does not hide a repeat; invoice and bill numbers
compare by the number tail rule (exact case-insensitive, else trailing
digits). A missing ``date`` counts as today, since every change with an
optional date posts it as today. Only committed approvals of the same person
and the same action count.

The note is added when the card is proposed, inside its digest. Approval
looks again at which posted document the repeat is (its approval id or
number), never at the note's text: a repeat committed since the card was
shown, or a named one gone, remakes the card with the note by the
stale-card rule; otherwise the shown wording is carried over unchanged, so
"how long ago" never drifts between the shown card and the recheck. The
supplier-payment rechecks carry the shown note over the same way. A stored
note with no readable number counts as matching, and a lookup failure keeps
the shown note and is logged: neither ever blocks approval.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from . import models as m
from .accounts import find_account
from .common import Refusal, now
from .masters import find_customer, find_item, find_supplier

log = logging.getLogger(__name__)

WINDOW = timedelta(minutes=30)
_LOOKBACK_LIMIT = 20

#: No action is skipped: the supplier-payment rechecks carry the shown note
#: over as approval does, so a time-worded note no longer refuses a
#: repeat as stale. Kept as an empty set for callers that import it.
SKIP_CONTRACTS = frozenset()

_NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
_TAIL_DIGITS_RE = re.compile(r"(\d+)\s*$")
_NAME_KEYS = ("customer", "supplier", "item", "account", "warehouse", "tax", "invoice", "bill")


def _aware(dt):
    from datetime import timezone

    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ago_text(committed_at, at=None) -> str:
    """How long ago a posting committed, in owner words."""
    at = at or now()
    secs = int((_aware(at) - _aware(committed_at)).total_seconds())
    if secs < 0:
        secs = 0
    if secs < 60:
        if secs < 10:
            return "just now"
        return f"{secs} seconds ago"
    mins = secs // 60
    if mins == 1:
        return "1 minute ago"
    return f"{mins} minutes ago"


def _canon_number(text: str) -> str:
    try:
        found = format(Decimal(text).normalize(), "f")
    except (InvalidOperation, ValueError, AttributeError):
        return text
    if found.startswith("-") and Decimal(found) == 0:
        found = found[1:]
    return found


def _resolve_document_number(ctx, table_name: str, said: str):
    """A document number as its record id: exact case-insensitive, else the
    number tail rule (trailing digits find ``-00007``). Unresolved input comes
    back upper-cased, so ``inv-7`` and ``INV-7`` still count as the same."""
    s = said.strip().upper()
    try:
        from .db import metadata

        table = metadata.tables.get(table_name)
        if table is None:
            return s
        rows = [dict(r) for r in ctx.conn.execute(
            select(table).where(table.c.company_id == ctx.company_id)).mappings()]
    except Exception:
        return s
    for row in rows:
        try:
            if (row.get("number") or "").upper() == s:
                return row["id"]
        except Exception:
            continue
    tail = _TAIL_DIGITS_RE.search(s)
    if tail:
        try:
            suffix = f"-{int(tail.group(1)):05d}"
        except (ValueError, TypeError):
            return s
        hits = [r for r in rows if (r.get("number") or "").endswith(suffix)]
        if len(hits) == 1:
            return hits[0]["id"]
    return s


def _resolve_warehouse(ctx, said: str):
    """A warehouse name as its record id, by the masters name match plugins use."""
    try:
        from .db import metadata
        from .masters import _match

        table = metadata.tables.get("stock_warehouse")
        if table is None:
            return said
        rows = [dict(r) for r in ctx.conn.execute(
            select(table).where(table.c.company_id == ctx.company_id)).mappings()]
        if not rows:
            return said
        return _match(rows, said, "warehouse")["id"]
    except Refusal:
        return said
    except Exception:
        return said


def _resolve_tax(ctx, said: str):
    """A tax name as its tax (case-folded), by the masters name match over the
    latest-start version of each tax. The folded name, not a version id, so a
    rate change between two cards does not hide a repeat."""
    try:
        from datetime import date as _date

        from .db import metadata
        from .masters import _match

        table = metadata.tables.get("tax_rate")
        if table is None:
            return said
        rows = [dict(r) for r in ctx.conn.execute(
            select(table).where(table.c.company_id == ctx.company_id)).mappings()]
        if not rows:
            return said

        def _start_key(row: dict):
            return (row.get("start_date") is not None, row.get("start_date") or _date.min)

        by_name: dict[str, dict] = {}
        for row in sorted(rows, key=_start_key):
            try:
                by_name[(row.get("name") or "").casefold()] = row
            except Exception:
                continue
        latest = list(by_name.values())
        if not latest:
            return said
        matched = _match(latest, said, "tax")
        try:
            return (matched.get("name") or said).casefold()
        except Exception:
            return matched.get("id", said)
    except Refusal:
        return said
    except Exception:
        return said


def _resolve_name(ctx, key: str, value: str):
    try:
        if key == "customer":
            return find_customer(ctx, value)["id"]
        if key == "supplier":
            return find_supplier(ctx, value)["id"]
        if key == "item":
            return find_item(ctx, value)["id"]
        if key == "account":
            return find_account(ctx, value)["id"]
        if key == "warehouse":
            return _resolve_warehouse(ctx, value)
        if key == "tax":
            return _resolve_tax(ctx, value)
        if key == "invoice":
            return _resolve_document_number(ctx, "sales_invoice", value)
        if key == "bill":
            return _resolve_document_number(ctx, "purchase_bill", value)
    except Refusal:
        return value
    except Exception:
        return value
    return value


def _normalize(ctx, obj, today_iso: str):
    """Validated input with names resolved, a missing date as today, and plain
    numbers in canonical form. Dict order never matters; list order does."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if key == "date" and value is None:
                out[key] = today_iso
            elif key in _NAME_KEYS and isinstance(value, str):
                out[key] = _resolve_name(ctx, key, value)
            elif key == "taxes" and isinstance(value, list):
                kept = []
                for entry in value:
                    if isinstance(entry, str):
                        try:
                            kept.append(_resolve_tax(ctx, entry))
                        except Exception:
                            kept.append(entry)
                    else:
                        kept.append(_normalize(ctx, entry, today_iso))
                out[key] = kept
            else:
                out[key] = _normalize(ctx, value, today_iso)
        return out
    if isinstance(obj, list):
        return [_normalize(ctx, entry, today_iso) for entry in obj]
    if isinstance(obj, str) and _NUM_RE.match(obj):
        return _canon_number(obj)
    return obj


def _number_of(result_json: str | None) -> str | None:
    if not result_json:
        return None
    try:
        data = (json.loads(result_json).get("data") or {})
    except ValueError:
        return None
    number = data.get("number")
    return number if isinstance(number, str) and number else None


def _find_repeat_inner(ctx, *, principal_id: str, contract_name: str, norm_args: dict) -> dict | None:
    """The most recent committed approval of this person and action in the
    window whose stored input matches, or None. Unlike find_repeat, a lookup
    failure raises, so the caller can tell it from "no repeat". One bad
    stored row is still skipped, never fatal. The lookup runs inside a
    savepoint, so a database error in it rolls back only the savepoint and
    never aborts the approval's transaction."""
    with ctx.conn.begin_nested():
        cutoff = now() - WINDOW
        rows = ctx.conn.execute(
            select(m.approval.c.id, m.approval.c.args_json, m.approval.c.conversation_id,
                   m.operation_outcome.c.committed_at, m.operation_outcome.c.result_json)
            .join(m.operation_outcome, m.operation_outcome.c.approval_id == m.approval.c.id)
            .where(m.approval.c.company_id == ctx.company_id,
                   m.approval.c.principal_id == principal_id,
                   m.approval.c.contract == contract_name,
                   m.approval.c.status == "consumed",
                   m.operation_outcome.c.status == "committed",
                   m.operation_outcome.c.committed_at >= cutoff)
            .order_by(m.operation_outcome.c.committed_at.desc())
            .limit(_LOOKBACK_LIMIT)).mappings().all()
        today_iso = ctx.today.isoformat()
        current = _normalize(ctx, norm_args, today_iso)
        for row in rows:
            try:
                stored = json.loads(row["args_json"])
                if _normalize(ctx, stored, today_iso) != current:
                    continue
            except Exception:
                continue
            return {"approval_id": row["id"], "conversation_id": row["conversation_id"],
                    "committed_at": row["committed_at"],
                    "ago": ago_text(row["committed_at"]), "number": _number_of(row["result_json"])}
        return None


def find_repeat(ctx, *, principal_id: str, contract_name: str, norm_args: dict) -> dict | None:
    """The most recent committed approval of this person and action in the
    window whose stored input matches, or None. Never raises for a business
    reason; a lookup failure means no note."""
    try:
        return _find_repeat_inner(ctx, principal_id=principal_id, contract_name=contract_name,
                                  norm_args=norm_args)
    except Exception:
        return None


def is_repeat_note(warning) -> bool:
    """Whether a card warning is this module's repeat note, in either wording."""
    return (isinstance(warning, str) and warning.startswith("The same ")
            and " was posted " in warning)


def repeat_number(warning) -> str | None:
    """The posted document's number a repeat note names, or None when it names
    none (the generic wording) or is no repeat note. A truncated note names
    none reliably, so it counts as generic and never forces a remake."""
    if not is_repeat_note(warning):
        return None
    if warning.endswith("..."):
        return None
    if " as " not in warning or not warning.endswith("."):
        return None
    number = warning.rsplit(" as ", 1)[1][:-1].strip()
    return number or None


def repeat_changed(ctx, *, principal_id: str, contract_name: str, norm_args: dict,
                   stored_warnings, current_conversation_id=None) -> bool:
    """Whether the repeat the shown card names no longer matches the books.

    Compares which posted document the repeat is (its approval id or number),
    never the note's text: True when a matching change committed since the
    card was shown, or the named one is gone (or left the window). A stored
    note with no readable number (the generic wording, or a note truncated
    to "...") names nothing to compare, so it counts as matching: no remake,
    and the card can always be approved. A lookup failure also means no
    remake, and the shown wording is carried over; the failure is logged with
    the error's type and message only, never books data. A repeat that
    appears in the same conversation, or with no conversation on either side,
    posts as before; only a repeat from another conversation remakes.
    """
    try:
        stored = [w for w in (stored_warnings or []) if is_repeat_note(w)]
    except Exception:
        stored = []
    stored_has = len(stored) > 0
    stored_number = repeat_number(stored[0]) if stored_has else None
    try:
        fresh = _find_repeat_inner(ctx, principal_id=principal_id, contract_name=contract_name,
                                   norm_args=norm_args)
    except Exception as exc:
        log.warning("repeat_note_lookup_failed: %s: %s", type(exc).__name__, exc)
        return False
    if fresh is None:
        return stored_has and stored_number is not None
    if not stored_has:
        try:
            return fresh.get("conversation_id") != current_conversation_id
        except Exception:
            return True
    if stored_number is None:
        return False
    fresh_number = fresh.get("number")
    return stored_number != fresh_number


def repeat_warning(ctx, *, principal_id: str, contract_name: str, inp) -> str | None:
    """The card's repeat note, or None when this is no repeat."""
    if contract_name in SKIP_CONTRACTS:
        return None
    try:
        norm = inp.model_dump(mode="json")
    except Exception:
        return None
    hit = find_repeat(ctx, principal_id=principal_id, contract_name=contract_name, norm_args=norm)
    if hit is None:
        return None
    from .catalogue import operation_label

    action = operation_label(contract_name)
    if hit["number"]:
        text = f"The same {action} was posted {hit['ago']} as {hit['number']}."
    else:
        text = f"The same {action} was posted {hit['ago']}."
    return text if len(text) <= 300 else text[:297] + "..."
