"""Approval cards and operation keys.

A card names its drafter, the drafter's grants version, the engine and plugin
versions, the normalised arguments, the read set (each row's digest), the
preview the owner sees, a random nonce, its expiry and its operation key; its
digest covers all of them. Propose needs `draft`; a conversation holds at most
one pending card, so a new card supersedes the conversation's pending one,
whatever its operation, and says so. A card that waits for another person to
approve it is parked: it lives longer and no other card or turn of its
conversation ends it. So is a card whose asking call cannot show it to its
preparer (`waits_on_page`): it waits for that person on its page.

A conversation's fence decides which turn may make or
approve a card: a generation that only grows and a live token, set by
`activate` under the fence row's lock. A card made with a request token is
fenced: `propose` and `approve` refuse it unless its token is live. A card that
ends without a commit keeps its decision, so a repeated approval returns
the same events, with any key-shaped text removed, and writes nothing.

Approve and commit are one request and one transaction, by an authenticated
principal holding `approve` and `post`, sending the card's digest. Locks are
taken in the engine's one order: principal rows by id, the card,
the company's chain head, the fiscal years and periods of the read set, then
the read set's document rows, by table then id. The preview and the read set
are recomputed under those locks; any difference supersedes the card and
proposes a fresh one. The effect runs under a savepoint: the contract's
commit, then every check its write services registered on the commit's
context, in registration order. A refusal from either rolls back the effect
but not the claim, and the operation outcome, committed or refused (a refusal
keeps its code, options and data), is written in the same transaction as the
effect: both exist or neither does. A replay of the same card returns the
stored outcome, with any key-shaped text removed. The fence comes before the
card in that order: principals, the conversation fence, the card, then the
rest.
"""
from __future__ import annotations

from . import approval_needs, approval_scope, credentials, named_rate, policy, repeat_note

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from importlib.metadata import version
from packaging.version import InvalidVersion, Version
from collections.abc import Callable

from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.engine import Connection, Engine

from . import dialect, dimensions, ledger, models as m, plugin_switch
from . import principals as pr
from .common import CellRefusal, Ctx, Refusal, audit, company_ctx, new_id, now
from .contracts import (POLICY_CLASSES, POLICY_ROUTINE, Contract, Result, amount_dicts, check_amount_names,
                        check_card_amounts, no_date_sentence, planned_capability, planned_reply)
from .db import metadata, read_only
from .ledger import _for_share, _for_update
from .plugin_text import say
from .plugins import REGISTRY, ensure_enabled

payment_purpose_recovery = None

PAYMENT_SWITCH_VERSION = "0.0.3"
_PAYMENT_SWITCH_CONTRACTS = frozenset({"record_payment", "reverse_payment", "cancel_invoice"})

VALID_FOR = timedelta(minutes=10)
# The cards whose approval takes the consent lock first, so a consent's commit and its withdrawal of the same route
# run one after the other, each seeing what the other committed.
CONSENT_LOCKED = frozenset({"consent_hosted_model", "withdraw_hosted_consent"})
# A card that waits for another person (its preparer may not approve it) lives as long as a held upload
# (uploads.HOLD), so a receipt's card never outlives its photo. It is parked in its conversation: no other card
# and no later turn of that conversation ends it; its answer, its own life or the recheck at approval does.
WAITING_VALID_FOR = timedelta(hours=24)


def _span_words(life: timedelta) -> str:
    """A card's life in words: whole hours as hours, else whole minutes."""
    seconds = int(life.total_seconds())
    if seconds % 3600 == 0:
        n, unit = seconds // 3600, "hour"
    else:
        n, unit = seconds // 60, "minute"
    return f"{n} {unit}" if n == 1 else f"{n} {unit}s"


# The words of each life, fixed when the module loads: a card's texts name the life it was made with.
_SPAN = {False: _span_words(VALID_FOR), True: _span_words(WAITING_VALID_FOR)}


def life_of(parked: bool) -> timedelta:
    """The life a new card gets: the waiting life for a card that waits for another person, else the short one."""
    return WAITING_VALID_FOR if parked else VALID_FOR


def footer_for(parked: bool) -> str:
    """The validity line a card ends with, naming its own life."""
    return f"Valid {_SPAN[bool(parked)]}. Rechecked before saving."


def expired_text(parked: bool) -> str:
    """What an expired card says, naming its own life."""
    return f"That card expired after {_SPAN[bool(parked)]}. Ask again and I'll prepare a fresh one."


FOOTER = footer_for(False)


def _check_ownership(conversation_id: str | None, ownership_check: Callable[[str], bool] | None) -> None:
    if conversation_id is not None and (ownership_check is None or not ownership_check(conversation_id)):
        raise Refusal("That conversation was not found.", "no_conversation")


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


@dataclass
class Outcome:
    status: str  # card | committed | refused | superseded | expired | declined | invalidated | unknown
    #              | replaced_card_ended (propose's `replaces` found the card already ended)
    text: str
    approval_id: str | None = None
    card: dict | None = None
    operation_key: str | None = None
    figures: list[str] | None = None
    digest: str | None = None
    data: dict = field(default_factory=dict)
    amounts: list[dict] = field(default_factory=list)  # a committed result's amounts, as they cross
    # the numbers of the postings this commit made, set only by the commit itself; None when the outcome is read back
    posted_seqs: tuple[int, ...] | None = None


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _stamp(dt: datetime) -> str:
    return _aware(dt).astimezone(timezone.utc).isoformat(timespec="microseconds")


def impl_version(contract: Contract) -> str:
    """The engine's version and the contract's plugin artifact: a card is bound to the code that previewed it."""
    p = REGISTRY.plugins[REGISTRY.contract_plugin[contract.name]]
    return f"{version('erpclaw-core')}+{(p.artifact_digest or 'core')[:16]}"


def _row_digest(conn: Connection, table: str, key: str) -> str:
    t = metadata.tables[table]
    [pk] = list(t.primary_key.columns)
    row = conn.execute(select(t).where(pk == key)).mappings().first()
    body = None if row is None else {k: (None if v is None else str(v)) for k, v in row.items()}
    return hashlib.sha256(canonical(body).encode()).hexdigest()


def read_set(conn: Connection, contract: Contract, ctx, inp) -> list[list[str]]:
    """The contract's declared read set with each row's digest, sorted (table, then key)."""
    rows = sorted(set(contract.read_set(ctx, inp)))
    return [[t, k, _row_digest(conn, t, k)] for t, k in rows]


def digest(fields: dict) -> str:
    return hashlib.sha256(canonical(fields).encode()).hexdigest()


def _fields(card: dict, args: dict, rs: list, preview: dict) -> dict:
    """Everything the digest covers: every card field except its status and timestamps other than expiry."""
    return {"id": card["id"], "principal": card["principal_id"], "company": card["company_id"],
            "conversation": card["conversation_id"], "contract": card["contract"],
            "contract_version": card["contract_version"], "policy_version": card["policy_version"],
            "impl_version": card["impl_version"], "args": args, "read_set": rs, "preview": preview,
            "nonce": card["nonce"], "operation_key": card["operation_key"], "expires_at": _stamp(card["expires_at"])}


# A stored card without these keys cannot match a dated preview and is re-asked.
BINDING_KEYS = ("business_date", "time_zone")


DATE_SOURCE_MAX = 80  # the longest phrase of the owner's a card quotes as its date's source


def _date_source_line(source: dict, no_date: str) -> list[str]:
    """The card's line for its date source: the owner's phrase as quoted data, never markup; for a write that takes no
    date, `no_date`, its contract's own sentence."""
    if source.get("not_applicable"):
        return ["Date source", f"No date applies: {no_date}"]
    if source.get("default"):
        return ["Date source", "No date was read from your words; the card uses its default date."]
    quoted = source["phrase"].replace("\\", "\\\\").replace("'", "\\'")
    return ["Date source", f"From your words: '{quoted}' ({date.fromisoformat(source['date']):%d %b %Y})"]


def takes_no_date(ctx, inp) -> bool:
    """Whether this write, for this input, takes no date at all (cancelling a draft changes no books): an input model
    says so with its own `takes_no_date(ctx)`; otherwise every input takes a date or its default."""
    own = getattr(inp, "takes_no_date", None)
    return bool(own and own(ctx))


DOCUMENT_CHANGED = "That document has changed since this card was shown; ask again."


def _recheck_date_source(ctx, inp, stored: dict | None) -> dict | None:
    """A stored date source checked against the books now, at approval's recompute and for a fresh card made then:
    a write that now takes no date, or now takes one, or whose date moved, ends the card instead (no fresh card), so
    a card never states a source its document no longer has. The card's other lines are rebuilt from the books."""
    if stored is None:
        return None
    dateless = takes_no_date(ctx, inp)
    same = (stored == {"not_applicable": True}) == dateless and (
        "phrase" not in stored or getattr(inp, "date", None) == date.fromisoformat(stored["date"]))
    if not same:
        raise Refusal(DOCUMENT_CHANGED, "document_changed")
    return stored


def check_date_source(ctx, contract: Contract, inp, source: dict, owner_words: str | None) -> None:
    """A card's date source, checked by the engine before any card exists: exactly one of its three forms, a phrase
    in the owner's own words and within its cap, a real date equal to the card's own, and "not applicable" exactly
    when the write takes no date."""
    bad = Refusal("That date source can't go on a card.", "date_source_invalid")
    dateless = takes_no_date(ctx, inp)
    if source in ({"default": True}, {"not_applicable": True}):
        if (source == {"not_applicable": True}) != dateless:
            raise bad
        return
    if set(source) != {"phrase", "date"} or dateless or not isinstance(source["phrase"], str) \
            or not isinstance(source["date"], str):
        raise bad
    phrase = source["phrase"]
    if not phrase.strip() or len(phrase) > DATE_SOURCE_MAX or phrase.lower() not in (owner_words or "").lower():
        raise bad
    try:
        said = date.fromisoformat(source["date"])
    except ValueError:
        raise bad from None
    if getattr(inp, "date", None) != said:  # the date the card itself carries
        raise bad


#: Where the name finders leave their notes (`masters.match_noted`): the card takes them out.
READ_AS = "read_as"
#: Free text fields: a name the card read is never looked for in them.
FREE_TEXT_FIELDS = frozenset({"note", "memo", "reason", "description"})
#: A field named after a kind of record, with the kinds of note it may carry: a supplier's note never stands on
#: a customer field.
KIND_FIELDS = {"customer": {"customer"}, "supplier": {"supplier"}, "party": {"customer", "supplier"},
               "item": {"item"}, "account": {"account"}, "tax": {"tax"}, "warehouse": {"warehouse"}}


def _text_fields(value, path: str = ""):
    """(dotted path, text) for each text of a request's fields, free text left out; list members by index."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if str(key) not in FREE_TEXT_FIELDS:
                yield from _text_fields(inner, f"{path}.{key}" if path else str(key))
    elif isinstance(value, (list, tuple)):
        for index, inner in enumerate(value):
            yield from _text_fields(inner, f"{path}.{index}" if path else str(index))
    elif isinstance(value, str) and path:
        yield path, value


def _read_as_rows(inp, notes: list[dict], filled: list[dict]) -> list[dict]:
    """One `filled_in` row (why `read_as`) for each note, on the fields of the request that hold its text, so the
    card says "You said Smith. In the books: Smith & Sons." A field whose name is the kind of the note goes first;
    a field named after another kind of record never takes it; a field the card already explains as read is left
    as it is. A request that is no input model, or a name the contract looked up for itself, makes no row."""
    if not notes or not isinstance(inp, BaseModel):
        return []
    try:
        texts = list(_text_fields(inp.model_dump(mode="json")))
    except Exception:
        return []
    taken = {row.get("field") for row in filled if row.get("why") == "read_as"}
    rows, seen = [], set()
    for note in notes:
        key = (note["what"], note["said"], note["name"])
        if key in seen:
            continue
        seen.add(key)
        said = note["said"].strip()
        paths = [p for p, text in texts if text.strip() == said and p not in taken
                 and note["what"] in KIND_FIELDS.get(p.split(".")[-1], {note["what"]})]
        own = [p for p in paths if p.split(".")[-1] == note["what"]]
        for path in own or paths:
            taken.add(path)
        if own or paths:  # one row for the note, on its first field: the card stays small
            rows.append({"field": (own or paths)[0], "value": note["name"], "why": "read_as", "text": note["text"]})
    return rows


#: The Company line of a card made while the company is still in setup (the hosted-model consent card).
PENDING_COMPANY_LINE = "Not set up yet"


def _preview(ctx, contract: Contract, inp, date_source: dict | None = None, *,
             principal_id: str | None = None) -> dict:
    """The card the owner sees: the contract's preview, with the company first and the validity footer last,
    and its date's source last among its lines when the assistant drafted it. With a preparer, a repeat of a
    change that posted for them in the last 30 minutes is noted as a warning, inside the digest. When the preview
    states what its approver needs, the card keeps it under `needs`, inside the digest."""
    ctx.extra.pop(READ_AS, None)  # a note of an earlier lookup is never this card's
    ctx.extra.pop(named_rate.KEY, None)  # nor a rate an earlier preview took
    preview = contract.preview(ctx, inp)
    notes = ctx.extra.pop(READ_AS, [])
    card = preview.card.as_dict()
    read_as = _read_as_rows(inp, notes, card.get("filled_in") or [])
    if read_as:
        card["filled_in"] = [*(card.get("filled_in") or []), *read_as]
    if (contract.name == "switch_off_plugin"
            and plugin_switch.books_view_needed(ctx.conn, contract.name, inp.model_dump())):
        preparer_id = ctx.extra.get("preparer_id")
        if preparer_id is not None:
            plugin_switch.require_books_view(ctx.conn, pr.by_id(ctx.conn, preparer_id))
        card["books_view"] = True
    # A company still in setup has no name yet: its hosted-model consent card says so (the setup card names the
    # company it sets up).
    company = ctx.company_name if ctx.company_name is not None else PENDING_COMPANY_LINE
    card["lines"] = [["Company", company], *[list(x) for x in card["lines"]]]
    footer = card["footer"]
    card["currency"] = ctx.currency  # the books' functional currency; each amount names its own
    card["amounts"] = [{**a, "index": a["index"] + 1} if a["where"] == "lines" else a for a in card["amounts"]]
    if date_source is not None:  # at the end: no money index moves, and the line carries none
        card["date_source"] = date_source
        card["lines"].append(_date_source_line(date_source, no_date_sentence(contract)))
    needs = getattr(preview, "needs", None)
    stated = None if approval_needs.is_empty(needs) else approval_needs.to_card(needs, ctx.currency)
    # a rate the person named: the card asks, warns when it is far from the stored rate, and its amount for a rule
    # is the higher of the two. Before the repeat note, which the approval adds back last.
    stated, rate_class = named_rate.apply(ctx, contract, inp, card, stated)
    if principal_id is not None:
        try:
            note = repeat_note.repeat_warning(ctx, principal_id=principal_id,
                                              contract_name=contract.name, inp=inp)
        except Exception:
            note = None
        finally:
            ctx.extra.pop(READ_AS, None)  # the lookups of an old card make no note on this one
        if note:
            card["warnings"] = [*card.get("warnings", []), note]
    check_card_amounts(card)  # a card whose amounts disagree with what the owner reads is never stored or shown
    if not takes_no_date(ctx, inp):
        card["business_date"] = ctx.today.isoformat()
        card["time_zone"] = ctx.extra.get("time_zone")
    if stated is not None:
        preparer_id = ctx.extra.get("preparer_id")
        if preparer_id is not None and stated is not None and "amount" in stated and "approvers" not in stated:
            filled = approval_needs.ask_slot(ctx, contract.name, stated["amount"], ctx.currency, preparer_id)
            if filled is not None:
                approvers, waits_for = filled
                stated = {**stated, "approvers": sorted(approvers), "waits_for": waits_for}
        if stated is not None:
            card[approval_needs.CARD_KEY] = stated
    own_class = getattr(preview, "policy_class", None)
    if own_class is not None and own_class not in POLICY_CLASSES:
        raise RuntimeError(f"the preview of {contract.name} names policy class {own_class!r}")
    if rate_class is not None and own_class in (None, POLICY_ROUTINE):
        own_class = rate_class
    if own_class is not None:  # beside `needs`, inside the digest: a field made this card ask
        card["policy_class"] = own_class
    # the validity line last: a card that waits for another person names its waiting life. At approval the stored
    # card's own mark decides (`card_parked`), so the recomputed card says what the shown card said.
    parked = ctx.extra.get("card_parked")
    if parked is None:
        parked = waits_for_another(ctx.conn, ctx.extra.get("preparer_id"), ctx.company_id, contract.name,
                                   card.get(approval_needs.CARD_KEY))
    card["footer"] = (footer + " " if footer else "") + footer_for(parked)
    return card


def waits_for_another(conn: Connection, preparer_id: str | None, company_id: str, contract_name: str,
                      needs: dict | None) -> bool:
    """Whether a card waits for a person other than its preparer: the preparer may not approve it (missing its
    rights or its stated rights, or outside its stated approvers). A card with no preparer waits for no one."""
    if preparer_id is None:
        return False
    return not approval_needs.may_approve(conn, preparer_id, company_id, contract_name, needs)


def _owner(conn: Connection) -> dict:
    return pr.owner(conn)


def _not_a_write(contract: Contract) -> None:
    raise Refusal(say("not_a_write"), "not_a_write")


def _write_contract(contract: Contract) -> None:
    if contract.planned:  # switched off until its release
        raise Refusal(planned_reply(contract), "planned", capability=planned_capability(contract))
    if contract.effect == "read" or contract.read_set is None:
        _not_a_write(contract)


GONE = {"expired": expired_text(False),
        "invalidated": "That card was made before a change to who may do what, so it can no longer be approved. "
                       "Ask again for a fresh one.",
        "declined": "That card was declined; nothing was saved.",
        "superseded": "That card was replaced by a newer one; nothing was saved from it."}
ENDED = "That card belonged to a request that has ended; nothing was saved."


def _gone(status: str, card: dict, default: str | None = None) -> str:
    """What an ended card says: an expired card names its own life; any other end, its fixed words."""
    if status == "expired":
        return expired_text(bool(card.get("parked")))
    return GONE[status] if default is None else GONE.get(status, default)
FRESH = "Something changed since that card was made, so nothing was saved. Here is a fresh card."


def _display_record(record: dict) -> dict:
    """A record as stored or replayed: its strings lose any key-shaped text, then each value is screened."""
    decoded = json.loads(canonical(record))
    if credentials.check(decoded) is None:
        return record
    return credentials.screen(credentials.strip_keys(decoded))


def _decision(status: str, text: str, refusal: Refusal | None = None, fresh_approval_id: str | None = None,
              note: str | None = None) -> str:
    """What ended a card without a commit: a refusal keeps its code, options and complete data (a
    question's field, id and choices with their references), so a repeat restores the question exactly."""
    d = {"status": status, "text": text}
    if refusal is not None:
        d |= refusal_data(refusal)
    if note:
        d["note"] = note
    if fresh_approval_id:
        d["fresh_approval_id"] = fresh_approval_id
    return canonical({"status": status, **_display_record(d)})


def _end(conn: Connection, approval_id: str, status: str, decision: str, unclaim: bool = False) -> bool:
    """End a pending card with its decision; a conditional update, so it ends a card at most once. `unclaim` ends a
    card whose claim this transaction holds (consumed, not yet committed): it was never approved."""
    a = m.approval
    if unclaim:
        res = conn.execute(update(a).where(a.c.id == approval_id, a.c.status == "consumed").values(
            status=status, decided_at=now(), decision_json=decision, approved_by=None, approver_grants_version=None))
    else:
        res = conn.execute(update(a).where(a.c.id == approval_id, a.c.status == "pending").values(
            status=status, decided_at=now(), decision_json=decision))
    return res.rowcount == 1


def end_waiting_consent_cards(conn: Connection, company_id: str, route: dict, text: str, *,
                              same_digest: bool = False, older: bool = False) -> None:
    """End the waiting grants for this connection while a withdrawal, or a Yes on another grant, holds the consent
    lock. A withdrawal ends every grant of the connection, whatever its words: a Yes on one must not make the
    consent live again. A Yes (`same_digest`) ends the grants of its own route digest, the ones its consent
    covers: they are not needed any more. With `older` it also ends the grants of the connection whose words are
    older than its own, with the words of an older card: they can never be approved."""
    from .hosted_consent import older_words_refusal, words_older

    a = m.approval
    keys = ("profile_name", "provider", "model_id", "endpoint_host")
    rows = conn.execute(select(a.c.id, a.c.args_json).where(
        a.c.company_id == company_id, a.c.contract == "consent_hosted_model", a.c.status == "pending"))
    for approval_id, args_json in rows:
        args = json.loads(args_json)
        if not all(args.get(key) == route[key] for key in keys):
            continue
        if not same_digest or args.get("route_digest") == route["route_digest"]:
            _end(conn, approval_id, "superseded", _decision("superseded", text))
        elif older and words_older(args.get("wording_version"), route["wording_version"]):
            refusal = older_words_refusal()
            _end(conn, approval_id, "superseded", _decision("superseded", refusal.message, refusal))


def _card_rights(action: str, usual: str) -> tuple[str, ...]:
    if action == "withdraw_hosted_consent":
        return pr.rights_to_approve("consent_hosted_model")
    return (usual,)


def _lock_consent(conn: Connection, contract: Contract) -> None:
    if contract.name in CONSENT_LOCKED:
        dialect.read_committed_isolation(conn)
        dialect.consent_lock(conn)


def _fence_row(conn: Connection, conversation_id: str, *, share: bool, lock: bool = True) -> dict | None:
    """The conversation's fence row, locked FOR SHARE or FOR UPDATE; unlocked only where a read-only transaction
    shows a card (PostgreSQL takes no row lock in one)."""
    q = select(m.conversation_fence).where(m.conversation_fence.c.conversation_id == conversation_id)
    if lock:
        q = _for_share(conn, q) if share else _for_update(conn, q)
    row = conn.execute(q).mappings().first()
    return dict(row) if row else None


def _token_is_live(fence: dict | None, token: str) -> bool:
    return fence is not None and fence["live_token"] is not None and hmac.compare_digest(fence["live_token"], token)


def _fenced_live(conn: Connection, card: dict, lock: bool = True) -> bool:
    """A card is shown or approved only if it has no token, or its token is its conversation's live one."""
    token = card.get("request_card_token")
    if not token:
        return True
    return _token_is_live(_fence_row(conn, card["conversation_id"], share=True, lock=lock), token)


@dataclass
class Activation:
    status: str  # active | stale
    generation: int  # the fence's generation after the call: the turn's when active, the row's when stale
    set_aside: list[str] = field(default_factory=list)  # pending cards of other tokens, superseded


class _Stale(Exception):
    def __init__(self, generation: int):
        self.generation = generation


def _activate(engine: Engine, conversation_id: str, company_id: str, generation: int, token: str) -> Activation:
    """Set the conversation's fence to this turn's generation and token, only if the generation is higher than the
    fence's (a compare-and-set), superseding in the same transaction every pending card of the
    conversation whose token is not this one, except a parked card (it waits for another person). A stale
    generation changes nothing and returns the fence's."""
    if not token:
        raise ValueError("an activation needs a request token")
    try:
        with engine.begin() as conn:
            conn.execute(dialect.insert_on_conflict_do_nothing(
                conn, m.conversation_fence, index_elements=["conversation_id"]).values(
                conversation_id=conversation_id, company_id=company_id, generation=0, live_token=None,
                updated_at=now()))
            fence = _fence_row(conn, conversation_id, share=False)
            if fence["company_id"] != company_id:
                raise Refusal("That conversation belongs to another company.", "fence_company")
            if generation <= fence["generation"]:
                raise _Stale(fence["generation"])  # rolls back: a failed activation writes nothing
            a = m.approval
            # a card parked for another person: no turn of its conversation ends it
            others = conn.execute(_for_update(conn, select(a.c.id).where(
                a.c.conversation_id == conversation_id, a.c.status == "pending", a.c.parked.is_(False),
                a.c.request_card_token.is_distinct_from(token)).order_by(a.c.id))).scalars().all()
            for aid in others:
                _end(conn, aid, "superseded", _decision("superseded", ENDED))
            conn.execute(update(m.conversation_fence).where(
                m.conversation_fence.c.conversation_id == conversation_id,
                m.conversation_fence.c.generation < generation).values(
                generation=generation, live_token=token, updated_at=now()))
    except _Stale as st:
        return Activation("stale", st.generation)
    return Activation("active", generation, list(others))


def _end_request(engine: Engine, conversation_id: str, generation: int, token: str) -> bool:
    """A request ended: its token is no longer live, at the same generation. Only the fence's own generation and
    token can end it; anything else changes nothing."""
    with engine.begin() as conn:
        fence = _fence_row(conn, conversation_id, share=False)
        if fence is None or fence["generation"] != generation or not _token_is_live(fence, token):
            return False
        conn.execute(update(m.conversation_fence).where(
            m.conversation_fence.c.conversation_id == conversation_id).values(live_token=None, updated_at=now()))
    return True


def set_aside(engine: Engine, conversation_id: str, token: str, approval_id: str, text: str,
              refusal: Refusal | None = None, *, ownership_check: Callable[[str], bool] | None = None) -> Outcome:
    """A turn that ends with a question, a confirm, a refusal or an answer while a card is pending sets that card
    aside: superseded, with the turn's own decision stored (its question's code, options and choices, or its text),
    so a repeated approval returns that decision. Under the turn's live token, and only while the card is still
    pending, in the lock order fence, then card; an approval that won the card's row is reported, never undone."""
    _check_ownership(conversation_id, ownership_check)
    with engine.begin() as conn:
        if not token or not _token_is_live(_fence_row(conn, conversation_id, share=True), token):
            raise Refusal("That request has ended; ask again.", "fenced")
        row = conn.execute(_for_update(conn, select(m.approval).where(m.approval.c.id == approval_id))
                           ).mappings().first()
        if row is None or row["conversation_id"] != conversation_id \
                or (row["request_card_token"] and row["request_card_token"] != token):
            raise Refusal("That card isn't part of this conversation; nothing was changed.", "replaces_mismatch")
        a = dict(row)
        if a["status"] == "pending":  # expired or invalidated untouched: it ends as that now
            now_status = _status_now(conn, a)
            if now_status != "pending":
                _end(conn, a["id"], now_status, _decision(now_status, _gone(now_status, a)))
                a["status"] = now_status
        if a["status"] == "pending":
            _end(conn, a["id"], "superseded", _decision("superseded", text, refusal))
            return Outcome("set_aside", credentials.shown_text(text, "card 1"), a["id"], data={"title": _title(a)})
        ended = _ended_text(conn, a)
    return Outcome("replaced_card_ended", ended, approval_id,
                   data={"predecessor": {"approval_id": approval_id, "status": a["status"]}})


def _title(card: dict) -> str:
    title = json.loads(card["card_json"]).get("title") or card["contract"].replace("_", " ")
    return credentials.shown_text(title, "card 1")


def _ended_text(conn: Connection, a: dict) -> str:
    """What happened to a card that `replaces` found already ended, in the owner's words."""
    if a["status"] == "consumed":
        o = conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == a["operation_key"])
                         ).mappings().first()
        r = _display_record(json.loads(o["result_json"])) if o else {}
        if o is not None and o["status"] == "committed":
            return f"That card was already approved: {r.get('text') or 'it was saved.'} Your change wasn't applied."
        return f"That card was already approved, and {r.get('text') or 'nothing was saved.'} Your change wasn't applied."
    return f"{_gone(a['status'], a, 'That card can no longer be approved.')} Your change wasn't applied."


def _require_person_call() -> None:
    if approval_scope.running_app() is not None:
        raise Refusal(say("plugin_boundary_failed"), "forbidden")


def propose(engine: Engine, contract: Contract, args: dict, conversation_id: str | None = None,
            principal: dict | None = None, company_id: str | None = None, request_card_token: str | None = None,
            replaces: str | None = None, date_source: dict | None = None, owner_words: str | None = None,
            *, ownership_check: Callable[[str], bool] | None = None,
            business_date: date | None = None, waits_on_page: bool = False) -> Outcome:
    """Build the exact preview and its read set and store a pending card; writes no business row. Needs `draft`.
    In a conversation the new card supersedes the conversation's pending card, whatever its operation, and names it
    in `data["set_aside"]`; a person ends only that person's card: while another person's card still waits there, the
    conversation is not this person's (`no_conversation`) and nothing changes. A parked card (one that waits for
    another person to approve it) is never ended here: the new card is made beside it. With a request token the
    conversation's fence must hold it live. With `replaces`, the named card must be this conversation's and still
    pending, else no card is made and its outcome is returned; the new card takes the named card's token, if it has
    one, and passes that token's fence. The fence and the named card are checked before the preview. While the company is pending (`init --own-books`),
    only setup and hosted-model consent changes are accepted: the consent card may show before setup, so nothing
    goes to a model's provider before the person approves."""
    _require_person_call()
    _check_ownership(conversation_id, ownership_check)
    from .core_contracts import SETUP, say as own_books_say

    if contract.name != SETUP and contract.name not in CONSENT_LOCKED:
        with read_only(engine) as conn:
            q = select(m.company.c.id).where(m.company.c.status == "pending")
            if conn.execute(q.where(m.company.c.id == company_id) if company_id else q).first() is not None:
                raise Refusal(own_books_say("books_not_set_up"), "books_not_set_up")
    return _propose(engine, contract, args, conversation_id, principal, company_id, request_card_token, replaces,
                    date_source=date_source, owner_words=owner_words, business_date=business_date,
                    waits_on_page=waits_on_page)


def _propose(engine: Engine, contract: Contract, args: dict, conversation_id: str | None, principal: dict | None,
             company_id: str | None, token: str | None, replaces: str | None, stale_of: dict | None = None,
             date_source: dict | None = None, owner_words: str | None = None,
             business_date: date | None = None, waits_on_page: bool = False) -> Outcome:
    """`stale_of` is approve's stale path: the fresh card replaces that card, which the engine itself chose,
    inherits its token and passes the fence like any tokened proposal. `waits_on_page`: the asking call cannot show
    the card to its preparer, so it waits for that person on its page and is parked with the waiting life."""
    credentials.refuse([args, owner_words])
    registered = REGISTRY.contracts.get(contract.name)
    if registered is None:
        _not_a_write(contract)
    _write_contract(registered)
    _write_contract(contract)
    if token and conversation_id is None:
        raise ValueError("a request token needs a conversation")
    with approval_scope._running_as(REGISTRY.contract_plugin[contract.name]):
        inp = contract.input_model.model_validate(args)
        norm = inp.model_dump(mode="json")
    credentials.refuse(norm)
    with engine.begin() as conn:
        _lock_consent(conn, contract)
        if contract.name == "withdraw_hosted_consent" and not dialect.can_withdraw_consent(conn):
            from .consent_withdrawal import TEXT as WITHDRAW_TEXT

            raise Refusal(WITHDRAW_TEXT["upgrade"], "upgrade_needed")
        who = principal or _owner(conn)
        ctx = company_ctx(conn, company_id=company_id, business_date=business_date)
        who = pr.by_id(conn, who["id"])
        if credentials.check(who["name"]):
            raise Refusal("The preparer of card 1 has a name shaped like a key.", "credential_refused")
        ctx.extra["preparer_id"] = who["id"]
        if waits_on_page:  # the card's footer names the waiting life it is made with
            ctx.extra["card_parked"] = True
        pr.require(conn, who, ctx.company_id, *_card_rights(contract.name, "draft"))
        if plugin_switch.books_view_needed(conn, contract.name, norm):
            plugin_switch.require_books_view(conn, who)
        ensure_enabled(conn, REGISTRY.contract_plugin[contract.name], contract.name)
        pred_id = replaces or (stale_of or {}).get("id")
        if replaces is not None:
            # its scope first, from columns never updated: the same reply whatever the reason, so nothing of another
            # conversation's card is disclosed
            row = conn.execute(select(m.approval.c.company_id, m.approval.c.conversation_id,
                                      m.approval.c.request_card_token).where(m.approval.c.id == replaces)).first()
            if row is None or row.company_id != ctx.company_id or conversation_id is None \
                    or row.conversation_id != conversation_id or (token and row.request_card_token
                                                                  and row.request_card_token != token):
                raise Refusal("That card isn't part of this conversation; nothing was changed.", "replaces_mismatch")
            token = row.request_card_token or token  # a replacement inherits its predecessor's token
        # the lock order: the conversation's fence, then the predecessor card, then the conversation's pending card;
        # all before the preview, so a card that already ended is reported as it ended, never re-previewed
        if token and not _token_is_live(_fence_row(conn, conversation_id, share=True), token):
            if stale_of is None:
                raise Refusal("That request has ended; ask again.", "fenced")
            _end(conn, stale_of["id"], "superseded", _decision("superseded", ENDED))
            return Outcome("superseded", ENDED, stale_of["id"])
        pred = None
        if pred_id is not None:
            pred = dict(conn.execute(_for_update(conn, select(m.approval).where(m.approval.c.id == pred_id)))
                        .mappings().one())
            if replaces is not None and pred["status"] == "pending":  # expired or invalidated untouched: it ends now
                status = _status_now(conn, pred)
                if status != "pending":
                    _end(conn, pred["id"], status, _decision(status, _gone(status, pred)))
                    pred["status"] = status
            if pred["status"] != "pending":
                if stale_of is not None:  # claimed or ended meanwhile: its own outcome, after this transaction
                    return Outcome("ended", "", pred["id"])
                text = _ended_text(conn, pred)
                return Outcome("replaced_card_ended", text, pred["id"],
                               data={"predecessor": {"approval_id": pred["id"], "status": pred["status"]}})
        with approval_scope._running_as(REGISTRY.contract_plugin[contract.name], company_id=ctx.company_id):
            if stale_of is not None:  # a fresh card keeps the date source the owner was shown, if the books still agree
                date_source = _recheck_date_source(ctx, inp, json.loads(stale_of["card_json"]).get("date_source"))
            elif date_source is not None:
                check_date_source(ctx, contract, inp, date_source, owner_words)
            if contract.name == "withdraw_hosted_consent":
                from .consent_withdrawal import bind_selection

                inp = bind_selection(ctx, inp)
                norm = inp.model_dump(mode="json")
            preview = _preview(ctx, contract, inp, date_source, principal_id=who["id"])
        approval_needs.check_at_propose(conn, contract.name, preview.get(approval_needs.CARD_KEY))
        credentials.screen(preview, reject=True)
        rs = read_set(conn, contract, ctx, inp)
        new = new_id()
        set_aside = None
        if stale_of is not None:
            _end(conn, pred["id"], "superseded", _decision("superseded", FRESH, fresh_approval_id=new))
        parked = waits_on_page or waits_for_another(conn, who["id"], ctx.company_id, contract.name,
                                                    preview.get(approval_needs.CARD_KEY))
        if conversation_id is not None:  # one pending card per conversation, whatever its operation
            # A card parked for another person is outside the one: the new card is made beside it,
            # and only its answer, its own life or the recheck at approval ends it.
            a = m.approval
            for row in conn.execute(_for_update(conn, select(a).where(
                    a.c.conversation_id == conversation_id, a.c.status == "pending",
                    a.c.parked.is_(False)).order_by(a.c.id))).mappings().all():
                if row["principal_id"] != who["id"]:
                    # a conversation id is no sign-in: a person ends only that person's waiting cards; another
                    # person's card that still waits makes the conversation not this person's, and nothing changes
                    gone = _status_now(conn, dict(row))
                    if gone == "pending":
                        raise Refusal("That conversation was not found.", "no_conversation")
                    _end(conn, row["id"], gone, _decision(gone, _gone(gone, row)))
                    continue
                _end(conn, row["id"], "superseded", _decision("superseded", GONE["superseded"]))
                set_aside = {"approval_id": row["id"], "title": _title(row)}
        change_pred_id = None
        if conversation_id is not None and set_aside is None and pred is None:
            # no waiting card ended: the next card after a change asked still says it replaces the old one, once
            prior = conn.execute(select(
                m.approval.c.id, m.approval.c.status, m.approval.c.decision_json).where(
                m.approval.c.conversation_id == conversation_id).order_by(
                m.approval.c.created_at.desc(), m.approval.c.id.desc()).limit(1)).mappings().first()
            if prior is not None and prior["status"] == "declined" and prior["decision_json"]:
                try:
                    kept = json.loads(prior["decision_json"])
                except ValueError:
                    kept = {}
                if isinstance(kept, dict) and kept.get("note"):
                    change_pred_id = prior["id"]
        p = REGISTRY.plugins[REGISTRY.contract_plugin[contract.name]]
        card = {"id": new, "principal_id": who["id"], "company_id": ctx.company_id,
                "conversation_id": conversation_id, "contract": contract.name, "contract_version": p.version,
                "policy_version": who["grants_version"], "impl_version": impl_version(contract),
                "nonce": secrets.token_hex(16), "operation_key": new_id(),
                "expires_at": now() + life_of(parked)}
        bound = _fields(card, norm, rs, preview)
        credentials.screen([bound, token], reject=True)
        d = digest(bound)
        conn.execute(m.approval.insert().values(
            **card, args_json=canonical(norm), read_set_json=canonical(rs), card_json=canonical(preview), digest=d,
            status="pending", created_at=now(), request_card_token=token, parked=parked))
    data = {}
    if set_aside:
        data["set_aside"] = set_aside
    if pred is not None or set_aside:
        data["replaces"] = pred["id"] if pred is not None else set_aside["approval_id"]
    elif change_pred_id is not None:
        data["replaces"] = change_pred_id
    return Outcome("card", preview["title"], card["id"], preview, card["operation_key"], digest=d, data=data)


def card_events(o: Outcome) -> list[dict]:
    """A proposal's events: the notice naming a card it set aside, then its card with
    the card it replaced; a proposal that made no card, what happened instead."""
    if o.card is None:
        return [{"type": "refused", "code": credentials.screen(o.status, "card 1"),
                 "text": credentials.screen(o.text, "card 1")}]
    ev = []
    if o.data.get("set_aside"):
        title = credentials.screen(o.data["set_aside"].get("title") or "", "card 1")
        ev.append({"type": "notice", "code": "card_set_aside",
                   "text": f"Your pending card ({title}) was set aside; nothing was saved "
                           "from it."})
    card = {"type": "card", "approval_id": credentials.screen(o.approval_id, "card 1"),
            "digest": credentials.screen(o.digest, "card 1"),
            "card": credentials.screen(o.card, "card 1")}
    if o.data.get("replaces"):
        card["replaces"] = credentials.screen(o.data["replaces"], "card 1")
    return [*ev, card]


def _card(conn: Connection, approval_id: str) -> dict:
    row = conn.execute(select(m.approval).where(m.approval.c.id == approval_id)).mappings().first()
    if row is None:
        raise Refusal("That approval card does not exist.", "no_card")
    return dict(row)


def _status_now(conn: Connection, a: dict) -> str:
    """A card's live status, writing nothing: a pending card is expired past its time, invalidated when its drafter's
    grants changed since (lazy invalidation)."""
    if a["status"] != "pending":
        return a["status"]
    drafter = pr.by_id(conn, a["principal_id"])
    return ("expired" if now() >= _aware(a["expires_at"]) else
            "invalidated" if drafter["grants_version"] != a["policy_version"] or drafter["disabled"] else "pending")


def _touch(engine: Engine, a: dict) -> str:
    """A pending card's live status, recorded with its decision the first time it is touched."""
    if a["status"] != "pending":
        return a["status"]
    with read_only(engine) as conn:
        status = _status_now(conn, a)
    if status != "pending":
        with engine.begin() as conn:
            _end(conn, a["id"], status, _decision(status, _gone(status, a)))
    return status


def decline(engine: Engine, approval_id: str, principal: dict | None = None, *,
            ownership_check: Callable[[str], bool] | None = None, note: str | None = None) -> Outcome:
    """Any principal with `draft` or `approve` on the card's company; writes no business row. A note ends the card
    as a change asked: the conversation's next card says it replaces this one, exactly once."""
    with read_only(engine) as conn:
        a = _card(conn, approval_id)
        _check_ownership(a["conversation_id"], ownership_check)
        who = pr.by_id(conn, (principal or _owner(conn))["id"])
        if who["disabled"] or not (pr.holds(conn, who["id"], a["company_id"], "draft")
                                   or pr.holds(conn, who["id"], a["company_id"], "approve")):
            raise Refusal("You may not decline cards in this company.", "forbidden")
    status = _touch(engine, a)
    if status != "pending":
        return Outcome(status, _gone(status, a, f"That card is {status}."), approval_id)
    with engine.begin() as conn:
        done = _end(conn, approval_id, "declined", _decision("declined", GONE["declined"], note=note))
    if not done:
        return Outcome("unknown", "That card is no longer waiting for a decision.", approval_id)
    getattr(engine, "_erpclaw_decision_emit", lambda *args: None)(a["conversation_id"], approval_id, "declined")
    return Outcome("declined", "Not saved. Nothing changed in your books.", approval_id)


reject = decline  # the pilot's name


class _Changed(Exception):
    pass


class _NotClaimed(Exception):
    pass


class _Invalid(Exception):
    pass


def _lock_read_set(conn: Connection, ctx, rs: list) -> None:
    """Lock in the one order: the chain head, the fiscal years and periods of the read
    set (periods by start date), then its document rows the runtime role may change, by table then id. Rows of
    tables it may not change (company, party, item) are compared by digest only."""
    if "opening_batch_number" in ctx.extra:
        from .opening_position import _batch_number

        ctx.extra["opening_batch_number"] = _batch_number(ctx)
    ledger.lock_chain(ctx)
    periods = [k for t, k, _ in rs if t == "fiscal_period"]
    if periods:
        fp, fy = m.fiscal_period, m.fiscal_year
        years = sorted(set(conn.execute(select(fp.c.fiscal_year_id).where(fp.c.id.in_(periods))).scalars()))
        for y in years:
            conn.execute(ledger.for_update(ctx, select(fy.c.id).where(fy.c.id == y))).all()
        conn.execute(ledger.for_update(ctx, select(fp.c.id).where(fp.c.id.in_(periods)).order_by(fp.c.start_date))).all()
    for t, k, _ in rs:
        if t in ("fiscal_period", "fiscal_year", "posting_chain_head"):
            continue
        table = metadata.tables[t]
        if table.info["runtime"].update:
            [pk] = list(table.primary_key.columns)
            conn.execute(ledger.for_update(ctx, select(pk).where(pk == k))).all()  # read-set lock


def conversation_of(engine: Engine, approval_id: str) -> str | None:
    """The conversation a card was proposed in (its outcome is noted there, whatever conversation a caller names)."""
    with read_only(engine) as conn:
        row = conn.execute(select(m.approval.c.conversation_id).where(m.approval.c.id == approval_id)).first()
    return row[0] if row else None


def refusal_data(r: Refusal) -> dict:
    """What an outcome keeps of a refusal: its code, its options and its data (a question's field, question id and
    choices), so a question reaches the owner as the engine's question on every path; and the catalogue id of
    what it refused, when that is not offered."""
    out = {"code": r.code, "options": list(r.options), "data": dict(r.data)}
    if r.capability:
        out["capability"] = r.capability
    return out


def _screened_refusal_data(record: dict) -> dict:
    """A stored refusal's code, options, data and capability, without their key-shaped text. A code that is not a
    plain code is left out."""
    kept = {k: record[k] for k in ("code", "options", "data", "capability") if k in record}
    code = kept.get("code")
    if "code" in kept and not (isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_-]*", code)
                               and not credentials.check(code)):
        del kept["code"]
    safe = _display_record(kept)
    return {k: safe[k] for k in kept if k in safe}


def _ended(approval_id: str, r: Refusal) -> Outcome:
    """A card that can no longer be approved as it stands: superseded, nothing saved, the refusal's code, options
    and data kept, so a question reaches the owner as the engine's question."""
    text = f"Something changed since that card was made, so nothing was saved: {r.message}"
    return Outcome("superseded", credentials.shown_text(text, "field 1"), approval_id,
                   data=_screened_refusal_data(refusal_data(r)))


def _end_before_claim(engine: Engine, a, r: Refusal, seen: dict, ownership_check, as_is: bool = False) -> Outcome:
    """End a pending card refused before its claim (its operation switched off as planned, or, `as_is`, with the
    refusal's own words: a consent card of older words): a conditional update; if it loses, the card was claimed
    meanwhile, and its current outcome is returned."""
    ended = Outcome("superseded", r.message, a["id"], data=_screened_refusal_data(refusal_data(r))) if as_is \
        else _ended(a["id"], r)
    with engine.begin() as conn:
        done = _end(conn, a["id"], "superseded", _decision("superseded", ended.text, r))
    if done:
        return ended
    with read_only(engine) as conn:
        now_card = _card(conn, a["id"])
    if now_card["status"] == "consumed":
        return read_back(engine, a["operation_key"], seen, ownership_check=ownership_check)
    return Outcome(now_card["status"], _gone(now_card["status"], now_card, "That card can no longer be approved."),
                   a["id"])


def committing(ctx: Ctx) -> str | None:
    """Name the current live Core approval; the returned ID is ordinary data, not authority."""
    return approval_scope.committing(ctx)


def approver(ctx: Ctx) -> dict | None:
    """The principal who approves the current live commit, from the claimed card's id, never by name; None
    outside a commit. The row is the approving person as the approval holds them, so a rename between the
    card and the approval changes nothing."""
    aid = committing(ctx)
    if aid is None:
        return None
    pid = ctx.conn.execute(select(m.approval.c.approved_by).where(m.approval.c.id == aid)).scalar_one_or_none()
    if pid is None:
        return None
    return pr.by_id(ctx.conn, pid)


def _decoded_card(card_json: str) -> dict:
    """A stored card as data. One too deep to decode is refused, as any card the key check cannot read whole."""
    try:
        return json.loads(card_json)
    except RecursionError:
        pass  # refused outside the handler, so the refusal carries nothing of the card
    raise Refusal(credentials.CREDENTIAL_REFUSED, "credential_refused")


def approve(engine: Engine, approval_id: str, digest_sent: str | None, principal: dict | None = None,
            actor: str = "owner", *, ownership_check: Callable[[str], bool] | None = None,
            open_mode: bool = False, policy_post: bool = False) -> Outcome:
    """Approve and commit in one transaction. `principal` is the authenticated approver as seen at
    authentication (its grants_version is rechecked under lock); the owner when called in-process.
    `actor` is the approving person's name as the caller saw it; the commit runs as the approving
    person's current name instead (`ctx.actor`), so a rename between sign-in and approval changes
    nothing. In the open mode (`open_mode`) the commit's audit row also carries the mark in its
    own field of its detail (`open_mode`), in the same transaction.

    A policy post (`policy_post`, only from the door, for a card it has just made within the owner's limit) takes
    this same path: the digest, the card's life, the grants versions, the claim, the locks, the recheck and the
    outcome all stay. It skips only the check of who may approve, so the acting person approves their own routine
    card even without the approve right. Its audit row carries the policy mark, and its outcome the policy words."""
    _require_person_call()
    business_date = None
    with read_only(engine) as conn:
        a = _card(conn, approval_id)
        _check_ownership(a["conversation_id"], ownership_check)
        seen = principal or _owner(conn)
        viewer = pr.by_id(conn, seen["id"])
        pr.require(conn, viewer, a["company_id"], *_card_rights(a["contract"], "view"))  # before any result is shown
        if _decoded_card(a["card_json"]).get("books_view"):
            plugin_switch.require_books_view(conn, viewer)
    if not digest_sent or not hmac.compare_digest(str(digest_sent), a["digest"]):
        raise Refusal("That approval does not match the card (its digest differs); nothing was saved.", "digest")
    if a["status"] == "consumed":  # the same card again: the stored outcome, nothing written
        return read_back(engine, a["operation_key"], seen, ownership_check=ownership_check)
    if a["status"] != "pending":  # ended without a commit: its stored decision, nothing written
        return _decided(engine, a, seen, ownership_check)
    status = _touch(engine, a)
    if status != "pending":
        return Outcome(status, _gone(status, a, f"That card is {status} and cannot be approved."), approval_id)
    if a["contract"] == "consent_hosted_model":
        from .hosted_consent import older_words_refusal, words_are_current

        if not words_are_current(json.loads(a["args_json"])):  # never the live consent, and it ends here
            return _end_before_claim(engine, a, older_words_refusal(), seen, ownership_check, as_is=True)
    contract = REGISTRY.contracts[a["contract"]]
    try:
        _write_contract(contract)  # a card made before its operation was switched off does not commit
    except Refusal as r:
        if r.code != "planned":
            raise
        return _end_before_claim(engine, a, r, seen, ownership_check)  # it ends, rather than refusing until it expires
    if contract.name in _PAYMENT_SWITCH_CONTRACTS:
        try:
            older = Version(a["contract_version"]) < Version(PAYMENT_SWITCH_VERSION)
        except (InvalidVersion, TypeError):
            older = True
        if older:
            historical = replace(contract, planned="Core")
            return _end_before_claim(engine, a, Refusal(planned_reply(historical), "planned",
                                                       capability=planned_capability(historical)), seen, ownership_check)
    with read_only(engine) as conn:
        business_date = company_ctx(conn, company_id=a["company_id"]).today
    args = json.loads(a["args_json"])
    credential_match = credentials.check(args) or credentials.holds_key(json.loads(a["card_json"]))
    contract_owner = REGISTRY.contract_plugin[contract.name]
    with approval_scope._running_as(contract_owner, company_id=a["company_id"]):
        inp = None if credential_match else contract.input_model.model_validate(args)
        if inp is not None:
            credential_match = credentials.check(inp.model_dump(mode="json"))
    key = a["operation_key"]
    ended: Refusal | None = None
    placed: CellRefusal | None = None  # a key in a file's cell, refused with its place
    try:
        with engine.begin() as conn:
            _lock_consent(conn, contract)
            if contract.name not in CONSENT_LOCKED and (
                    contract.name == "switch_off_plugin" or plugin_switch.uses_books_open_work(contract_owner)):
                # The recount and enablement check must see commits made while waiting for the app lock.
                dialect.read_committed_isolation(conn)
            # 1. the principals first, by id, FOR SHARE: a grant change either committed before (refused here)
            # or waits until this transaction ends
            ids = sorted({a["principal_id"], seen["id"]})
            rows = {i: pr.by_id(conn, i, lock=True) for i in ids}
            drafter, approver = rows[a["principal_id"]], rows[seen["id"]]
            if approver["grants_version"] != seen["grants_version"] or approver["disabled"]:
                raise Refusal("Your permissions changed since you signed in; nothing was saved.", "forbidden")
            stored_card = json.loads(a["card_json"])
            stored_needs = stored_card.get(approval_needs.CARD_KEY)
            if not policy_post:
                approval_needs.check_may_approve(conn, approver["id"], a["company_id"], contract.name, stored_needs)
            elif not policy.within_stated(policy.locked_limit_row(conn, a["company_id"]), stored_needs,
                                          stored_card.get("currency")):
                raise Refusal("That entry is no longer within the posting limit; nothing was saved.", "forbidden")
            if contract.name == "consent_hosted_model":
                pr.require(conn, approver, a["company_id"], "manage_secrets")
            if drafter["grants_version"] != a["policy_version"] or drafter["disabled"] \
                    or not pr.holds(conn, drafter["id"], a["company_id"], *_card_rights(contract.name, "draft")):
                raise _Invalid()
            # 1a. the conversation's fence, FOR SHARE, before the card: a card whose request has
            # ended is superseded, never claimed
            if a["request_card_token"] and not _fenced_live(conn, a):
                if not _end(conn, approval_id, "superseded", _decision("superseded", ENDED)):
                    raise _NotClaimed()
                return Outcome("superseded", ENDED, approval_id)
            # 2. claim the card: compare-and-set, so one card commits once
            res = conn.execute(update(m.approval).where(
                m.approval.c.id == approval_id, m.approval.c.status == "pending",
                m.approval.c.expires_at > now(), m.approval.c.digest == a["digest"]).values(
                status="consumed", approved_by=approver["id"], approver_grants_version=approver["grants_version"],
                decided_at=now()))
            if res.rowcount != 1:
                raise _NotClaimed()
            ctx = company_ctx(conn, actor=approver["name"], company_id=a["company_id"],
                                  business_date=business_date)
            ctx.extra["preparer_id"] = a["principal_id"]
            ctx.extra["card_parked"] = bool(a.get("parked"))
            # 3 and 4. the posting locks, then the document locks; then recompute under them. A refusal here (the
            # plugin no longer enabled, the request no longer allowed or now ambiguous) ends the card inside this
            # transaction, the claim still held, so no other approval can claim it in between: no outcome, no
            # effect, no fresh card.
            opening_effect = None
            try:
                if not credential_match:
                    switch_counts = plugin_switch.lock_books_open_work(conn, contract.name, contract_owner, args)
                    ensure_enabled(conn, contract_owner, contract.name)
                    if switch_counts:
                        plugin_switch.require_books_view(conn, approver)
                    if contract.name == "record_opening_position":
                        # Numbering precedes the chain lock, but rolls back with any
                        # refused or superseded opening, including its number draw.
                        opening_effect = conn.begin_nested()
                        ctx.extra["opening_batch_number"] = None
                    stored_rs = json.loads(a["read_set_json"])
                    _lock_read_set(conn, ctx, stored_rs)
                    # Admission checks may instead be repeated as business refusals
                    # by commit. This marker grants no authority to write.
                    ctx.extra["approval_recheck"] = True
                    try:
                        stored_card = json.loads(a["card_json"])
                        # The lines the card showed. A line of advice only (an outside reference fetched when
                        # the card was made) is read back from them by its preview, never fetched again, so a
                        # slow, failed or changed outside answer never forces a remake. What posts is still
                        # recomputed here and sealed by the digest.
                        ctx.extra["shown_lines"] = [list(x) for x in stored_card.get("lines", [])]
                        # A fresh look at which posted document the repeat is (its
                        # approval id or number), never at the note's text: a repeat
                        # committed since the card was shown, or a named one gone,
                        # remakes the card with the note by the stale-card rule;
                        # otherwise the shown wording is carried over unchanged, so
                        # "how long ago" never forces a remake.
                        with approval_scope._running_as(contract_owner, company_id=a["company_id"]):
                            preview = _preview(ctx, contract, inp,
                                               _recheck_date_source(ctx, inp, stored_card.get("date_source")))
                        if preview.get("books_view"):
                            plugin_switch.require_books_view(conn, approver)
                        kept = [w for w in stored_card.get("warnings", [])
                                if repeat_note.is_repeat_note(w)]
                        if kept:
                            preview["warnings"] = [*preview.get("warnings", []), *kept]
                        try:
                            with approval_scope._running_as(contract_owner, company_id=a["company_id"]):
                                _norm = inp.model_dump(mode="json")
                        except Exception:
                            _norm = None
                        if _norm is not None and repeat_note.repeat_changed(
                                ctx, principal_id=a["principal_id"], contract_name=contract.name,
                                norm_args=_norm, stored_warnings=stored_card.get("warnings", []),
                                current_conversation_id=a["conversation_id"]):
                            raise _Changed()
                        credential_match = credentials.holds_key(preview)
                        rs = read_set(conn, contract, ctx, inp)
                    finally:
                        ctx.extra.pop("approval_recheck", None)
                        ctx.extra.pop("shown_lines", None)
            except Refusal as r:
                if r.code == "credential_refused":
                    credential_match = True
                    placed = r if isinstance(r, CellRefusal) else None
                else:
                    if opening_effect is not None:
                        opening_effect.rollback()
                    ended = r
                    _end(conn, approval_id, "superseded", _decision("superseded", _ended(approval_id, r).text, r),
                         unclaim=True)
            if ended is not None:
                return _ended(approval_id, ended)
            p = REGISTRY.plugins[REGISTRY.contract_plugin[contract.name]]
            running = {**a, "contract_version": p.version, "impl_version": impl_version(contract)}
            # Credential-bearing cards refuse inside the effect; they cannot become fresh cards or echo a preview.
            if not credential_match and digest(_fields(running, args, rs, preview)) != a["digest"]:
                raise _Changed()
            # 5. the effect under a savepoint: the commit, then the checks its write services registered, in
            # registration order; the outcome in the same transaction. Only this context may run a write service.
            effect = opening_effect if opening_effect is not None else conn.begin_nested()
            ctx.extra["commit"] = approval_id
            with approval_scope._issue(ctx, approval_id, contract.name, key,
                                       REGISTRY.contract_plugin.get(contract.name), effect):
                try:
                    if credential_match:
                        raise placed or Refusal(credentials.CREDENTIAL_REFUSED, "credential_refused")
                    result: Result = contract.commit(ctx, inp, key)
                    check_amount_names(contract, result.amounts)
                    for check_key, check in list(ctx.checks.items()):
                        with approval_scope._check(ctx, check_key, check) as registered:
                            if not registered:
                                raise Refusal(say("plugin_boundary_failed"), "forbidden")
                            check(ctx)
                    detail = {"operation_key": key, **result.data}
                    if open_mode:
                        detail["open_mode"] = "open mode"
                    told = ctx.extra.pop(dimensions.AFTER_YES, None)  # the card's preview left it, as it showed
                    if told:
                        result = replace(result, text=f"{result.text} {told}")
                    if policy_post:
                        detail[policy.AUDIT_FIELD] = policy.AUDIT_MARK
                        result = replace(result, text=f"{result.text} {policy.POSTED_WORDS}")
                    stored = {"text": result.text, "data": result.data, "figures": result.figures,
                              "amounts": amount_dicts(result.amounts)}
                    credentials.screen(json.loads(canonical(stored)), "row 1", reject=True)
                    audit(ctx, f"commit:{contract.name}", approval_id=approval_id, detail=detail)
                    effect.commit()
                    outcome = "committed"
                except Refusal as r:
                    effect.rollback()
                    stored = _display_record({"text": f"Nothing was saved: {r.message}", **refusal_data(r)})
                    outcome = "refused"
                finally:
                    ctx.extra.pop("commit", None)
            conn.execute(m.operation_outcome.insert().values(
                key=key, company_id=a["company_id"], approval_id=approval_id, card_digest=a["digest"],
                status=outcome, result_json=canonical(stored), committed_at=now()))
            if contract.name == "consent_hosted_model" and outcome == "committed":
                from .hosted_consent import TEXT as CONSENT_TEXT
                from .hosted_consent import commit_consent

                commit_consent(conn, approval_id, a["company_id"], args["route_digest"])
                end_waiting_consent_cards(conn, a["company_id"], args, CONSENT_TEXT["given_elsewhere"],
                                          same_digest=True, older=True)
            elif contract.name == "withdraw_hosted_consent" and outcome == "committed":
                from .consent_withdrawal import finish_withdrawal

                finish_withdrawal(conn, approval_id)
    except _Changed:
        # the fresh card replaces this one in one transaction, with this card's token and through its fence
        with read_only(engine) as conn:
            drafter = pr.by_id(conn, a["principal_id"])
        try:
            fresh = _propose(engine, contract, args, a["conversation_id"], drafter, a["company_id"],
                             a["request_card_token"], None, stale_of=a, business_date=business_date)
        except Refusal as r:  # the fresh preview itself refused: the card ends with that refusal
            ended = _ended(approval_id, r)
            with engine.begin() as conn:
                if _end(conn, approval_id, "superseded", _decision("superseded", ended.text, r)):
                    return ended
            return _now_outcome(engine, approval_id, seen, ownership_check, business_date)
        if fresh.status == "ended":  # claimed or ended meanwhile
            return _now_outcome(engine, approval_id, seen, ownership_check, business_date)
        if fresh.card is not None:
            if fresh.card.get("books_view"):
                with read_only(engine) as conn:
                    plugin_switch.require_books_view(conn, pr.by_id(conn, seen["id"]))
            fresh.status, fresh.text = "superseded", FRESH
            if payment_purpose_recovery:
                payment_purpose_recovery(engine, fresh, a, business_date=business_date)
        return fresh
    except _Invalid:
        with engine.begin() as conn:
            _end(conn, approval_id, "invalidated", _decision("invalidated", GONE["invalidated"]))
        return Outcome("invalidated", GONE["invalidated"], approval_id)
    except _NotClaimed:  # another attempt claimed it first, or it expired meanwhile
        return _now_outcome(engine, approval_id, seen, ownership_check, business_date)
    if outcome == "refused":  # the refusal as stored, its catalogue id included when it has one
        return Outcome("refused", stored["text"], approval_id, operation_key=key,
                       data={k: stored[k] for k in ("code", "options", "data", "capability") if k in stored})
    getattr(engine, "_erpclaw_decision_emit", lambda *args: None)(a["conversation_id"], approval_id, "consumed")
    return Outcome("committed", result.text, approval_id, operation_key=key, figures=result.figures, data=result.data,
                   amounts=stored["amounts"], posted_seqs=tuple(ctx.extra.get("posted_seqs", ())))


def _now_outcome(engine: Engine, approval_id: str, seen: dict, ownership_check, business_date=None) -> Outcome:
    """A card's outcome as it stands now: committed or refused from its outcome row, else its stored decision."""
    with read_only(engine) as conn:
        a = _card(conn, approval_id)
    if a["status"] == "consumed":
        return read_back(engine, a["operation_key"], seen, ownership_check=ownership_check)
    if a["status"] != "pending":
        return _decided(engine, a, seen, ownership_check, business_date=business_date)
    status = _touch(engine, a)
    return Outcome(status, _gone(status, a, "That card can no longer be approved."), approval_id)


def _decided(engine: Engine, a: dict, seen: dict, ownership_check, depth: int = 0, business_date=None) -> Outcome:
    """A repeated approval of a card that ended without a commit, writing nothing: its stored decision
    as the same events; a fresh card while it is pending and its token live, else that card's own outcome. A card
    ended before decisions were stored (older books) gives the plain message of its status."""
    if not a["decision_json"]:
        return Outcome(a["status"], _gone(a["status"], a, f"That card is {a['status']} and cannot be approved."),
                       a["id"])
    d = json.loads(a["decision_json"])
    fresh_id = d.get("fresh_approval_id")
    if fresh_id and depth < 20:
        with read_only(engine) as conn:
            f = _card(conn, fresh_id)
            status, live = _status_now(conn, f), _fenced_live(conn, f, lock=False)
            fresh_card = json.loads(f["card_json"])
            if fresh_card.get("books_view"):
                plugin_switch.require_books_view(conn, pr.by_id(conn, seen["id"]))
        if status == "pending" and live:
            result = Outcome("superseded", credentials.shown_text(d["text"], "field 1"), f["id"],
                             credentials.screen(fresh_card), f["operation_key"],
                             digest=f["digest"], data={"replaces": a["id"]})
            if payment_purpose_recovery:
                payment_purpose_recovery(engine, result, a, business_date=business_date)
            return result
        if status == "pending":  # its request has ended: approving it would end it so
            return Outcome("superseded", ENDED, f["id"])
        if status == "consumed":
            return read_back(engine, f["operation_key"], seen, ownership_check=ownership_check)
        if f["status"] != "pending":
            return _decided(engine, f, seen, ownership_check, depth + 1, business_date)
        return Outcome(status, _gone(status, f, "That card can no longer be approved."), f["id"])
    return Outcome(d["status"], credentials.shown_text(d["text"], "field 1"), a["id"],
                   data=_screened_refusal_data(d))


def read_back(engine: Engine, key: str, principal: dict | None = None, *,
              ownership_check: Callable[[str], bool] | None = None) -> Outcome:
    """What the books show for an operation key, from its outcome row; never retries anything.
    The caller must hold `view` on the card's company (the owner in-process)."""
    with read_only(engine) as conn:
        o = conn.execute(select(m.operation_outcome).where(m.operation_outcome.c.key == key)).mappings().first()
        card = conn.execute(select(m.approval).where(m.approval.c.operation_key == key)).mappings().first()
        if card is not None:
            _check_ownership(card["conversation_id"], ownership_check)
            pr.require(conn, pr.by_id(conn, (principal or _owner(conn))["id"]), card["company_id"],
                       *_card_rights(card["contract"], "view"))
    if o is None:
        if card is None:
            return Outcome("unknown", "No card has that operation key, so nothing was saved.", operation_key=key)
        return Outcome("unknown", "That operation did not commit, so nothing was saved"
                       + (" (its card is still waiting for approval)." if card["status"] == "pending" else "."),
                       card["id"], operation_key=key)
    r = json.loads(o["result_json"])
    text = credentials.shown_text(r.get("text"), "field 1")
    # outcomes carried over by revision 0005 from older books may hold a code and no text
    if o["status"] == "refused":
        return Outcome("refused", text or "That write did not happen; nothing was saved.", o["approval_id"],
                       operation_key=key, data=_screened_refusal_data(
                           {"code": r.get("code"), "options": r.get("options") or [], "data": r.get("data") or {},
                            **({"capability": r["capability"]} if r.get("capability") else {})}))
    # an outcome stored before amounts existed has none: never an invented amount
    r = _display_record({k: r[k] for k in ("data", "figures", "amounts") if k in r})
    return Outcome("committed", text or "That write was saved.", o["approval_id"], operation_key=key,
                   figures=r.get("figures"), data=r.get("data") or {}, amounts=r.get("amounts") or [])


def books_currency(engine: Engine, approval_id: str | None = None, key: str | None = None,
                   *, business_date: date | None = None) -> str | None:
    """The functional currency of the company a card (by its id or its operation key) belongs to, or of the books'
    one company; None when there is none (no books yet, or an unknown card)."""
    with read_only(engine) as conn:
        if approval_id is None and key is None:
            try:
                return company_ctx(conn, business_date=business_date).currency
            except Refusal:
                return None
        a = m.approval
        where = a.c.id == approval_id if approval_id is not None else a.c.operation_key == key
        return conn.execute(select(m.company.c.functional_currency).join(a, a.c.company_id == m.company.c.id)
                            .where(where)).scalar()


def with_currency(events: list[dict], currency: str | None) -> list[dict]:
    """Each event names the books' functional currency (a card's is on the card itself); every figure in it carries
    its own currency where it has an amount."""
    return [e if e.get("type") not in ("result", "ask", "refused", "answer") else {"currency": currency, **e}
            for e in events]


def pending_card(engine: Engine, conversation_id: str, *,
                 ownership_check: Callable[[str], bool] | None = None) -> dict | None:
    """The conversation's pending card, only if it has no token or its token is live, as on every route that
    returns a card."""
    _check_ownership(conversation_id, ownership_check)
    with read_only(engine) as conn:
        row = conn.execute(select(m.approval).where(
            m.approval.c.conversation_id == conversation_id, m.approval.c.status == "pending"
        ).order_by(m.approval.c.created_at.desc())).mappings().first()
        if row is None or not _fenced_live(conn, dict(row), lock=False):
            return None
    return dict(row)


Changed = _Changed
row_digest = _row_digest
