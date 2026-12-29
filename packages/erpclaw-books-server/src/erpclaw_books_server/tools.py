"""The tool list, the tool calls, and the results for the model.

Each action of the door is one tool. A read tool answers at once; a change
tool makes a card and writes nothing. Then the server asks the chat side to
show the person a link to the card, and the tool call waits for the answer
on the page. The model never gets the card id or the digest.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import timedelta

import anyio
from erpclaw_core import approvals, common, credentials, door, plugins, principals
from erpclaw_core.catalogue import operation_label
from erpclaw_core.db import read_only
from erpclaw_core.plugins import REGISTRY
from mcp.server.elicitation import elicit_url
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.shared.exceptions import MCPError
from mcp.types import (CallToolResult, ListToolsResult, TextContent, Tool,
                       ToolAnnotations)

from . import areas, cards, held, limits, text
from .cards import POSTED, REFUSED, REPLACED, WAITS, Card, CardStore, utcnow
from .kept import KeptSet, loader_on
from .settings import Settings

log = logging.getLogger(__name__)

STATUS_TOOL = "get_approval_status"
#: Seconds that one handshake text stands when no card was answered.
HANDSHAKE_KEEP = 5.0
#: How many cards of the person the status tool lists.
STATUS_CARDS = 10
#: The loader: loads one area of tools into the person's list.
LOADER_TOOL = "load_tools"
#: The chat program's own consent check, before each request to a model's provider: live, the route's consent
#: card, or that the card waits for another person. It runs the consent gate's code, its answer holds no books
#: data, and it is never offered to the model (it is in no tool list).
CONSENT_CHECK_TOOL = "check_consent"
#: A posted card of one of these actions changes the tools a person is offered.
CHANGES_TOOLS = frozenset({"set_up_company", "switch_on_plugin", "switch_off_plugin"})
SESSION_META_KEY = "ai.opencode/sessionID"

#: How long a tools/call result is kept for a repeated call id: the same
#: hour the status tool keeps an outcome. Only the server holds it; no call
#: id reaches the books or the model.
CALL_KEEP = timedelta(hours=1)
#: Bound on kept call results; the oldest answered entries go first.
CALL_MAX = 2000

#: Gives the person for a call. The default reads the access token of the
#: request; a test client in one process has no HTTP and so no token, and
#: passes its own.
PersonResolver = Callable[[object], dict]


def tool_title(name: str) -> str:
    """The action name with spaces and a first capital letter."""
    words = operation_label(name)
    return words[:1].upper() + words[1:]


def annotations_for(action: str) -> ToolAnnotations:
    """The four marks for an action, from its contract and its plugin."""
    contract = REGISTRY.contracts[action]
    plugin = REGISTRY.plugins[REGISTRY.contract_plugin[action]]
    open_world = bool(plugin.manifest.capabilities.network)
    if contract.effect == "read":
        return ToolAnnotations(read_only_hint=True, destructive_hint=False,
                               idempotent_hint=True, open_world_hint=open_world)
    return ToolAnnotations(read_only_hint=False,
                           destructive_hint=(contract.effect == "destructive"),
                           idempotent_hint=False, open_world_hint=open_world)


#: The sentence a decimal-text field carried, so the model sends text. It is
#: said once now, in the one server text (``chatside/system.md``): an offered
#: field keeps its own description only.
DECIMAL_AS_TEXT = "a decimal number as text, for example 48.75"


def _decimal_description(existing: str | None) -> str:
    """The description of a decimal-text field: its own, and nothing added."""
    return (existing or "").rstrip()


def decimals_as_text(schema: dict) -> dict:
    """A tool schema with every decimal offered as text.

    The door refuses a float anywhere in a call, so a field the door reads
    as an exact decimal must never be offered as ``number``: the chat side
    would turn the model's text into a float. Each such field is offered
    with the type ``string`` and its own description; whole numbers stay
    ``integer``. The input is not changed.
    """
    if isinstance(schema, list):
        return [decimals_as_text(value) for value in schema]
    if not isinstance(schema, dict):
        return schema
    out = {key: decimals_as_text(value) for key, value in schema.items()}
    kind = out.get("type")
    if kind == "number":
        out["type"] = "string"
        description = _decimal_description(out.get("description"))
        if description:
            out["description"] = description
        else:
            out.pop("description", None)
        return out
    if isinstance(kind, list) and "number" in kind:
        seen = []
        for entry in kind:
            entry = "string" if entry == "number" else entry
            if entry not in seen:
                seen.append(entry)
        out["type"] = seen[0] if len(seen) == 1 else seen
        description = _decimal_description(out.get("description"))
        if description:
            out["description"] = description
        else:
            out.pop("description", None)
        return out
    # A decimal branch is one whose type was ``number`` before this function
    # converted it: the sentence no longer marks it, but the input still
    # names it. The merge below is unchanged.
    def _was_number(node) -> bool:
        if not isinstance(node, dict):
            return False
        was = node.get("type")
        return was == "number" or (isinstance(was, list) and "number" in was)

    for key in ("anyOf", "oneOf"):
        branches = out.get(key)
        originals = schema.get(key)
        if not (isinstance(branches, list) and branches):
            continue
        if not (isinstance(originals, list) and len(originals) == len(branches)):
            continue
        pairs = [(branch, original) for branch, original in zip(branches, originals) if not (
            isinstance(branch, dict) and branch.get("type") == "null" and set(branch) <= {"type"})]
        if (pairs and any(_was_number(original) for _, original in pairs)
                and all(isinstance(branch, dict) and branch.get("type") == "string"
                        and set(branch) <= {"type", "description"} for branch, _ in pairs)):
            rest = [branch for branch, _ in pairs]
            parts = []
            if out.get("description"):
                parts.append(out["description"])
            parts += [branch["description"] for branch in rest if branch.get("description")]
            merged = " ".join(dict.fromkeys(parts))
            out = {k: v for k, v in out.items() if k != key}
            out["type"] = "string"
            if merged:
                out["description"] = merged
    return out


def open_schema(node):
    """The schema with no ``additionalProperties: false`` at any level. The
    chat program drops keys that a closed schema does not declare, so the
    door never sees them; with an open schema the key reaches the door,
    which refuses it by name (``invalid_field``)."""
    if isinstance(node, dict):
        return {k: open_schema(v) for k, v in node.items()
                if not (k == "additionalProperties" and v is False)}
    if isinstance(node, list):
        return [open_schema(v) for v in node]
    return node


#: The limit keys the slim schema drops: the door checks every one of them
#: on each call whatever the schema says, so the offered schema need not
#: repeat them.
SLIM_LIMIT_KEYS = ("maxLength", "minLength", "maxItems", "minItems",
                   "max_digits", "decimal_places")


def slim_schema(node):
    """The schema without ``default: null`` and without the limit keys.

    An optional field is optional without ``"default": null``, and the door
    checks the limits on each call; so the offered schema drops a ``default``
    of null and the limit keys at every level. A non-null default stays: it
    tells the model what the card will show. A null type stays: only the
    ``default`` key goes, never the ``type``. The input is not changed."""
    if isinstance(node, dict):
        return {k: slim_schema(v) for k, v in node.items()
                if not (k == "default" and v is None)
                and k not in SLIM_LIMIT_KEYS}
    if isinstance(node, list):
        return [slim_schema(v) for v in node]
    return node


def status_tool_def() -> Tool:
    """The one tool that is not an action: this conversation's card state."""
    return Tool(name=STATUS_TOOL, title=tool_title(STATUS_TOOL),
                description=("The state of this conversation's newest approval card. With more than one card "
                             "it also lists the last ten cards of this person here, newest first, from the "
                             "books: what each was, who or what it was for, and whether it is waiting, "
                             "approved, declined, refused or out of date. Use it to tell what became of "
                             "each card that was made."),
                input_schema={"type": "object", "properties": {}},
                annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                            idempotent_hint=True, open_world_hint=False))


def loader_tool_def(lines: list[str], keys: list[str]) -> Tool:
    """The loader: its description is the index of the areas not loaded, and
    its one field takes one of those areas. It changes nothing in the books."""
    area = {"type": "string", "enum": list(keys),
            "description": "The name of one area from the list."}
    return Tool(name=LOADER_TOOL, title=tool_title(LOADER_TOOL),
                description=areas.loader_description(lines),
                input_schema={"type": "object", "properties": {"area": area},
                              "required": ["area"]},
                annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                            idempotent_hint=True, open_world_hint=False))


def conversation_id_from_meta(meta: object) -> str | None:
    """The conversation id from the request metadata, or None.

    The chat program sends its session id under ``ai.opencode/sessionID``;
    it is an opaque value and never a sign-in. The door wants a UUID as
    text, so the id is derived from it.
    """
    if not meta:
        return None
    get = getattr(meta, "get", None)
    session_id = get(SESSION_META_KEY) if callable(get) else None
    if not session_id:
        return None
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "session:" + str(session_id)))


#: The first protocol version with no handshake and no transport session.
MODERN_PROTOCOL = "2026-07-28"


def connection_of(ctx) -> str:
    """The connection that a request came in on, as the protocol knows it: the
    transport session id when the transport has one, else a mark that this
    server puts on the connection; empty for the newer protocol, which has
    neither. A chat program never sends it, and a new
    connection never has the value of an older one."""
    connection = getattr(getattr(ctx, "session", None), "_connection", None)
    if connection is None:
        return ""
    session_id = getattr(connection, "session_id", None)
    if session_id:
        return "session:" + str(session_id)
    if str(getattr(connection, "protocol_version", "")) >= MODERN_PROTOCOL:
        # The newer protocol has no transport session: each request is a
        # connection of its own, so no connection part is told (the key of a
        # kept call is the number, the name and the fields, as it was).
        return ""
    state = getattr(connection, "state", None)
    if isinstance(state, dict):
        return "mark:" + state.setdefault("books_server_connection", uuid.uuid4().hex)
    return ""


def conversation_key(conversation_id: str | None, person: dict) -> str | None:
    """One person's conversation, as the door and the change lock know it.

    The session id is a value of the chat side, never a sign-in: two
    persons may send the same one. The door keeps one waiting card per
    conversation, and a new card ends the one before it; so under one
    session id each person has a conversation of their own, and a person
    ends only that person's waiting cards. With no session id there is no
    conversation (None).
    """
    if conversation_id is None:
        return None
    return str(uuid.uuid5(uuid.UUID(conversation_id), "person:" + str(person.get("id"))))


#: The request data that carries the model route. Our chat program sends the
#: provider and the model id with each MCP request, either as one
#: ``provider/model`` value or as the two sides. The server reads only this
#: request data, never a tool argument, so the model cannot name a route.
#: A request with no route counts as the unknown route.
ROUTE_META_KEY = "erpclaw/route"
ROUTE_META_PROVIDER = "erpclaw/provider"
ROUTE_META_MODEL = "erpclaw/model"
ROUTE_HEADER = "x-erpclaw-route"
ROUTE_HEADER_PROVIDER = "x-erpclaw-provider"
ROUTE_HEADER_MODEL = "x-erpclaw-model"
#: The request data that carries where the chat program sends the model's requests, as ``host:port``. Request data
#: only, never a tool argument or a header: a header is a setting, not the address of the request.
ENDPOINT_META_KEY = "erpclaw/endpoint"


def _route_pair(provider: object, model: object) -> tuple[str | None, str | None]:
    """A provider and model as stripped text, or (None, None) when empty."""
    first = str(provider).strip() if provider else ""
    second = str(model).strip() if model else ""
    if not first or not second:
        return None, None
    return first, second


def route_from_meta(meta: object) -> tuple[str | None, str | None]:
    """The model route from the request metadata, or (None, None).

    The chat program sends ``erpclaw/route`` as ``provider/model`` (the
    provider holds no slash; the model may), or the two sides separately.
    Anything else, including a value with no slash, is no route.
    """
    get = getattr(meta, "get", None)
    if not callable(get):
        return None, None
    try:
        provider = get(ROUTE_META_PROVIDER)
        model = get(ROUTE_META_MODEL)
    except Exception:
        return None, None
    found = _route_pair(provider, model)
    if found != (None, None):
        return found
    try:
        raw = get(ROUTE_META_KEY)
    except Exception:
        return None, None
    if not raw or not isinstance(raw, str):
        return None, None
    text = raw.strip()
    if "/" not in text:
        return None, None
    return _route_pair(*text.split("/", 1))


def route_from_headers(headers: object) -> tuple[str | None, str | None]:
    """The model route from the HTTP headers of one request, or (None, None).

    The same two shapes as the metadata, under ``x-erpclaw-route`` or the
    provider and model headers. Header names match case-insensitively.
    """
    if headers is None:
        return None, None
    get = getattr(headers, "get", None)
    if callable(get):
        try:
            found = _route_pair(get(ROUTE_HEADER_PROVIDER), get(ROUTE_HEADER_MODEL))
            if found != (None, None):
                return found
            raw = get(ROUTE_HEADER)
            if raw and isinstance(raw, str) and "/" in raw.strip():
                return _route_pair(*raw.strip().split("/", 1))
        except Exception:
            return None, None
    try:
        lowered = {str(key).lower(): value for key, value in dict(headers).items()}
    except Exception:
        return None, None
    found = _route_pair(lowered.get(ROUTE_HEADER_PROVIDER), lowered.get(ROUTE_HEADER_MODEL))
    if found != (None, None):
        return found
    raw = lowered.get(ROUTE_HEADER)
    if not raw or not isinstance(raw, str) or "/" not in raw.strip():
        return None, None
    return _route_pair(*raw.strip().split("/", 1))


def route_from_ctx(ctx) -> tuple[str | None, str | None]:
    """The model route of one tools/call, or (None, None) for unknown.

    Metadata first, then the HTTP headers of the request. Both are request
    data the chat program sets; tool arguments are never read here.
    """
    found = route_from_meta(getattr(ctx, "meta", None))
    if found != (None, None):
        return found
    request = getattr(ctx, "request", None)
    return route_from_headers(getattr(request, "headers", None))


def _books_mark(engine):
    """A cheap mark of what can change the offered list outside a call here:
    the record of each plugin (name and status) and whether the set-up is
    done (the company status). None when the books cannot be read."""
    from erpclaw_core import models as _m
    from sqlalchemy import select as _select

    try:
        with read_only(engine) as conn:
            plugins_mark = tuple(
                (str(name), str(status))
                for name, status in conn.execute(
                    _select(_m.plugin_install.c.name, _m.plugin_install.c.status)
                    .order_by(_m.plugin_install.c.name)).all())
            try:
                ctx = common.company_ctx(conn)
                status = conn.execute(_select(_m.company.c.status).where(
                    _m.company.c.id == ctx.company_id)).scalar_one()
            except Exception:
                status = None
            live_consent = False
            if status == "pending":
                c = _m.hosted_books_consent
                live_consent = conn.scalar(_select(_select(c.c.approval_id).where(
                    c.c.company_id == ctx.company_id, c.c.status == "live").exists()))
            return (status, plugins_mark, live_consent)
    except Exception:
        return None


def _list_digest(tools) -> str:
    """A digest of the whole offered list: each tool's name, description and
    input schema, in order. Two lists with the same digest offer the same."""
    payload = [{"name": tool.name, "description": tool.description,
                "input_schema": tool.input_schema} for tool in tools]
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _consent_pending(engine, card_id: str) -> bool:
    from erpclaw_core import models as m
    from sqlalchemy import select

    with read_only(engine) as conn:
        return conn.scalar(select(m.approval.c.status).where(m.approval.c.id == card_id)) == "pending"


def _card_rows(engine, own_conversation: str | None, person: dict, refused_ids: set[str],
               limit: int) -> list[dict]:
    """The last ``limit`` cards that this person made in this conversation, as
    the books keep them, the newest first. Plain values for ``status_card_line``.
    The books hold every card, so a card answered long ago, or before a restart
    of the server, is still here. A waiting card also says whom it waits for."""
    from erpclaw_core import models as m
    from sqlalchemy import select

    company = _consent_company(engine)
    if company is None:
        return []
    table = m.approval
    where = [table.c.company_id == company, table.c.principal_id == str(person.get("id")),
             table.c.conversation_id.is_(None) if own_conversation is None
             else table.c.conversation_id == own_conversation]
    with read_only(engine) as conn:
        outcome = m.operation_outcome
        was_refused = select(outcome.c.key).where(outcome.c.approval_id == table.c.id,
                                                  outcome.c.status == "refused").exists()
        found = conn.execute(select(table.c.id, table.c.contract, table.c.status, table.c.expires_at,
                                    table.c.card_json, was_refused).where(*where).order_by(
            table.c.created_at.desc(), table.c.id.desc()).limit(limit)).all()
    rows = []
    for card_id, contract, status, expires_at, card_json, refused_at_commit in found:
        try:
            card = json.loads(card_json)
        except (TypeError, ValueError):
            card = {}
        rows.append({"id": card_id, "contract": contract, "status": status,
                     "refused": bool(refused_at_commit), "expires_at": expires_at, "card": card if isinstance(card, dict) else {}})
    ready = None
    if any(row["status"] == "pending" for row in rows):
        try:
            ready = {entry.get("card_id") for entry in door.own_waiting(engine, person)}
        except Exception:
            log.exception("the waiting cards could not be read for the status list")
    now = utcnow()
    lines = []
    for row in rows:
        waits_for = None
        if ready is not None:
            waits_for = "you" if row["id"] in ready else "another person"
        lines.append(cards.status_card_line(row, now=now, waits_for=waits_for,
                                            refused=row["refused"] or row["id"] in refused_ids))
    return lines


def _consent_company(engine) -> str | None:
    """The company id for the consent check, whether its setup is done or
    still pending: the consent card may show before setup, so nothing goes
    to a model's provider before the person approves. None when there is no
    company yet."""
    from erpclaw_core import common

    try:
        with read_only(engine) as conn:
            return common.company_ctx(conn).company_id
    except Exception:
        return None


def _consent_card_result(engine, approval_id: str, digest: str, action: str,
                         card: dict, fields: dict, replaces: bool, viewer: dict) -> dict:
    """A door-shaped card result for a consent the server proposed itself.

    The same rows, books and approvable the door builds for its own cards:
    approvable comes from the rights to approve the consent, so only a
    holder of manage_secrets sees Yes. Never called for another action.
    """
    from datetime import timezone as _tz

    from erpclaw_core import models as _m
    from erpclaw_core.common import Refusal as _Refusal
    from sqlalchemy import select as _select

    with read_only(engine) as conn:
        row = dict(conn.execute(
            _select(_m.approval).where(_m.approval.c.id == approval_id)).mappings().one())
        approvable = principals.holds(
            conn, viewer["id"], row["company_id"],
            *principals.rights_to_approve(row["contract"]))
        try:
            prepared_by = principals.by_id(conn, row["principal_id"])["name"]
        except _Refusal:
            prepared_by = row["principal_id"]
        created = row["created_at"]
        aware = created if created.tzinfo else created.replace(tzinfo=_tz.utc)
        prepared_at = aware.astimezone(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    amounts = card.get("amounts") or []
    rows = [{"label": label, "value": value,
             "amounts": [a["value"] for a in amounts
                         if a.get("where") == "lines" and a.get("index") == i]}
            for i, (label, value) in enumerate(card.get("lines", []))]
    books = []
    for i, entry in enumerate(card.get("books", [])):
        hit = [a["value"] for a in amounts if a.get("where") == "books" and a.get("index") == i]
        books.append({"text": entry, "amount": hit[0] if hit else None})
    out = {"kind": "card", "card_id": approval_id, "digest": digest, "action": action,
           "approvable": approvable, "replaces": replaces, "prepared_by": prepared_by,
           "prepared_at": prepared_at, "fields": fields,
           "filled_in": list(card.get("filled_in") or []), "title": card.get("title"),
           "currency": card.get("currency"), "rows": rows, "books": books,
           "warnings": list(card.get("warnings") or []), "footer": card.get("footer")}
    if "business_date" in card:
        out["business_date"] = card["business_date"]
    return out


def _propose_consent_sync(engine, route: dict, person: dict) -> dict:
    """Propose the consent card for one route, as a door-shaped card result.

    Runs in a worker thread. The route comes only from the request data the
    caller already read; tool arguments never reach here. Raises the engine's
    Refusal when the card cannot be made (for example no draft right).

    The server makes this card itself (consent stays out of the door): it is the one call of the approval
    writer outside the door that ``tests/door/test_door_scan.py`` allows.
    The card belongs to no conversation of the engine, so it never ends a
    card that waits in the same chat conversation: both wait, each with its
    own link.
    """
    contract = REGISTRY.contracts["consent_hosted_model"]
    outcome = approvals.propose(engine, contract, dict(route), None, principal=person)
    if outcome.status != "card" or outcome.card is None:
        raise RuntimeError(f"consent proposal ended as {outcome.status}: {outcome.text}")
    return _consent_card_result(engine, outcome.approval_id, outcome.digest,
                                "consent_hosted_model", outcome.card, dict(route),
                                False, person)


#: The one answer to a request that names no model on books that need a consent.
ROUTE_UNKNOWN_TEXT = "The chat program did not name its model, so the books cannot answer."
#: The one answer to a request whose address cannot be read, on books that need a consent. The chat program shows
#: the same words after "Nothing was sent to the model.". A new address on the same settings entry does not help every
#: model (the chat program knows none for an AI SDK package), so the words name an entry that does.
ADDRESS_UNKNOWN_TEXT = ("The books could not read the address your model's data goes to, so they cannot ask for your "
                        "consent. Choose another model, or use a provider entry with the package "
                        "@opencode/ai/providers/openai-compatible and the model's own address (step 7 of the guide). "
                        "Then send your message again.")
#: The one answer to a Muse request that does not go to Muse's fixed address, on books that need a consent. The chat
#: program shows the same words after "Nothing was sent to the model.".
ADDRESS_FIXED_TEXT = ("A muse model's data may go only to api.meta.ai on port 443, and the books could not see that "
                      "yours goes there. In your chat settings, give the provider muse the package "
                      "@opencode/ai/providers/openai-compatible and the baseURL "
                      "https://api.meta.ai/v1, or choose another model. Then send your message again.")
#: The gate's words to the model for a consent card the chat program could not show: the person gets the card
#: from the chat program's own check, so the model gets no link and no page token.
CONSENT_WAITS_YOU_TEXT = "The card is ready. It waits for the person's answer. Then ask for the status."


def consent_live_result() -> dict:
    """The consent check's answer when a live consent covers the route, or none is needed."""
    return {"kind": "consent", "consent": "live"}


def consent_waits_you_result(action: str) -> dict:
    """The gate's answer to the model for a consent card that waits for this person: no link, no page token."""
    return {"kind": "card_waits", "action": action, "waits_for": "you", "text": CONSENT_WAITS_YOU_TEXT}


def route_unknown_result(action: str) -> dict:
    """The refusal for a request with no route: no consent card and no books data."""
    return {"kind": "refusal", "action": action, "code": "route_unknown", "field": None,
            "text": ROUTE_UNKNOWN_TEXT, "choices": [], "next_action": None}


def address_unknown_result(action: str) -> dict:
    """The refusal for a request with no readable address: no consent card and no books data."""
    return {"kind": "refusal", "action": action, "code": "address_unknown", "field": None,
            "text": ADDRESS_UNKNOWN_TEXT, "choices": [], "next_action": None}


def address_fixed_result(action: str) -> dict:
    """The refusal for a Muse request that goes elsewhere: no consent card and no books data."""
    return {"kind": "refusal", "action": action, "code": "address_fixed", "field": None,
            "text": ADDRESS_FIXED_TEXT, "choices": [], "next_action": None}


def _consent_state(engine, company_id: str, route: dict, person: dict) -> tuple[bool, bool]:
    """Whether a live consent covers this route, and whether this person may
    approve a consent card. Runs in a worker thread."""
    from erpclaw_core import hosted_consent

    with read_only(engine) as conn:
        live = hosted_consent.consent_matches_route(
            hosted_consent.live_consent(conn, company_id, route), route)
        may_approve = not person.get("disabled") and principals.holds(
            conn, person["id"], company_id,
            *principals.rights_to_approve("consent_hosted_model"))
    return live, bool(may_approve)


def _consent_refusal(action: str, error) -> dict:
    """A door-shaped refusal for the original action when no consent card exists."""
    from erpclaw_core.common import Refusal as _Refusal

    if isinstance(error, _Refusal):
        return {"kind": "refusal", "action": action, "code": error.code,
                "field": (error.data or {}).get("field"), "text": error.message,
                "choices": [], "next_action": (error.data or {}).get("next_action")}
    return {"kind": "refusal", "action": action, "code": "unknown",
            "field": None, "text": "The consent card could not be made.",
            "choices": [], "next_action": None}


def default_person_resolver(engine) -> PersonResolver:
    """The person for a call, from the access token of the request."""

    def resolve(ctx: object) -> dict:
        from mcp.server.auth.middleware.auth_context import get_access_token

        token = get_access_token()
        if token is None or not token.subject:
            raise RuntimeError("no authenticated person for this call")
        with read_only(engine) as conn:
            return principals.by_id(conn, token.subject)

    return resolve


def page_url(settings: Settings, card: Card) -> str:
    """The link to a card's page."""
    return f"{settings.public_url}/a/{card.page_token}"


def can_show_link(ctx) -> bool:
    """Whether the chat side announced the URL form of requests to the
    person. Read directly: the capability helper of the library does not
    look at the form/url sub-modes (library issue 2965)."""
    caps = ctx.session.client_capabilities
    elicitation = getattr(caps, "elicitation", None) if caps is not None else None
    return getattr(elicitation, "url", None) is not None


def ok_result(payload: dict) -> CallToolResult:
    """Every tool result: one text block that holds JSON, no error."""
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))],
                          is_error=False)


def held_result() -> CallToolResult:
    """The answer to a call of a tool this release holds: one plain line."""
    return CallToolResult(content=[TextContent(type="text", text=held.HELD_LINE)],
                          is_error=True)


def held_field_result(words: str) -> CallToolResult:
    """The answer to a call that names a setting this release holds: one
    plain line."""
    return CallToolResult(
        content=[TextContent(type="text", text=held.HELD_FIELD_LINE.format(words=words))],
        is_error=True)


def not_held(entries: list[dict]) -> list[dict]:
    """The door's tool entries less the tools this release holds, each
    kept entry less the fields this release holds (a copy)."""
    held_now = held.held_tools()
    fields = held.held_fields()
    return [held.without_fields(entry, fields.get(entry["function"]["name"]))
            for entry in entries if entry["function"]["name"] not in held_now]


#: What a withheld reply still says of a change, by the outcome's kind: a saved or refused change must not read as
#: a plain read, or the model may make it again or take it as made.
WITHHELD_OUTCOMES = {
    "posted": f"The change was saved. Do not make it again. {credentials.WITHHELD}",
    "declined": f"The change was declined. {credentials.WITHHELD}",
    "change_asked": f"The person asked for a change. {credentials.WITHHELD}",
    "too_old": f"The card was too old. {credentials.WITHHELD}",
    "refusal": f"The change was refused and not saved. {credentials.WITHHELD}",
}


def withheld_result(result: CallToolResult) -> CallToolResult:
    """The fixed reply in place of one that holds a key. Nothing of the held reply is kept: the outcome's kind is
    taken from the fixed list above, from a status answer's outcome too, and a reply of any other kind is a withheld
    read."""
    try:
        reply = json.loads(result.content[0].text)
        kind = reply.get("kind")
        if kind == "card_status":
            kind = reply.get("outcome", {}).get("kind")
    except (IndexError, AttributeError, ValueError, RecursionError):
        kind = None
    for known, words in WITHHELD_OUTCOMES.items():
        if kind == known:
            return ok_result({"kind": known, "text": words})
    return ok_result({"kind": "read", "text": credentials.WITHHELD})


def _reply_values(result: CallToolResult) -> dict:
    """A tool reply with each text block's JSON decoded, so the check reads value by value."""
    reply = result.model_dump(exclude_none=True)
    for block in reply.get("content") or []:
        try:
            held_data = json.loads(block["text"])
        except (KeyError, ValueError, RecursionError):
            continue
        if isinstance(held_data, (dict, list)):
            block["text"] = held_data
    return reply


def failure_result(action: str, exc: BaseException) -> CallToolResult:
    """The result when the server itself failed. The detail stays in the
    server's log; the model gets a fixed sentence."""
    log.exception("tool %s failed", action)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(
            {"kind": "error", "action": action, "text": "The books server failed."}))],
        is_error=True)


async def expire_card(engine, card: Card) -> None:
    """End a waiting card that passed its too-old time: expire it once
    (a refusal of the door is ignored), then the outcome is too old."""
    async with card.answer_lock:
        if card.state != WAITS:
            return
        cards.mark_expired(card, utcnow())
        try:
            await anyio.to_thread.run_sync(door.expire, engine, card.card_id, card.preparer)
        except Exception:
            pass


async def status_payload(engine, store: CardStore, conversation_id: str | None,
                         person: dict) -> dict:
    """The ``get_approval_status`` answer: the newest card that the person
    who asks prepared in this conversation, as before. With two cards or
    more, ``cards`` follows: the last ten of this person in this
    conversation, the newest first, read from the books, each with what it
    was and whether it waits, is approved, declined, refused or out of date.
    With no session id the conversation is the person's own, never one
    shared by every caller."""
    now = utcnow()
    recent = store.recent_for(conversation_id, now, preparer_id=person.get("id"),
                              limit=STATUS_CARDS)
    for card in recent:
        if cards.expired_due(card, now):
            await expire_card(engine, card)
    if recent:
        card = recent[0]
        if card.state == WAITS:
            approvable = card.card.get("approvable", True)
            answer = cards.status_result("waits",
                                         waits_for="you" if approvable else "another person")
        else:
            answer = cards.status_result("answered", outcome=card.outcome)
    else:
        answer = cards.status_result("none")
    refused = {one.card_id for one in recent if one.state == REFUSED}
    lines = await anyio.to_thread.run_sync(
        _card_rows, engine, conversation_key(conversation_id, person), person, refused,
        STATUS_CARDS)
    if len(lines) > 1 or (lines and not recent):
        answer["cards"] = lines
    return answer


async def nothing_fits_payload(engine, person: dict, name: str, allowed: tuple[str, ...]) -> dict:
    """The door's nothing-fits form for an action that is not offered."""
    entries = not_held(await anyio.to_thread.run_sync(door.tools, engine, person))
    offered = [entry["function"]["name"] for entry in entries if entry["function"]["name"] in allowed]
    return cards.nothing_fits_result(name, offered)


async def decline_from_chat(engine, valid_for: timedelta, card: Card) -> CallToolResult:
    """The chat side said no or cancel to the link request: decline the card
    when it has no answer yet, and answer as for a no on the page."""
    async with card.answer_lock:
        if card.state != WAITS:
            return ok_result(card.outcome)
        try:
            result = await anyio.to_thread.run_sync(
                door.decline, engine, card.card_id, card.preparer)
        except Exception as exc:
            return failure_result(card.action, exc)
        cards.apply_door_answer(card, result, note=None, valid_for=valid_for, now=utcnow())
        return ok_result(card.outcome)


async def stop_card(engine, card: Card) -> None:
    """The chat side cancelled the tool call: decline a card that still
    waits, and end it as stopped. A card with an answer is untouched."""
    async with card.answer_lock:
        if card.state != WAITS:
            return
        cards.mark_stopped(card, utcnow())
        result: dict | None = None
        with anyio.move_on_after(5, shield=True):
            try:
                result = await anyio.to_thread.run_sync(
                    door.decline, engine, card.card_id, card.preparer)
            except Exception:
                result = None
        cards.refine_stopped(card, result)


async def finish_answered(session, elicit_task: asyncio.Task, card: Card) -> CallToolResult:
    """The page answered first: drop the pending link request, send the
    completion notice for it, then return the outcome."""
    if not elicit_task.done():
        elicit_task.cancel()
        try:
            await elicit_task
        except (asyncio.CancelledError, Exception):
            pass
    try:
        await session.send_elicit_complete(card.elicitation_id)
    except Exception:
        pass  # the notice can be lost; the tool result is the real answer
    return ok_result(card.outcome)


async def wait_with_elicitation(ctx, engine, settings: Settings, valid_for: timedelta,
                                card: Card, *, link_in_result: bool = True) -> CallToolResult:
    """Ask the chat side to show the card's link, then wait for the first
    of: an answer on the page, the card too old, or the chat side saying
    no or cancel. An accept only opens the link; the wait goes on. When the
    chat side refuses the link request, the card waits with its link in the
    result, or with none when ``link_in_result`` is off (the gate's consent
    card, whose result goes to the model)."""
    session = ctx.session
    title = card.card.get("title") or card.action
    notice = door.serialize_reply({"message": f"{title}. Open the page to answer.", "url": page_url(settings, card)})
    message, url = notice["message"], notice["url"]
    if url != page_url(settings, card):
        return ok_result({"kind": "refusal", "action": card.action, "code": "credential_refused", "text": url})
    elicit_task = asyncio.ensure_future(
        elicit_url(session, message=message, url=url, elicitation_id=card.elicitation_id))
    answered_task = asyncio.ensure_future(card.event.wait())
    try:
        elicit_settled = False
        while True:
            remaining = (card.expires_at - utcnow()).total_seconds()
            if remaining <= 0:
                await expire_card(engine, card)
                return ok_result(card.outcome)
            waiting = {answered_task} if elicit_settled else {elicit_task, answered_task}
            done, _pending = await asyncio.wait(waiting, timeout=remaining,
                                                return_when=asyncio.FIRST_COMPLETED)
            if answered_task in done:
                return await finish_answered(session, elicit_task, card)
            if elicit_task in done:
                elicit_settled = True
                try:
                    elicited = elicit_task.result()
                except MCPError:
                    if card.outcome is not None:
                        return ok_result(card.outcome)
                    if not link_in_result:
                        return ok_result(consent_waits_you_result(card.action))
                    return ok_result(cards.card_waits_you(card.action, url))
                if elicited.action == "accept":
                    continue
                return await decline_from_chat(engine, valid_for, card)
            # The timeout passed with nothing done: the loop re-checks the expiry.
    except asyncio.CancelledError:
        await stop_card(engine, card)
        raise
    finally:
        for task in (elicit_task, answered_task):
            if not task.done():
                task.cancel()


class BooksServer(Server):
    """The low-level server that declares a tool list that can change: the
    chat program relists tools only on connect and on that notice.

    The text it says at the handshake is made at each read, so a chat that
    connects after the set-up hears the books as they are now."""

    def __init__(self, *args, instructions=None, **kwargs):
        self._instructions_for = instructions if callable(instructions) else (lambda: instructions)
        super().__init__(*args, instructions=None, **kwargs)

    @property
    def instructions(self):
        return self._instructions_for()

    @instructions.setter
    def instructions(self, _value) -> None:
        """The base class sets its own value at start; the text comes from the maker."""

    def create_initialization_options(self, notification_options=None, *args, **kwargs):
        return super().create_initialization_options(
            notification_options or NotificationOptions(tools_changed=True), *args, **kwargs)


def build_mcp_server(engine, settings: Settings, store: CardStore, *,
                     person_resolver: PersonResolver | None = None,
                     valid_for: timedelta | float | int = approvals.VALID_FOR,
                     kept: KeptSet | None = None) -> Server:
    """The MCP server: one tool per offered action, plus the status tool.
    With the loader on: the core, the loaded areas, the status tool and the
    loader (``kept`` holds the loaded areas of each person)."""
    plugins.load_plugins()
    held.held_tools()  # the hold list is read once, at start
    held.held_fields()  # and the held fields
    validity = cards.normalize_valid_for(valid_for)
    resolve = person_resolver or default_person_resolver(engine)
    locks: dict[str, asyncio.Lock] = {}  # by conversation_key: one person's conversation
    relisted: dict[str, asyncio.Event] = {}  # by person: the chat program asked for the tools again
    seen_grants: dict[str, object] = {}  # by person: grants_version when the tools were last listed
    seen_books: dict[str, object] = {}  # by person: the books mark when the tools were last listed
    seen_lists: dict[str, str] = {}  # by person: a digest of the list last given
    # by person: the loaded areas (None: the loader is off, or an allow list is set)
    if not loader_on(settings):
        kept = None
    elif kept is None:
        kept = KeptSet(start_areas=settings.start_areas)
    # by (person, conversation_key, connection, call id, name and fields): the
    # first result of each tools/call, so a repeated call on one connection,
    # with the same id, name and fields, returns it and makes no new card. The
    # same id with another name or other fields is a new call, and so is any
    # call on another connection: a chat program that connects again in the
    # same conversation counts its call ids from the start. The call id is the
    # JSON-RPC request id; it never leaves this process.
    calls: dict[tuple, dict] = {}

    def call_key(person_id: str, own_conv: str | None, request_id: object,
                 name: str, arguments: dict, connection: str) -> tuple | None:
        """The dedup key for a call, or None when the call carries no id. It
        holds the connection too: a call number counts inside one connection,
        so a new connection never gets the answer of an older one."""
        if request_id is None:
            return None
        try:
            rid = str(request_id)
            same = json.dumps([name, arguments], sort_keys=True, default=str, ensure_ascii=True)
        except Exception:
            return None
        return (person_id, own_conv, connection,
                hashlib.sha256(rid.encode("utf-8", errors="surrogatepass")).digest(),
                hashlib.sha256(same.encode("utf-8", errors="surrogatepass")).digest())

    def sweep_calls(now) -> None:
        """Drop call results older than an hour; past the bound, drop the
        oldest answered ones. A call still running is never dropped."""
        old = [key for key, entry in calls.items() if now - entry["at"] >= CALL_KEEP]
        for key in old:
            calls.pop(key, None)
        if len(calls) <= CALL_MAX:
            return
        done_oldest = sorted((key for key, entry in calls.items() if entry["event"].is_set()),
                             key=lambda key: calls[key]["at"])
        for key in done_oldest[:len(calls) - CALL_MAX]:
            calls.pop(key, None)

    async def replay_call(entry: dict) -> CallToolResult:
        """The first result of a repeated call id: the same card while it
        waits, its outcome once answered, or the stored result otherwise."""
        card = entry.get("card")
        now = utcnow()
        if card is not None:
            if cards.expired_due(card, now):
                await expire_card(engine, card)
                return ok_result(card.outcome)
            if card.state == WAITS:
                payload = entry.get("payload")
                if payload is None:
                    if not card.card.get("approvable", True):
                        return ok_result(cards.card_waits_another(card.action))
                    if card.action == "consent_hosted_model":
                        return ok_result(consent_waits_you_result(card.action))
                    return ok_result(cards.card_waits_you(card.action, page_url(settings, card)))
                return ok_result(dict(payload))
            outcome = card.outcome if card.outcome is not None else entry.get("payload")
            return ok_result(dict(outcome))
        payload = entry.get("payload") or {}
        if entry.get("is_error"):
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(payload))], is_error=True)
        return ok_result(dict(payload))

    async def send_list_changed(ctx, person: dict, reason: str) -> None:
        """Tell the chat program that the offered tools changed, and wait
        (2 s at most) until it asked for the list again, before the tool
        result returns: the chat program reads its tool list at the start
        of the next step, and relists in the background."""
        event = relisted.setdefault(str(person.get("id")), asyncio.Event())
        event.clear()
        try:
            await ctx.session.send_tool_list_changed()
            await asyncio.wait_for(event.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            log.warning("no tools/list after tools/list_changed for %s", reason)
        except Exception:
            log.exception("tools/list_changed was not sent after %s", reason)

    async def announce_posted_change(ctx, person: dict, name: str, result: CallToolResult,
                                     loaded: bool = False) -> None:
        """After a posted card that changes the offered tools, tell the chat
        program and wait for the relist before the tool result returns.

        With the loader on, a posted switch-on first loads the areas of its
        plugin (the plugin is a code field of the posted answer), and a load
        of the call itself (``loaded``) goes out with the same one notice.
        """
        posted = False
        payload: dict = {}
        if name in CHANGES_TOOLS:
            try:
                payload = json.loads(result.content[0].text)
                posted = payload.get("kind") == "posted"
            except (IndexError, AttributeError, ValueError):
                posted = False
        if posted and name == "switch_on_plugin" and kept is not None:
            data = payload.get("data")
            plugin = data.get("plugin") if isinstance(data, dict) else None
            kept.load(str(person.get("id")), areas.plugin_areas(plugin))
        if posted or loaded:
            await send_list_changed(ctx, person, name)

    def loader_view(person_id: str, names: list[str], *, sweep: bool = False):
        """With the loader on: the person's offered tools that are not core,
        by area, and those of the areas that are not loaded. None when the
        loader does not apply: it is off, or the door offers set_up_company
        alone (before the set-up). The keep rule runs only with ``sweep``."""
        if kept is None or names == ["set_up_company"]:
            return None
        if sweep:
            kept.sweep(person_id)
        loaded = kept.loaded(person_id)
        grouped = areas.group(names)
        pending = {area: tools for area, tools in grouped.items() if area not in loaded}
        return grouped, pending

    async def build_offered(person: dict, person_id: str, *, sweep: bool) -> list[Tool]:
        """The offered list for one person, as ``tools/list`` returns it: the
        door's entries less the held tools and fields, within the allow list
        when one is set, with schema "full" or the slim schema. With the
        loader on: the core and the loaded areas; the others are in its
        index. The keep rule's sweep runs only when ``sweep`` is set, inside
        ``tools/list`` and nowhere else."""
        entries = not_held(await anyio.to_thread.run_sync(door.tools, engine, person))
        allowed = settings.tools
        view = loader_view(person_id, [entry["function"]["name"] for entry in entries],
                           sweep=sweep)
        pending = view[1] if view is not None else {}
        found = []
        for entry in entries:
            name = entry["function"]["name"]
            if allowed is not None and name not in allowed:
                continue
            if areas.area_of(name) in pending:
                continue
            offered = open_schema(decimals_as_text(
                entry["function"].get("parameters") or {}))
            if settings.schema != "full":
                offered = slim_schema(offered)
            found.append(Tool(name=name, title=tool_title(name),
                              description=entry["function"].get("description"),
                              input_schema=offered,
                              annotations=annotations_for(name)))
        found.append(status_tool_def())
        if pending:
            found.append(loader_tool_def(
                [areas.index_line(area, tools) for area, tools in pending.items()], list(pending)))
        return found

    async def on_list_tools(ctx, params) -> ListToolsResult:
        person = resolve(ctx)
        person_id = str(person.get("id"))
        # The books mark first: a change between this read and the list build
        # is in the list, or moves the mark for the next call.
        mark = await anyio.to_thread.run_sync(_books_mark, engine)
        found = await build_offered(person, person_id, sweep=True)
        waiting = relisted.get(person_id)
        if waiting is not None:
            waiting.set()
        seen_grants[person_id] = person.get("grants_version")
        if mark is not None:
            seen_books[person_id] = mark
        seen_lists[person_id] = _list_digest(found)
        return ListToolsResult(tools=found)

    async def load_area(ctx, person: dict, person_id: str, arguments: dict) -> CallToolResult:
        """The loader's call: check the area, load it, tell the chat program
        and wait for the relist, then answer. An area that is loaded already
        gets the same answer and the notice again (an old list on the chat
        side). A name that is no area, or an area with no offered tool, gets
        ``not_loaded`` and changes nothing."""
        area = arguments.get("area")
        entries = not_held(await anyio.to_thread.run_sync(door.tools, engine, person))
        view = loader_view(person_id, [entry["function"]["name"] for entry in entries])
        kept.used(person_id)
        tools_of = view[0].get(area) if view is not None and isinstance(area, str) else None
        if not tools_of:
            shown = area if isinstance(area, str) else json.dumps(area)
            return ok_result(cards.not_loaded_result(shown, list(view[1]) if view else []))
        kept.load(person_id, [area])
        await send_list_changed(ctx, person, LOADER_TOOL)
        return ok_result(cards.loaded_result(area, tools_of, areas.purpose_of(area)))

    async def keep_after_call(person: dict, person_id: str, name: str, result) -> bool:
        """After a call of the door, with the loader on: today is a day of
        use and the call's area is dated today; the area of the call and
        the area of a named ``next_action`` are loaded when the door offers
        the tool and the area is not loaded. Reads only the tool name and
        the code field ``next_action``. True when the person's set grew."""
        named = result.get("next_action") if isinstance(result, dict) else None
        loaded = kept.loaded(person_id)
        wanted = [(tool, areas.area_of(tool)) for tool in (name, named)]
        missing = [(tool, area) for tool, area in wanted if area is not None and area not in loaded]
        grew = False
        if missing:
            entries = not_held(await anyio.to_thread.run_sync(door.tools, engine, person))
            names = [entry["function"]["name"] for entry in entries]
            if names != ["set_up_company"]:
                grew = kept.load(person_id, [area for tool, area in missing if tool in names])
        kept.used(person_id, areas.area_of(name))
        return grew

    async def consent_gate(ctx, name: str, person: dict, conversation_id: str | None,
                           own_conversation: str | None, owner_state: dict, *,
                           for_chat: bool = False) -> tuple[CallToolResult, Card | None] | None:
        """The consent check before any answer from real books, or None to go on.

        For hosted models, real books (no test or demo mark) need a live consent for the route
        of this request before any books data leaves, for every tool, the
        status tool too, also while the company's setup is pending (the
        consent card may show before setup). The route, with the address the
        chat program sends to, comes only from the request data, never from
        the arguments. A request that names no route is refused
        (``route_unknown``), and so is one with no readable address
        (``address_unknown``) and a Muse request that does not go to Muse's
        fixed address (``address_fixed``): no consent card is made for it and
        no consent covers it. Otherwise the answer is the route's consent
        card: the one that waits for this person and conversation, else a new
        one. When this person may approve it and the chat side announced URL
        requests (with link requests on), the card goes through the link
        request like any other card, and the tool call waits for the answer
        on the page. A Yes on the page in this same call ends the gate with
        no result, so the call goes on with its own action at once. So does a
        Yes on the card of another conversation for the same route (model,
        address and words), which ends this card, when the consent is live at
        the re-read; every other page answer ends the call with that answer's
        outcome. Else the
        answer is ``card_waits`` at once: "you" when this person may approve
        it, else "another person". Neither holds a link for the model: the
        person gets the card from the chat program's own check. The same code
        answers that check (``for_chat``): there "you" holds the card's link,
        for the chat program to give the person, never the model.
        """
        from erpclaw_core import hosted_consent

        try:
            marked = await anyio.to_thread.run_sync(door.books_marked, engine)
        except Exception as exc:
            return failure_result(name, exc), None
        if marked:
            return None
        try:
            company_id = await anyio.to_thread.run_sync(_consent_company, engine)
        except Exception as exc:
            return failure_result(name, exc), None
        if not company_id:
            return None
        provider, model = route_from_ctx(ctx)
        meta = getattr(ctx, "meta", None)
        loopback = meta.get("erpclaw/keyless-loopback") if isinstance(meta, dict) else None
        endpoint = meta.get(ENDPOINT_META_KEY) if isinstance(meta, dict) else None
        route = hosted_consent.route_for_request(provider, model, keyless_loopback=loopback, endpoint=endpoint)
        if hosted_consent.route_is_unknown(route):
            return ok_result(route_unknown_result(name)), None
        if hosted_consent.is_local_ollama(route):
            return None
        if not route["endpoint_host"]:
            refused = address_fixed_result if route["provider"] == "muse" else address_unknown_result
            return ok_result(refused(name)), None
        try:
            live, may_approve = await anyio.to_thread.run_sync(
                _consent_state, engine, company_id, route, person)
        except Exception as exc:
            return failure_result(name, exc), None
        if live:
            return None
        consent_lock = None
        if own_conversation is not None:
            consent_lock = locks.setdefault(own_conversation, asyncio.Lock())
        acquired = False
        try:
            if consent_lock is not None:
                await consent_lock.acquire()
                acquired = True
                # The wait for the lock may have outlasted the consent: another
                # call may have held it while the owner approved. Re-check, so
                # no second card is made for a route that is live now.
                live_again, may_approve = await anyio.to_thread.run_sync(
                    _consent_state, engine, company_id, route, person)
                if live_again:
                    return None
            card = cards.waiting_consent_for(store, conversation_id, person.get("id"), route, utcnow())
            if card is not None and not await anyio.to_thread.run_sync(_consent_pending, engine, card.card_id):
                card = None
            if card is None:
                try:
                    card_result = await anyio.to_thread.run_sync(
                        _propose_consent_sync, engine, route, person)
                except Exception as exc:
                    from erpclaw_core.common import Refusal as _Refusal

                    if isinstance(exc, _Refusal):
                        return ok_result(_consent_refusal(name, exc)), None
                    return failure_result(name, exc), None
                card = store.add(card_result=card_result, preparer=person,
                                 conversation_id=conversation_id, valid_for=validity)
            owner_state["card"] = card
            if not may_approve:
                return ok_result(cards.card_waits_another(card.action)), card
            if settings.link_request != "auto" or not can_show_link(ctx):
                if for_chat:
                    return ok_result(cards.card_waits_you(
                        card.action, page_url(settings, card))), card
                return ok_result(consent_waits_you_result(card.action)), card
            # Like any other card: ask the chat side to show the link and wait
            # for the answer on the page. The tool result holds no link.
            result = await wait_with_elicitation(ctx, engine, settings, validity, card,
                                                 link_in_result=for_chat)
            if card.state == POSTED:
                # The page said Yes: its answer committed the consent before
                # the card woke this wait, so the call goes on with its own
                # action and returns that result alone. Every other answer
                # keeps the call's end as before.
                cards.note_told(card, None)
                return None
            if card.state == REPLACED:
                # A card of another conversation for this same route got the Yes, and the books ended this one
                # with it. The call goes on only while a consent for the route is live, read again here; a card
                # ended by a withdrawal finds none and ends the call with its own words.
                live_now, _ = await anyio.to_thread.run_sync(_consent_state, engine, company_id, route, person)
                if live_now:
                    cards.note_told(card, None)
                    return None
            return result, card
        finally:
            if acquired:
                consent_lock.release()

    async def consent_check(ctx, person: dict, conversation_id: str | None,
                            own_conversation: str | None) -> CallToolResult:
        """The chat program's check before each request to a model's provider:
        live, the route's consent card, or that it waits for another person.
        The gate's own code with its own rules; the answer holds no books data
        and goes to the chat program only."""
        stopped = await consent_gate(ctx, CONSENT_CHECK_TOOL, person, conversation_id,
                                     own_conversation, {"card": None}, for_chat=True)
        await refresh_tools(ctx, person, str(person["id"]), CONSENT_CHECK_TOOL)
        if stopped is None:
            return ok_result(consent_live_result())
        return stopped[0]

    async def refresh_tools(ctx, person: dict, person_id: str, name: str) -> None:
        rights_changed = (person_id in seen_grants
                          and seen_grants[person_id] != person.get("grants_version"))
        if rights_changed:
            # Rights change outside the server; the offered list already
            # differs, so tell the chat program before this call's result.
            seen_grants[person_id] = person.get("grants_version")
        reason: str | None = None
        if person_id in seen_books:
            # A card answered on a page after its call ended can switch on a
            # plugin or finish the set-up with no call of this person in
            # between. When the books mark moved since the list last given,
            # build the list now and tell the chat program only when it
            # differs from the list last given. One notice per call, also
            # when a rights change is seen with it.
            try:
                mark = await anyio.to_thread.run_sync(_books_mark, engine)
                if mark is not None and mark != seen_books[person_id]:
                    seen_books[person_id] = mark
                    found = await build_offered(person, person_id, sweep=False)
                    if _list_digest(found) != seen_lists.get(person_id):
                        reason = "books change"
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the books change check failed for %s", name)
        if reason is None and rights_changed:
            reason = "rights change"
        if reason is not None:
            await send_list_changed(ctx, person, reason)

    async def run_owned_call(ctx, name: str, arguments: dict, person: dict, person_id: str,
                             conversation_id: str | None, own_conversation: str | None,
                             owner_state: dict) -> tuple[CallToolResult, Card | None]:
        """One tools/call with a fresh call id: the behaviour as before."""
        await refresh_tools(ctx, person, person_id, name)
        if name != STATUS_TOOL and settings.tools is not None and name not in settings.tools:
            try:
                return ok_result(await nothing_fits_payload(engine, person, name, settings.tools)), None
            except Exception as exc:
                return failure_result(name, exc), None
        if name != "set_up_company":
            stopped = await consent_gate(ctx, name, person, conversation_id, own_conversation,
                                         owner_state)
            if stopped is not None:
                return stopped
            # Past the consent gate: this answer may tell the answers of earlier cards.
            owner_state["cleared"] = True
        if name == STATUS_TOOL:
            try:
                return ok_result(await status_payload(engine, store, conversation_id, person)), None
            except Exception as exc:
                return failure_result(name, exc), None
        # The loader is on only with no allow list, so it is free of that check.
        if kept is not None and name == LOADER_TOOL:
            try:
                return await load_area(ctx, person, person_id, arguments), None
            except Exception as exc:
                return failure_result(name, exc), None
        contract = REGISTRY.contracts.get(name)
        lock = None
        if contract is not None and contract.effect != "read" and own_conversation is not None:
            lock = locks.setdefault(own_conversation, asyncio.Lock())
        acquired = False
        try:
            if lock is not None:
                await lock.acquire()
                acquired = True
            # A call that cannot show a card (the private server of one `erpclaw run`) gets a card that waits for
            # the person on its page: the engine makes it with the waiting life, which the card's page then keeps.
            waits_on_page = not can_show_link(ctx)
            try:
                result = await anyio.to_thread.run_sync(
                    lambda: door.act(engine, name, arguments, person, own_conversation,
                                     waits_on_page=waits_on_page))
            except Exception as exc:
                return failure_result(name, exc), None
            grew = False
            if kept is not None:
                try:
                    grew = await keep_after_call(person, person_id, name, result)
                except Exception:
                    log.exception("the kept set was not updated after %s", name)
            if isinstance(result, dict) and result.get("kind") == "read":
                result = limits.cut_read(result)
            if not isinstance(result, dict) or result.get("kind") != "card":
                if grew:
                    await send_list_changed(ctx, person, name)
                return ok_result(result), None
            answered, card = await card_path(ctx, engine, settings, store, validity, person,
                                             conversation_id, result, _seen=owner_state)
            await announce_posted_change(ctx, person, name, answered, grew)
            return answered, card
        finally:
            if acquired:
                lock.release()

    def tell_meanwhile(result: CallToolResult, card: Card | None, cleared: bool, person: dict,
                       conversation_id: str | None, telling: list[Card]) -> CallToolResult:
        """The answer of one call, with one line for each card of this person in this conversation that got its
        answer after its own call said that it waits ("Approved meanwhile: ..."), each card one time. Only an
        answer that passed the consent gate carries the lines; the reply check of every answer screens them, and
        the cards put in ``telling`` are marked told only when the answer passed that check."""
        try:
            payload = json.loads(result.content[0].text)
        except (IndexError, AttributeError, ValueError, RecursionError):
            payload = None
        if card is not None:
            cards.note_told(card, payload)
        if not cleared or not isinstance(payload, dict):
            return result
        held = cards.answered_meanwhile(store, conversation_id, person.get("id"), utcnow(), STATUS_CARDS)
        if not held:
            return result
        telling.extend(one for one, _line in held)
        payload["meanwhile"] = [line for _one, line in held]
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(payload))],
                              is_error=result.is_error)

    async def call_tool(ctx, params, telling: list[Card]) -> CallToolResult:
        name = params.name
        if name in held.held_tools():
            return held_result()
        words = held.held_field_named(name, params.arguments)
        if words is not None:
            return held_field_result(words)
        arguments = dict(params.arguments or {})
        request_id = getattr(ctx, "request_id", None)
        get_meta = getattr(ctx.meta, "get", None)
        incoming_session = get_meta(SESSION_META_KEY) if callable(get_meta) else None
        if any(isinstance(value, str) and credentials.check_typed(value) for value in (incoming_session, request_id)):
            return ok_result({"kind": "refusal", "code": "credential_refused", "text": credentials.CREDENTIAL_REFUSED})
        conversation_id = conversation_id_from_meta(ctx.meta)
        try:
            person = resolve(ctx)
        except Exception as exc:
            return failure_result(name, exc)
        person_id = str(person.get("id"))
        own_conversation = conversation_key(conversation_id, person)
        if name == CONSENT_CHECK_TOOL:
            try:
                return await consent_check(ctx, person, conversation_id, own_conversation)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return failure_result(name, exc)
        key = call_key(person_id, own_conversation, request_id, name, arguments,
                       connection_of(ctx))
        if key is None:
            own_state: dict = {"card": None}
            result, card = await run_owned_call(
                ctx, name, arguments, person, person_id, conversation_id,
                own_conversation, own_state)
            return tell_meanwhile(result, card, bool(own_state.get("cleared")), person,
                                  conversation_id, telling)
        sweep_calls(utcnow())
        while True:
            entry = calls.get(key)
            if entry is not None:
                if entry["event"].is_set():
                    gated = entry["name"] != "set_up_company" or name != "set_up_company"
                    if gated:
                        stopped = await consent_gate(ctx, name, person, conversation_id, own_conversation, {})
                        if stopped is not None:
                            return stopped[0]
                    return tell_meanwhile(await replay_call(entry), entry.get("card"), gated, person,
                                          conversation_id, telling)
                try:
                    await entry["event"].wait()
                except asyncio.CancelledError:
                    raise
                continue
            entry = {"name": name, "at": utcnow(), "event": asyncio.Event(),
                     "card": None, "payload": None, "is_error": False}
            calls[key] = entry
            sweep_calls(utcnow())
            break
        owner_state: dict = {"card": None}
        try:
            result, card = await run_owned_call(
                ctx, name, arguments, person, person_id, conversation_id,
                own_conversation, owner_state)
            try:
                payload = json.loads(result.content[0].text)
            except (IndexError, AttributeError, ValueError):
                payload = {}
            entry["card"] = card
            entry["payload"] = payload
            entry["is_error"] = bool(result.is_error)
            entry["event"].set()
            return tell_meanwhile(result, card, bool(owner_state.get("cleared")), person,
                                  conversation_id, telling)
        except asyncio.CancelledError:
            card = owner_state.get("card")
            if card is not None and card.outcome is not None:
                entry["card"] = card
                entry["payload"] = dict(card.outcome)
                entry["is_error"] = False
                entry["event"].set()
            else:
                calls.pop(key, None)
                entry["event"].set()
            raise
        except Exception:
            calls.pop(key, None)
            entry["event"].set()
            raise

    async def on_call_tool(ctx, params) -> CallToolResult:
        # Screen tool-call replies, including approval outcomes, replays and the loader.
        # The cards whose lines this answer carries are told only when it passes the check; a withheld answer
        # leaves them for the next one.
        telling: list[Card] = []
        told = False
        try:
            with credentials.checked_logs(), door.screened_by_caller():
                result = await call_tool(ctx, params, telling)
            if credentials.check(_reply_values(result)):
                return withheld_result(result)
            told = True
            return result
        finally:
            cards.settle_told(telling, told)

    async def card_path(ctx, engine, settings: Settings, store: CardStore, validity: timedelta,
                        person: dict, conversation_id: str | None, result: dict,
                        _seen: dict | None = None) -> tuple[CallToolResult, Card]:
        card = store.add(card_result=result, preparer=person,
                         conversation_id=conversation_id, valid_for=validity)
        if _seen is not None:
            _seen["card"] = card
        if not result.get("approvable", False):
            return ok_result(cards.card_waits_another(card.action)), card
        if settings.link_request != "auto" or not can_show_link(ctx):
            return ok_result(cards.card_waits_you(card.action, page_url(settings, card))), card
        return await wait_with_elicitation(ctx, engine, settings, validity, card), card

    handshake: dict = {"text": None, "stamp": None, "at": 0.0}

    def handshake_text() -> str:
        """The text for one connection, from the books as they are now. The
        handshake knows no route (the chat program sends it with each tool
        call), so on books without the test or demo mark no consent is live
        for it, and the text holds no books data (text.build). The books are
        read again after any answered card and after ``HANDSHAKE_KEEP``
        seconds; between those a connection gets the last text, so a burst of
        connections costs one read."""
        try:
            person = resolve(None)
        except Exception:
            person = None  # the handshake may carry no sign-in: the text then says the role in general words
        who = (person.get("id"), person.get("grants_version")) if person else None
        stamp = (cards.answers_seen(), who)
        if (handshake["text"] is not None and handshake["stamp"] == stamp
                and time.monotonic() - handshake["at"] < HANDSHAKE_KEEP):
            return handshake["text"]
        try:
            with door.screened_by_caller():
                said = text.build(engine, loader=kept is not None, person=person)
        except Exception:
            log.exception("the handshake text could not be built")
            said = text.TOOLS + (f" {text.LOADER}" if kept is not None else "")
        if credentials.check(said):
            said = f"{credentials.WITHHELD} {text.TOOLS}"
            if kept is not None:
                said += f" {text.LOADER}"
            if credentials.check(said):
                said = credentials.WITHHELD
        handshake.update(text=said, stamp=stamp, at=time.monotonic())
        return said

    return BooksServer("books", instructions=handshake_text,
                       on_list_tools=on_list_tools, on_call_tool=on_call_tool)
