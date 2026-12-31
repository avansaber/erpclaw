"""The one door every request passes through.

The chat loop, the test runner and the slash menu call this module and
nothing else. A read answers at once. A change returns a card and writes
nothing but the card. Only `approve` posts, and it posts exactly the card.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timezone
from functools import wraps

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from . import (admission, approval_needs, approval_scope, approvals, common, contracts, credentials, db, dialect,
               models as m, outside, outside_runs, plugin_switch, plugins, policy, principals)
from .common import Refusal
from .consent_withdrawal import NAME as WITHDRAW_CONSENT, TEXT as WITHDRAW_TEXT, may_withdraw
from .core_contracts import say as _say
from .db import DEMO_MARK, EVAL_MARK


def serialize_reply(value, *, encode=None, card_tokens=(), html=False):
    """Screen the final display text. An encoder returns its checked wire representation."""
    if html:
        return credentials.screen_html(value)
    return credentials.screen(value, encode=encode, card_tokens=card_tokens)


_caller_screens = ContextVar("erpclaw_caller_screens", default=False)


@contextmanager
def screened_by_caller():
    """For a surface that checks each whole reply before it leaves, as the tool server does: the door's own screen
    is left out, so that one check decides and a reply that holds a key is withheld whole."""
    token = _caller_screens.set(True)
    try:
        yield
    finally:
        _caller_screens.reset(token)


def _screen_reply(build):
    """Screen the completed public payload, including fields filled by the door."""
    @wraps(build)
    def screened(*args, **kwargs):
        with credentials.checked_logs():
            reply = build(*args, **kwargs)
            return reply if _caller_screens.get() else serialize_reply(reply)
    return screened


log = logging.getLogger(__name__)


class StartRefused(RuntimeError):
    """The test date is set on books without the test or demo mark."""

    def __init__(self, message: str = ("ERPCLAW_TODAY is set, but these books carry no test or demo mark; "
                                       "refusing to run on real books."),
                 code: str = "test_date_on_real_books"):
        super().__init__(message)
        self.code = code


def _marked(conn) -> bool:
    marks = set(conn.execute(select(db.owner.c.mark)).scalars())
    return EVAL_MARK in marks or DEMO_MARK in marks


@_screen_reply
def books_marked(engine) -> bool:
    """True when the books carry the test or demo mark."""
    with db.read_only(engine) as conn:
        return _marked(conn)


def _demo_from_birth(engine) -> bool:
    with db.read_only(engine) as conn:
        return db.demo_from_birth(conn)


def _check_start(engine) -> None:
    if plugins.unsigned_loaded() and not _demo_from_birth(engine):
        raise StartRefused(plugins.UNSIGNED_WORDS, code="unsigned_on_real_books")
    if os.environ.get("ERPCLAW_TODAY") and not books_marked(engine):
        raise StartRefused()


def _needs_person(principal) -> bool:
    return not isinstance(principal, dict) or not principal.get("id")


def _no_person_text() -> str:
    return "No person was given, so nothing was changed."


def _find_float(value, path=()) -> tuple | None:
    if isinstance(value, float):
        return path
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return None
    for key, item in items:
        found = _find_float(item, (*path, key))
        if found is not None:
            return found
    return None


def _field_path(fields, loc) -> str:
    """A validation location, using the input position for a withheld field name."""
    parts = []
    for position, part in enumerate(loc, 1):
        label = str(part)
        if isinstance(fields, dict) and part in fields:
            if credentials.check(label):
                label = f"field {list(fields).index(part) + 1}"
            fields = fields[part]
        elif isinstance(fields, list) and isinstance(part, int) and 0 <= part < len(fields):
            fields = fields[part]
        else:
            fields = None
            if credentials.check(label):
                label = f"field {position}"
        parts.append(label)
    return ".".join(parts)


def _invalid_field(action, error, fields=None) -> dict:
    field = _field_path(fields, error.get("loc", ())) or None
    label = {"plugin": "App"}.get(field, field)
    message = error.get("msg", "invalid field")
    if credentials.check(message):
        message = credentials.screen(message, "field 1")
    return {"kind": "refusal", "action": credentials.screen(action, "field 1"),
            "code": "invalid_field", "field": field,
            "text": f"{label}: {message}" if label else message,
            "choices": [], "next_action": None}


def _choices(field, choices_raw, options) -> list[dict]:
    if choices_raw:
        out = []
        for entry in choices_raw:
            if not isinstance(entry, dict) or "label" not in entry:
                continue
            label = entry.get("label")
            if "ref" in entry and entry["ref"] is not None:
                ref = entry["ref"]
                if isinstance(ref, dict):
                    out.append({"label": label, "fields": ref})
                elif field is not None:
                    out.append({"label": label, "fields": {field: ref}})
                else:
                    out.append({"label": label})
            else:
                out.append({"label": label})
        return out
    return [{"label": option} for option in (options or [])]


def _next_action(code, raw):
    if raw:
        return raw
    return {"customer_unknown": "add_customer",
            "supplier_unknown": "add_supplier",
            "item_unknown": "add_item"}.get(code)


def _refusal(action, code: str, text: str, field=None, choices_raw=None,
             options=None, next_raw=None, next_fields=None) -> dict:
    """The refusal answer; next_fields, the fields its next action takes, only when the refusal names them."""
    out = {"kind": "refusal", "action": action, "code": code, "field": field,
           "text": text, "choices": _choices(field, choices_raw, options),
           "next_action": _next_action(code, next_raw)}
    if next_fields is not None:
        out["next_fields"] = next_fields
    return out


def _refusal_from_parts(action, code: str, text: str, data: dict, options) -> dict:
    data = data or {}
    if data.get("field") == "file":
        text = credentials.screen(text, "file 1")
    return _refusal(action, code, text, field=data.get("field"),
                    choices_raw=data.get("choices"), options=options,
                    next_raw=data.get("next_action"), next_fields=data.get("next_fields"))


# Never a tool of the model: the door neither lists nor runs it.
NOT_OFFERED = frozenset({"consent_hosted_model"})


def _never_offered(name: str, contract) -> bool:
    """True for an action that no person is offered: unknown, planned, or held back from the model."""
    return contract is None or bool(contract.planned) or name in NOT_OFFERED


def _nothing_fits_action(engine, capability: str, principal) -> dict:
    return {"kind": "nothing_fits", "action": capability,
            "text": f"ERPClaw has no action called {capability}. Nothing was changed.",
            "actions": [t["function"]["name"] for t in tools(engine, principal)]}


def _switch_on_action(capability: str, plugin_name: str) -> dict:
    title = plugins.title_of(plugin_name) or plugin_name.capitalize()
    return {"kind": "switch_on", "action": capability, "plugin": plugin_name, "title": title,
            "text": f"{title} is not switched on in these books. A card can switch it on.",
            "next_action": "switch_on_plugin", "next_fields": {"plugin": plugin_name}}


def _refusal_from_raised(engine, action, error: Refusal, principal, contract=None) -> dict:
    if error.code == "planned":
        return _nothing_fits_action(engine, action, principal)
    if error.code == "plugin_not_enabled":
        # the plugin that is off, when the refusal names it (a service or report of another plugin); else the action's
        name = error.data.get("plugin") or (contract.plugin if contract is not None
                                            else plugins.REGISTRY.contract_plugin.get(action))
        return _switch_on_action(action, name)
    return _refusal_from_parts(action, error.code, error.message, error.data, error.options)


def _refusal_from_outcome(action, outcome: "approvals.Outcome") -> dict:
    data = outcome.data or {}
    code = data.get("code") or ("no_card" if outcome.status == "unknown" else outcome.status)
    return _refusal_from_parts(action, code, outcome.text, data.get("data"), data.get("options"))


def _utc_stamp(value) -> str:
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _card_result(engine, approval_id: str, digest: str, action: str, card: dict,
                 fields: dict, replaces: bool, viewer) -> dict:
    with db.read_only(engine) as conn:
        row = dict(conn.execute(
            select(m.approval).where(m.approval.c.id == approval_id)).mappings().one())
        approvable = approval_needs.may_approve(conn, viewer["id"], row["company_id"], row["contract"],
                                                 card.get(approval_needs.CARD_KEY))
        try:
            prepared_by = principals.by_id(conn, row["principal_id"])["name"]
        except Refusal:
            prepared_by = row["principal_id"]
        prepared_at = _utc_stamp(row["created_at"])
        expires_at = _utc_stamp(row["expires_at"])
    if credentials.check(prepared_by):
        # The page also uses this name to identify a card's preparer.
        return _refusal(action, "credential_refused", "The preparer of card 1 has a name shaped like a key.")
    amounts = card.get("amounts") or []
    rows = [{"label": label, "value": value,
             "amounts": [a["value"] for a in amounts
                         if a.get("where") == "lines" and a.get("index") == i]}
            for i, (label, value) in enumerate(card.get("lines", []))]
    books = []
    for i, text in enumerate(card.get("books", [])):
        hit = [a["value"] for a in amounts if a.get("where") == "books" and a.get("index") == i]
        books.append({"text": text, "amount": hit[0] if hit else None})
    out = {"kind": "card", "card_id": approval_id, "digest": digest, "action": action,
           "approvable": approvable, "replaces": replaces, "prepared_by": prepared_by,
           "prepared_at": prepared_at, "expires_at": expires_at, "fields": fields,
           "filled_in": list(card.get("filled_in") or []), "title": card.get("title"),
           "currency": card.get("currency"), "rows": rows, "books": books,
           "warnings": list(card.get("warnings") or []), "footer": card.get("footer")}
    if "business_date" in card:
        out["business_date"] = card["business_date"]
    if card.get("books_view"):
        out["books_view"] = True
    if isinstance(card.get("photo"), dict):
        out["photo"] = dict(card["photo"])
    return out


def _poll_for(action: str):
    """The (plugin, poll) whose read is `action`, or None when no declared poll reads it."""
    for plugin_name, poll in plugins.polls():
        if poll.read == action:
            return plugin_name, poll
    return None


def _do_poll(engine, contract, inp, action: str, fields: dict, principal) -> dict:
    """Run a declared poll the person asked for: one writable transaction with the run's budget, the read's run,
    then the proof that only its state tables changed, then the commit. The answer is a read answer."""
    plugin_name, poll = _poll_for(action)
    try:
        with engine.begin() as conn:
            baseline = outside_runs.poll_baseline(conn)
            ctx = common.company_ctx(conn, actor=principal.get("name") or "owner")
            status = conn.execute(
                select(m.company.c.status).where(m.company.c.id == ctx.company_id)).scalar_one()
            if status == "pending":
                raise Refusal(_say("books_not_set_up"), "books_not_set_up")
            who = principals.by_id(conn, principal["id"])
            principals.require(conn, who, ctx.company_id, "view")
            with outside_runs.budget(plugin_name, "asked", poll.calls, poll.seconds):
                with outside.for_books(conn):
                    result = contract.run(ctx, inp)
            outside_runs.state_only(conn, plugin_name, baseline)
            amounts = contracts.check_answer(contract, result)
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal, contract)
    return {"kind": "read", "action": action, "fields": fields, "text": result.text,
            "data": result.data, "amounts": amounts, "source": result.source}


def _do_read(engine, contract, inp, action: str, fields: dict, principal) -> dict:
    if _poll_for(action) is not None:
        return _do_poll(engine, contract, inp, action, fields, principal)
    try:
        with db.read_only(engine) as conn:
            ctx = common.company_ctx(conn, actor=principal.get("name") or "owner")
            status = conn.execute(
                select(m.company.c.status).where(m.company.c.id == ctx.company_id)).scalar_one()
            if status == "pending":
                raise Refusal(_say("books_not_set_up"), "books_not_set_up")
            who = principals.by_id(conn, principal["id"])
            principals.require(conn, who, ctx.company_id, "view")
            result = contract.run(ctx, inp)
            amounts = contracts.check_answer(contract, result)
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal, contract)
    return {"kind": "read", "action": action, "fields": fields, "text": result.text,
            "data": result.data, "amounts": amounts, "source": result.source}


def _do_change(engine, contract, fields: dict, action: str, principal,
               conversation_id, waits_on_page: bool = False) -> dict:
    try:
        outcome = approvals.propose(engine, contract, fields, conversation_id,
                                    principal=principal, ownership_check=lambda _id: True,
                                    waits_on_page=waits_on_page)
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal, contract)
    except ValidationError as error:
        return _invalid_field(action, error.errors()[0], fields)
    if outcome.status != "card" or outcome.card is None:
        return _refusal_from_outcome(action, outcome)
    if isinstance(principal, dict) and "grants_version" in principal \
            and policy.within_limit(engine, contract, outcome.approval_id):
        posted = _policy_post(engine, outcome, action, principal)
        if posted is not None:
            return posted
    return _card_result(engine, outcome.approval_id, outcome.digest, action, outcome.card,
                        fields, "replaces" in (outcome.data or {}), principal)


def _policy_post(engine, outcome: "approvals.Outcome", action: str, principal) -> dict | None:
    """Approve the fresh card at once, as the acting person, through the one approval path: a routine entry within
    the owner's limit. The answer is that approval's answer: posted, a fresh card when its read set changed, or the
    commit's refusal. A refusal before the card was claimed (the person's rights changed since sign-in) leaves the
    card waiting, and None returns it as today. A card this one set aside stays in the posted answer's news."""
    out = _approve_card(engine, outcome.approval_id, outcome.digest, principal, policy_post=True)
    if out["kind"] == "refusal":
        with db.read_only(engine) as conn:
            status = conn.execute(select(m.approval.c.status).where(
                m.approval.c.id == outcome.approval_id)).scalar_one_or_none()
        if status == "pending":
            return None
    read = [row for row in (outcome.card or {}).get("filled_in") or [] if row.get("why") == "read_as"]
    if out["kind"] == "posted" and read:  # no card was shown: the answer says how each name was read
        out["text"] = " ".join([out["text"], *(row["text"] for row in read)])
        out["filled_in"] = read
    warned = [str(line) for line in (outcome.card or {}).get("warnings") or []]
    if out["kind"] == "posted" and warned:  # no card was shown: the answer carries the card's warnings
        out["warnings"] = warned
    aside = (outcome.data or {}).get("set_aside")
    if out["kind"] == "posted" and aside:
        out["set_aside"] = {**aside, "text": f"Your pending card ({aside['title']}) was set aside; nothing was "
                                             "saved from it."}
    return out


def _refuse_sender_unless_owner(engine, action: str, principal) -> dict | None:
    """Refuse update_email_sender at propose for anyone without manage_secrets; else None.

    Only the owner may prepare the card: anyone else could only prepare one that
    nobody may approve. The check is the right, not a role name. An unknown
    principal or missing company falls through to the usual path, which refuses it.
    """
    with db.read_only(engine) as conn:
        try:
            ctx = common.company_ctx(conn)
        except Refusal:
            return None
        try:
            who = principals.by_id(conn, principal["id"])
        except Refusal:
            return None
        if principals.holds(conn, who["id"], ctx.company_id, "manage_secrets"):
            return None
    return _refusal(action, "owner_only", "Only the owner may change email sender settings.")


def _refuse_withdraw_without_right(engine, action: str, principal) -> dict | None:
    """Refuse withdraw_hosted_consent at propose without approve, post and manage_secrets; else None.

    As for the sender settings, the check is the right, not a role name, so a second owner may withdraw; approving
    the card needs every right that approving a consent needs. An unknown principal or missing company falls
    through to the usual path, which refuses it.
    """
    with db.read_only(engine) as conn:
        try:
            ctx = common.company_ctx(conn)
            who = principals.by_id(conn, principal["id"])
        except Refusal:
            return None
        if not who["disabled"] and may_withdraw(conn, who["id"], ctx.company_id):
            return None
    return _refusal(action, "forbidden", WITHDRAW_TEXT["forbidden"])


def _refuse_resend_unless_owner(engine, action: str, principal) -> dict | None:
    """Refuse resend_message at propose for anyone but the owner; else None.

    Only the owner may prepare the card: anyone else could only prepare one that
    nobody may approve. The check is the commit's own: the preparer is
    principals.owner(conn) and the owner is not disabled. An unknown
    principal or missing company falls through to the usual path, which refuses it.
    """
    with db.read_only(engine) as conn:
        try:
            common.company_ctx(conn)
        except Refusal:
            return None
        try:
            who = principals.by_id(conn, principal["id"])
        except Refusal:
            return None
        try:
            owner = principals.owner(conn)
        except Refusal:
            return None
        if not owner["disabled"] and who["id"] == owner["id"]:
            return None
    return _refusal(action, "owner_only", "Only the owner may send a message again.")


def _refuse_limit_unless_owner(engine, action: str, principal) -> dict | None:
    """Refuse set_policy_limit at propose for anyone but the owner; else None.

    Only the owner may prepare the card, and its commit refuses any preparer or
    approver but the owner. An unknown principal or missing company falls
    through to the usual path, which refuses it.
    """
    with db.read_only(engine) as conn:
        try:
            common.company_ctx(conn)
        except Refusal:
            return None
        try:
            who = principals.by_id(conn, principal["id"])
        except Refusal:
            return None
        try:
            owner = principals.owner(conn)
        except Refusal:
            return None
        if not owner["disabled"] and who["id"] == owner["id"]:
            return None
    return _refusal(action, "owner_only", policy.OWNER_ONLY_WORDS)


@_screen_reply
def act(engine, capability: str, fields: dict, principal, conversation_id: str | None = None, *,
        waits_on_page: bool = False) -> dict:
    """Answer a read at once, or return a card for a change. Never raises for a business reason. With
    `waits_on_page` (the asking call cannot show a card), a card waits for its preparer on its page and lives the
    waiting life of a card that waits."""
    _check_start(engine)
    if _needs_person(principal):
        return _refusal(capability, "no_person", _no_person_text())
    floated = _find_float(fields)
    if floated is not None:
        field = _field_path(fields, floated)
        text = {"plugin": "Send the app name as text."}.get(
            floated[0], f'{field} must be sent as text, like "28.50".')
        return _refusal(capability, "not_exact", text, field=field)
    plugins.load_plugins()
    contract = plugins.REGISTRY.contracts.get(capability)
    if _never_offered(capability, contract):
        return _nothing_fits_action(engine, capability, principal)
    with db.read_only(engine) as conn:
        enabled = plugins.enabled_plugins(conn)
    owner = plugins.REGISTRY.contract_plugin[capability]
    if owner not in enabled:
        return _switch_on_action(capability, owner)
    if capability == "update_email_sender":
        refused = _refuse_sender_unless_owner(engine, capability, principal)
        if refused is not None:
            return refused
    if capability == "resend_message":
        refused = _refuse_resend_unless_owner(engine, capability, principal)
        if refused is not None:
            return refused
    if capability == policy.SET:
        refused = _refuse_limit_unless_owner(engine, capability, principal)
        if refused is not None:
            return refused
    if capability == WITHDRAW_CONSENT:
        refused = _refuse_withdraw_without_right(engine, capability, principal)
        if refused is not None:
            return refused
    try:
        with approval_scope._running_as(plugins.REGISTRY.contract_plugin[capability]):
            inp = contract.input_model.model_validate(fields)
    except ValidationError as error:
        return _invalid_field(capability, error.errors()[0], fields)
    except Refusal as error:  # an input check refuses in the owner's words; pydantic passes it through unwrapped
        return _refusal_from_raised(engine, capability, error, principal, contract)
    if contract.effect == "read":
        return _do_read(engine, contract, inp, capability, fields, principal)
    return _do_change(engine, contract, fields, capability, principal, conversation_id, waits_on_page)


def _lookup(engine, card_id: str):
    with db.read_only(engine) as conn:
        row = conn.execute(select(m.approval).where(m.approval.c.id == card_id)).mappings().first()
        if row is None:
            return None
        row = dict(row)
        head = conn.execute(select(m.posting_chain_head.c.last_seq).where(
            m.posting_chain_head.c.company_id == row["company_id"])).first()
        return row, head[0] if head else 0


def _ledger(engine, company_id: str, seqs) -> list[dict]:
    """The postings with these numbers: the ones one approval made, never those of another person's Yes."""
    post, entry, account, party = m.posting, m.ledger_entry, m.account, m.party
    if not seqs:
        return []
    with db.read_only(engine) as conn:
        postings = conn.execute(select(post).where(
            post.c.company_id == company_id, post.c.seq.in_(list(seqs))
        ).order_by(post.c.seq)).mappings().all()
        out = []
        for posting in postings:
            lines = conn.execute(select(
                entry.c.functional_debit, entry.c.functional_credit,
                account.c.number, account.c.name, party.c.name.label("party")).join(
                account, account.c.id == entry.c.account_id).outerjoin(
                party, party.c.id == entry.c.party_id).where(
                entry.c.posting_id == posting["id"]).order_by(entry.c.line_no)).mappings().all()
            out.append({"seq": posting["seq"], "date": posting["posting_date"].isoformat(),
                        "voucher_type": posting["voucher_type"], "lines": [
                            {"account": line["number"], "name": line["name"],
                             "side": "debit" if line["functional_debit"] > 0 else "credit",
                             "amount": format(line["functional_debit"]
                                              if line["functional_debit"] > 0
                                              else line["functional_credit"], "f"),
                             "party": line["party"]} for line in lines]})
        return out


@_screen_reply
def approve(engine, card_id: str, digest: str, principal, open_mode: bool = False) -> dict:
    """Post exactly the approved card. Never raises for a business reason.

    In the open mode (``open_mode``) the approval record says "open mode":
    the audit row of the commit is written by ``approvals.approve`` in the
    same transaction as the approval, with the mode passed here, so the
    row's actor says "open mode" and the mark travels as its own field of
    that row's detail. The commit runs as the approving person either way
    (``ctx.actor``). The posted answer still names the person
    (``approved_by``). A failed approval writes no record either way.
    """
    _check_start(engine)
    return _approve_card(engine, card_id, digest, principal, open_mode=open_mode)


class _Batch(BaseModel):
    """The cards of one batch: (card id, digest) pairs, at least one."""

    cards: list[tuple[str, str]] = Field(min_length=1)


@_screen_reply
def approve_batch(engine, cards, principal, open_mode: bool = False) -> dict:
    """Approve several cards with one Yes, each on its own, in the order given. Never raises for a business reason.

    ``cards`` holds (card id, digest) pairs. Each card goes through the one approval of the door, as a Yes on that
    card alone: it is checked again under its locks, and it commits or ends in its own transaction, so a refusal
    of one card never rolls back another. The answer holds one result per card, in the order given: the answer
    ``approve`` gives for that card (posted, a fresh card when it changed since it was shown, or a refusal, which
    also names the card asked for). Each card is checked in its own company. An empty batch is refused
    ``invalid_field`` and approves nothing.
    """
    _check_start(engine)
    try:
        chosen = _Batch.model_validate({"cards": cards}).cards
    except ValidationError as error:
        return _invalid_field(None, error.errors()[0])
    results = []
    for card_id, digest in chosen:
        result = _approve_card(engine, card_id, digest, principal, open_mode=open_mode)
        if result["kind"] == "refusal":
            result.setdefault("card_id", card_id)
        results.append(result)
    return {"kind": "batch", "results": results}


def _single_person_refusal(engine, action, principal) -> dict | None:
    """The second wall at the door: on SQLite books a non-owner may not approve.

    A dormant second principal row, seeded by hand past the creation
    refusal, still refuses here with the single-person words. The card
    stays waiting. The owner approves as today. An unknown principal
    falls through to the usual path, which refuses it.
    """
    if _needs_person(principal):
        return None
    if not dialect.is_sqlite(engine):
        return None
    with db.read_only(engine) as conn:
        try:
            who = principals.by_id(conn, principal["id"])
        except Refusal:
            return None
        if dialect.second_person(conn, who["name"]):
            return _refusal(action, "single_person", dialect.SINGLE_PERSON_MESSAGE)
    return None


def _approver_name(engine, card_id: str, asked_by: str) -> str:
    """The name of the person who approved the card, read from the card: a second Yes on a card that is approved
    already gets the answer of the first, so the person who asks now is not the one who approved."""
    with db.read_only(engine) as conn:
        approver = conn.execute(select(m.approval.c.approved_by).where(m.approval.c.id == card_id)).scalar_one_or_none()
        if approver is None:
            return asked_by
        try:
            return principals.by_id(conn, approver)["name"]
        except Refusal:
            return asked_by


def _approve_card(engine, card_id: str, digest: str, principal, open_mode: bool = False,
                  policy_post: bool = False) -> dict:
    """The one approval of the door, for a Yes and for a policy post alike."""
    found = _lookup(engine, card_id)
    if _needs_person(principal):
        return _refusal(found[0]["contract"] if found else None, "no_person", _no_person_text())
    if found is None:
        return _refusal(None, "no_card", "That approval card does not exist.")
    row = found[0]
    action = row["contract"]
    refused = _single_person_refusal(engine, action, principal)
    if refused is not None:
        return refused
    actor = principal.get("name") or "owner"
    try:
        outcome = approvals.approve(engine, card_id, digest, principal=principal,
                                    actor=actor, open_mode=open_mode, policy_post=policy_post,
                                    ownership_check=lambda _id: True)
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal)
    except ValidationError as error:
        return _invalid_field(action, error.errors()[0])
    if outcome.status == "committed":
        with db.read_only(engine) as conn:
            try:
                prepared_by = principals.by_id(conn, row["principal_id"])["name"]
            except Refusal:
                prepared_by = row["principal_id"]
        return {"kind": "posted", "card_id": card_id, "action": action,
                "prepared_by": prepared_by, "approved_by": _approver_name(engine, card_id, actor),
                "text": outcome.text,
                "data": outcome.data, "amounts": outcome.amounts,
                "ledger": [] if action == WITHDRAW_CONSENT else _ledger(engine, row["company_id"], outcome.posted_seqs)}
    if outcome.status == "superseded" and outcome.card is not None:
        with db.read_only(engine) as conn:
            fresh = dict(conn.execute(
                select(m.approval).where(m.approval.c.id == outcome.approval_id)).mappings().one())
        return _card_result(engine, outcome.approval_id, outcome.digest, action, outcome.card,
                            json.loads(fresh["args_json"]), True, principal)
    return _refusal_from_outcome(action, outcome)


@_screen_reply
def decline(engine, card_id: str, principal, note: str | None = None) -> dict:
    """Decline a waiting card. Never raises for a business reason."""
    _check_start(engine)
    found = _lookup(engine, card_id)
    if _needs_person(principal):
        return _refusal(found[0]["contract"] if found else None, "no_person", _no_person_text())
    if found is None:
        return _refusal(None, "no_card", "That approval card does not exist.")
    action = found[0]["contract"]
    refused = _single_person_refusal(engine, action, principal)
    if refused is not None:
        return refused
    try:
        outcome = approvals.decline(engine, card_id, principal=principal,
                                    ownership_check=lambda _id: True, note=note)
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal)
    except ValidationError as error:
        return _invalid_field(action, error.errors()[0])
    if outcome.status == "declined":
        return {"kind": "declined", "card_id": card_id, "action": action, "text": outcome.text}
    return _refusal_from_outcome(action, outcome)


@_screen_reply
def expire(engine, card_id: str, principal=None) -> dict:
    """End a waiting card as expired. Never raises for a business reason.

    The books server calls this when its own card passes its too-old time:
    the approval ends ``expired`` with approvals' own text, even when the
    approval's own time has not quite passed (the server's time comes from
    the card's second-precision ``prepared_at``). A card already answered
    or ended stays as it is. Nothing posts.
    """
    _check_start(engine)
    found = _lookup(engine, card_id)
    if found is None:
        return _refusal(None, "no_card", "That approval card does not exist.")
    action = found[0]["contract"]
    gone = approvals.expired_text(bool(found[0].get("parked")))  # the card's own life
    try:
        status = approvals._touch(engine, found[0])
        if status == "expired":
            return {"kind": "expired", "card_id": card_id, "action": action,
                    "text": gone}
        if status != "pending":
            outcome = approvals.Outcome(
                status, approvals.GONE.get(status, f"That card is {status}."),
                card_id)
            return _refusal_from_outcome(action, outcome)
        with engine.begin() as conn:
            done = approvals._end(
                conn, card_id, "expired",
                approvals._decision("expired", gone))
        if not done:
            return _refusal_from_outcome(
                action, approvals.Outcome(
                    "unknown", "That card is no longer waiting for a decision.",
                    card_id))
        return {"kind": "expired", "card_id": card_id, "action": action,
                "text": gone}
    except Refusal as error:
        return _refusal_from_raised(engine, action, error, principal)
    except ValidationError as error:
        return _invalid_field(action, error.errors()[0])


def _tool_person(conn, principal):
    if _needs_person(principal):
        return None
    try:
        return principals.by_id(conn, principal["id"])
    except Refusal:
        return None


@_screen_reply
def tools(engine, principal) -> list[dict]:
    """The tool list for the model, built on every call."""
    _check_start(engine)
    plugins.load_plugins()
    setup_schema = plugins.REGISTRY.contracts["set_up_company"].tool_schema()
    with db.read_only(engine) as conn:
        recorded, enabled = plugins._recorded_and_enabled(conn)
        recorded_rows = plugins._install_rows(conn)
        try:
            ctx = common.company_ctx(conn)
        except Refusal:
            return [setup_schema]
        me = _tool_person(conn, principal)
        company_id = ctx.company_id
        offer_withdraw = (me is not None and not me["disabled"] and not _marked(conn)
                          and may_withdraw(conn, me["id"], company_id))
        if conn.execute(select(m.company.c.status).where(m.company.c.id == company_id)).scalar_one() == "pending":
            consent = m.hosted_books_consent
            if offer_withdraw and conn.execute(select(consent.c.approval_id).where(
                    consent.c.company_id == company_id, consent.c.status == "live").limit(1)).first():
                return [setup_schema, plugins.REGISTRY.contracts[WITHDRAW_CONSENT].tool_schema()]
            return [setup_schema]
        rights = {(name, contract.effect == "read") for name, contract in
                  plugins.REGISTRY.contracts.items()}
        have = {name for name, is_read in rights
                if me is not None and principals.holds(
                    conn, me["id"], company_id, "view" if is_read else "draft")}
        if offer_withdraw:
            have.add(WITHDRAW_CONSENT)
        # The sender settings are offered only to a holder of manage_secrets (the owner):
        # anyone else could only prepare a card that nobody may approve.
        may_sender = me is not None and principals.holds(conn, me["id"], company_id, "manage_secrets")
        # Sending a message again is offered only to the owner: anyone else
        # could only prepare a card that nobody may approve.
        try:
            _owner = principals.owner(conn)
        except Refusal:
            _owner = None
        may_resend = (me is not None and _owner is not None
                      and not _owner["disabled"] and me["id"] == _owner["id"])
        # The export is offered only to a holder of export: anyone else would
        # only get its refusal.
        may_export = me is not None and principals.holds(conn, me["id"], company_id, "export")
        # The audit read and the person list are offered only to a holder of
        # administer_users: anyone else would only get their refusal.
        may_administer = me is not None and principals.holds(conn, me["id"], company_id, "administer_users")
        # Adding an outside app is offered only to a holder of install_plugins
        # and only while a checked candidate waits: anyone else could only
        # prepare a card that nobody, or nothing checked, could approve.
        may_install = me is not None and principals.holds(conn, me["id"], company_id, "install_plugins")
        waiting = (plugin_switch.offered_candidates(ctx, admission.waiting_candidates())
                   if may_install else ())
    out = []
    for name, contract in plugins.REGISTRY.contracts.items():
        if _never_offered(name, contract):
            continue
        if plugins.REGISTRY.contract_plugin.get(name) not in enabled:
            continue
        if name not in have:
            continue
        if name == "update_email_sender" and not may_sender:
            continue
        if name == "resend_message" and not may_resend:
            continue
        if name == "export_books" and not may_export:
            continue
        if name in ("list_audit", "list_persons") and not may_administer:
            continue
        if name == WITHDRAW_CONSENT and not offer_withdraw:
            continue
        if name == "add_app" and not (may_install and waiting):
            continue
        schema = contract.tool_schema()
        if name == "get_metric":
            enum = schema["function"]["parameters"]["properties"]["metric"].get("enum", [])
            schema["function"]["parameters"]["properties"]["metric"]["enum"] = [
                figure for figure in enum if figure == "other" or
                plugins.REGISTRY.metric_plugin.get(figure) in enabled]
        if name == "add_app":
            prop = schema["function"]["parameters"]["properties"]["candidate_id"]
            prop["enum"] = [candidate.candidate_id for candidate in waiting]
            prop["description"] = "\n".join(
                f"{candidate.candidate_id}: {candidate.card.get('title') or candidate.name} "
                f"{candidate.version}. " for candidate in waiting).strip()
        if name == "switch_on_plugin":
            off = [n for n in plugins.REGISTRY.order
                   if n != "core" and n not in enabled and n in recorded]
            # Hide an off choice the switch-on card would refuse for a filled
            # slot (the message pair included), read-only against these books.
            offered = []
            for n in off:
                try:
                    plugins._check_filler_slots(recorded_rows, plugins.REGISTRY.plugins[n])
                except Refusal:
                    continue
                offered.append(n)
            off = offered
            if not off:
                continue
            prop = schema["function"]["parameters"]["properties"]["plugin"]
            prop["enum"] = off
            lines = []
            for n in off:
                p = plugins.REGISTRY.plugins[n]
                title = p.title or n
                lines.append(f"{n}: {title}. {p.adds}" if p.adds else f"{n}: {title}.")
            prop["description"] = "\n".join(lines)
        out.append(schema)
    return out


# Cards that only the owner may both prepare and approve: their commit refuses
# any other card (the email plugin's sender settings, erpclaw_email.settings,
# sending a message again, core_contracts.commit_resend_message, and the
# posting limit, policy.commit_set_policy_limit).
# The card itself says so.
OWNER_ONLY = frozenset({"update_email_sender", "resend_message", policy.SET})


def _waiting_cards(engine, principal, *, own: bool) -> list[dict]:
    """Pending, unexpired card results, oldest first: the person's own with
    ``own`` (even those the person may not approve, with ``approvable``
    false), other people's that this person may approve without."""
    _check_start(engine)
    if _needs_person(principal):
        return []
    plugins.load_plugins()
    with db.read_only(engine) as conn:
        try:
            me = principals.by_id(conn, principal["id"])
        except Refusal:
            return []
        who = (m.approval.c.principal_id == me["id"] if own
               else m.approval.c.principal_id != me["id"])
        rows = conn.execute(select(m.approval).where(
            m.approval.c.status == "pending", who).order_by(
            m.approval.c.created_at, m.approval.c.id)).mappings().all()
        live = []
        for row in rows:
            row = dict(row)
            expires = row["expires_at"]
            if (expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)) <= common.now():
                continue
            card = json.loads(row["card_json"])
            if card.get("books_view") and not plugin_switch.holds_books_view(conn, me):
                continue
            if not own:
                wanted = card.get(approval_needs.CARD_KEY)
                if not approval_needs.may_approve(conn, me["id"], row["company_id"], row["contract"], wanted):
                    continue
            # An owner-only card is never on the others' list: the commit refuses it
            # unless the owner both prepared and approved it, which no
            # rights check expresses (it stays off the page).
            # On the own list it stays for the owner, so a restart keeps it
            # in "mine"; anyone else's own owner-only card stays off.
            if row["contract"] in OWNER_ONLY:
                if not own:
                    continue
                try:
                    _owner = principals.owner(conn)
                except Refusal:
                    continue
                if me["id"] != _owner["id"]:
                    continue
            live.append(row)
    shown = []
    for position, row in enumerate(live, 1):
        card = _card_result(engine, row["id"], row["digest"], row["contract"],
                            json.loads(row["card_json"]), json.loads(row["args_json"]), False, principal)
        if card["kind"] == "card":
            shown.append(card)
        else:  # named by its place in this list, never by what it holds
            log.warning("waiting card %d is held back from the list (%s)", position, card["code"])
    return shown


@_screen_reply
def waiting(engine, principal) -> list[dict]:
    """Cards others prepared that this person may approve, oldest first."""
    return _waiting_cards(engine, principal, own=False)


@_screen_reply
def own_waiting(engine, principal) -> list[dict]:
    """Cards this person prepared that this person may approve, oldest first.

    Pending, unexpired cards the person prepared and may approve under
    ``principals.rights_to_approve``: after a restart of the books server
    the waiting page rebuilds ``mine`` from this list. Cards only
    the owner may approve stay off it.
    """
    return _waiting_cards(engine, principal, own=True)


def can_view_books(engine, principal) -> bool:
    if _needs_person(principal):
        return False
    with db.read_only(engine) as conn:
        try:
            person = principals.by_id(conn, principal["id"])
        except Refusal:
            return False
        return plugin_switch.holds_books_view(conn, person)


@_screen_reply
def person(engine, name: str = "owner") -> dict:
    """The principal row by name; refuses unknown or disabled."""
    _check_start(engine)
    with db.read_only(engine) as conn:
        credentials.refuse(name)
        row = conn.execute(select(m.principal).where(m.principal.c.name == name)).mappings().first()
        if row is None:
            raise Refusal(f"There is no principal called {name}.", "no_principal")
        row = dict(row)
        if row["disabled"]:
            raise Refusal(f"The principal {name} is disabled.", "forbidden")
        credentials.screen(row, reject=True)
        return row


@_screen_reply
def books(engine) -> dict:
    """The company, currency, today and set-up flag for the chat's system text."""
    _check_start(engine)
    with db.read_only(engine) as conn:
        try:
            ctx = common.company_ctx(conn)
        except Refusal:
            return {"company": None, "currency": None,
                    "today": common.company_today(None).isoformat(), "set_up": False}
        set_up = conn.execute(select(m.company.c.status).where(
            m.company.c.id == ctx.company_id)).scalar_one() == "ready"
        return {"company": ctx.company_name if set_up else None,
                "currency": ctx.currency if set_up else None,
                "today": ctx.today.isoformat(), "set_up": set_up}
