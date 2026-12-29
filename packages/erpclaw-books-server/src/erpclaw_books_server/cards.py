"""The cards of this server process.

A card is a door card result plus the page token, the request id for the
chat side, the preparer, the conversation, its state, its outcome for the
model, and the time when it is too old. Cards live in memory only: there
is no table for them. A restart empties the store: the waiting page then
lists a person's own waiting cards again from the approvals the engine
keeps, under fresh page tokens minted for them, until they expire.

The ``async`` handlers of the tool server and of the page read and change
the store on the event loop. The waiting payload is built in a worker
thread and mints store entries for this person's own cards when the map
does not cover them (after a restart); one lock guards every read and
change, held only for short synchronous sections, never across an
``await``. A door call runs in a worker thread and gets plain values.
"""
from __future__ import annotations

import asyncio
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from erpclaw_core import credentials

WAITS = "waits"
POSTED = "posted"
DECLINED = "declined"
CHANGE_ASKED = "change_asked"
TOO_OLD = "too_old"
STOPPED = "stopped"
REPLACED = "replaced"
REFUSED = "refused"

ANSWERED_KEEP = timedelta(hours=1)

#: ``newest_for`` with no person: the newest card of any person.
ANY_PERSON = object()

_LOCK = threading.RLock()
"""Guards the card store and every card in it.

The event loop and the waiting payload's worker thread both reach the
store (the worker mints entries for this person's own cards after a
restart), so every read and change takes this lock. Sections are short
and synchronous and never span an ``await``, so neither side stalls the
other.
"""


_ANSWERS = 0


def answers_seen() -> int:
    """How many door answers this process has applied to cards. The handshake
    text is read again when it grows: an answered card can set the books up."""
    return _ANSWERS


def utcnow() -> datetime:
    """The current time as an aware UTC datetime."""
    return datetime.now(timezone.utc)


def parse_prepared_at(stamp: str) -> datetime:
    """The door's ``prepared_at`` (``...Z``) as an aware UTC datetime."""
    try:
        parsed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        return parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def card_expires_at(card_result: dict, valid_for: timedelta) -> datetime:
    """When a door card result's card stops: its own ``expires_at`` (a card that waits for another person lives
    longer), else ``prepared_at`` plus ``valid_for``, the default for a card that names no life."""
    stamp = card_result.get("expires_at")
    if isinstance(stamp, str) and stamp:
        try:
            return parse_prepared_at(stamp)
        except ValueError:
            pass
    return parse_prepared_at(card_result["prepared_at"]) + valid_for


def seconds_left(card: dict, now: datetime, default: timedelta | None = None) -> int | None:
    """Seconds a card has left, for every countdown that shows one: its ``expires_in_sec`` (the page's card JSON),
    else its ``expires_at`` (a door card result), else, with ``default``, its ``prepared_at`` plus that default.
    None when the card names none of these; the caller keeps its own default then."""
    raw = card.get("expires_in_sec")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0, int(raw))
    for key, extra in (("expires_at", timedelta(0)), ("prepared_at", default)):
        stamp = card.get(key)
        if extra is None or not isinstance(stamp, str) or not stamp:
            continue
        try:
            at = parse_prepared_at(stamp) + extra
        except ValueError:
            return 0
        return max(0, int((at - now).total_seconds()))
    return None


def normalize_valid_for(valid_for: timedelta | float | int) -> timedelta:
    """A validity as a timedelta; a plain number means that many seconds."""
    if isinstance(valid_for, timedelta):
        return valid_for
    return timedelta(seconds=float(valid_for))


@dataclass
class Card:
    """One stored card. ``card`` is the door's card result (it holds the
    card id and the digest, which never leave this process). ``outcome`` is
    the model-facing result once the card has an answer. ``version`` starts
    at 1 and grows by one with each fresh card under this page token: a page
    sends it with its Yes, so a page that shows an older card cannot approve
    the fresh one. It is neither the card id nor the digest."""

    seq: int
    page_token: str
    elicitation_id: str
    card_id: str
    digest: str
    action: str
    card: dict
    preparer: dict
    conversation_id: str | None
    expires_at: datetime
    state: str = WAITS
    outcome: dict | None = None
    note: str | None = None
    answered_at: datetime | None = None
    posted: dict | None = None
    refusal_text: str | None = None
    fresh_note: bool = False
    replaced_by_token: str | None = None
    answered_by: str | None = None
    answered_by_id: str | None = None
    version: int = 1
    # The model heard that this card waits (its call answered ``card_waits``), and whether the card's answer has
    # been told to the model since: the next answer of a tool in the same conversation tells it, one time.
    waits_heard: bool = False
    # Minted by ``ensure_card`` from the books' list (a read of the waiting list), not stored by the call that
    # made the card. That call, when it stores the card after the read, takes this entry over: one card, one link.
    minted: bool = False
    answer_told: bool = False
    # An answer of a tool carries this card's line and waits for its reply check: no other answer takes the line.
    answer_telling: bool = False
    event: asyncio.Event = field(default_factory=asyncio.Event)
    # Serializes the answer door-calls for this card (page yes/no/change, the
    # expiry decline, the chat-side decline, the stop clean-up): the check, the
    # door call and the apply run under it, so the first answer wins and a
    # card that already has an answer is never declined again.
    answer_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)


def expired_due(card: Card, now: datetime) -> bool:
    """Whether a waiting card has passed its too-old time."""
    return card.state == WAITS and now >= card.expires_at


class CardStore:
    """The cards of this process, by page token."""

    def __init__(self) -> None:
        self._cards: dict[str, Card] = {}
        self._seq = 0

    def __len__(self) -> int:
        with _LOCK:
            return len(self._cards)

    def add(self, *, card_result: dict, preparer: dict, conversation_id: str | None,
            valid_for: timedelta) -> Card:
        """Keep a door card result under a fresh page token.

        A read of the waiting list may have minted an entry for this card
        between the door making it and this call (``ensure_card``). The
        entry is then taken over, with the preparer and conversation of the
        call, so the card keeps one page token: an answer on either link is
        the answer of the one card, and the call that waits on it hears it.
        """
        with _LOCK:
            for card in self._cards.values():
                if (card.minted and card.card_id == card_result["card_id"]
                        and card.digest == card_result["digest"]):
                    card.minted = False
                    card.card = card_result
                    card.action = card_result.get("action", "") or card.action
                    card.preparer = dict(preparer)
                    card.conversation_id = conversation_id
                    card.expires_at = card_expires_at(card_result, valid_for)
                    return card
            self._seq += 1
            expires_at = card_expires_at(card_result, valid_for)
            card = Card(seq=self._seq, page_token=credentials.fresh_token(lambda: secrets.token_urlsafe(32)),
                        elicitation_id=secrets.token_urlsafe(16),
                        card_id=card_result["card_id"], digest=card_result["digest"],
                        action=card_result.get("action", ""), card=card_result,
                        preparer=dict(preparer), conversation_id=conversation_id,
                        expires_at=expires_at)
            self._cards[card.page_token] = card
            return card

    def sweep(self, now: datetime) -> None:
        """Drop cards answered more than an hour ago."""
        with _LOCK:
            old = [token for token, card in self._cards.items()
                   if card.answered_at is not None and now - card.answered_at >= ANSWERED_KEEP]
            for token in old:
                del self._cards[token]

    def by_token(self, token: str, now: datetime) -> Card | None:
        """The card for a page token, after dropping hour-old answers."""
        with _LOCK:
            self.sweep(now)
            return self._cards.get(token)

    def newest_for(self, conversation_id: str | None, now: datetime, *,
                   preparer_id: object = ANY_PERSON) -> Card | None:
        """The newest kept card of a conversation, or None.

        With ``preparer_id``, only a card that this person prepared: the
        conversation id is a value of the chat side and never a sign-in, so
        two persons may send the same one, or none at all. A card that the
        waiting page stored names no preparer id and never matches; no
        preparer id (None) matches no card.
        """
        with _LOCK:
            self.sweep(now)
            if preparer_id is None:
                return None
            best: Card | None = None
            for card in self._cards.values():
                if card.conversation_id != conversation_id:
                    continue
                if preparer_id is not ANY_PERSON and card.preparer.get("id") != preparer_id:
                    continue
                if best is None or card.seq > best.seq:
                    best = card
            return best

    def recent_for(self, conversation_id: str | None, now: datetime, *,
                   preparer_id: object, limit: int = 10) -> list[Card]:
        """The last ``limit`` kept cards that this person prepared in a
        conversation, the newest first. The same match as ``newest_for``."""
        with _LOCK:
            self.sweep(now)
            if preparer_id is None or preparer_id is ANY_PERSON:
                return []
            found = [card for card in self._cards.values()
                     if card.conversation_id == conversation_id
                     and card.preparer.get("id") == preparer_id]
            found.sort(key=lambda card: card.seq, reverse=True)
            return found[:limit]

    def newest_waiting(self, conversation_id: str | None, now: datetime,
                       exclude_token: str | None = None) -> Card | None:
        """The newest waiting card of a conversation, or None."""
        with _LOCK:
            self.sweep(now)
            best: Card | None = None
            for card in self._cards.values():
                if card.conversation_id != conversation_id or card.state != WAITS:
                    continue
                if card.page_token == exclude_token:
                    continue
                if best is None or card.seq > best.seq:
                    best = card
            return best


# --- results for the model --------------------------------------------------
# Never a card id, never a digest, never a page token. The link appears only
# in the one "the chat side cannot show a link" result.

def posted_result(action: str, text: str | None, data: dict | None, *, approved_by: str | None = None,
                  warnings: list | None = None) -> dict:
    """The posted answer. A person's Yes says who approved the card, and the answer carries the warnings that the
    card showed, so the model can tell the person what was shown."""
    if approved_by and text:
        text = f"{text} {approved_by} approved the card."
    out = {"kind": "posted", "action": action, "text": text, "data": data}
    if approved_by:
        out["approved_by"] = approved_by
    if warnings:
        out["warnings"] = [str(line) for line in warnings]
    return out


def declined_result(action: str, text: str | None) -> dict:
    return {"kind": "declined", "action": action, "text": text}


def change_asked_result(action: str, note: str) -> dict:
    return {"kind": "change_asked", "action": action, "note": note,
            "text": "The person asked for a change. Nothing was saved. "
                    "Prepare a new card that follows the note."}


def too_old_result(action: str) -> dict:
    return {"kind": "too_old", "action": action,
            "text": "The card was not answered in time. Nothing was saved."}


def card_waits_another(action: str) -> dict:
    return {"kind": "card_waits", "action": action, "waits_for": "another person",
            "text": "The card is ready. It waits for a person who may approve it."}


def card_waits_you(action: str, link: str) -> dict:
    return {"kind": "card_waits", "action": action, "waits_for": "you", "link": link,
            "text": "The card is ready. Open the link to answer. Then ask for the status."}


def card_waits_for(action: str, link: str, *, may_approve: bool) -> dict:
    """The waiting result for the person who asked: "you" with the link only
    when that person may approve the card, else "another person" and no link.
    The server's own consent card answers this way too."""
    if not may_approve:
        return card_waits_another(action)
    return card_waits_you(action, link)


def status_result(status: str, *, waits_for: str | None = None, outcome: dict | None = None) -> dict:
    out: dict = {"kind": "card_status", "status": status}
    if waits_for is not None:
        out["waits_for"] = waits_for
    if outcome is not None:
        out["outcome"] = outcome
    return out


#: What the books say of a card, as the words of ``status_card_line``.
BOOKS_WORDS = {"pending": "waiting", "approved": "approved", "consumed": "approved",
               "declined": "declined", "expired": "out of date",
               "superseded": "out of date", "invalidated": "out of date"}

#: The rows of a books card that tell cards of one action apart: who it is
#: for, and how much. Read from the card the books keep, never from the
#: fields the model sent.
PARTY_LABELS = ("customer", "supplier", "vendor", "employee", "party", "name")
TOTAL_LABELS = ("total", "amount", "grand total")
ABOUT_LIMIT = 160


def card_about(card_json: dict) -> str | None:
    """The party and the total rows of a books card, as one short text, or
    None when the card has neither."""
    rows = card_json.get("lines") if isinstance(card_json, dict) else None
    found: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if not (isinstance(row, (list, tuple)) and len(row) == 2
                and all(isinstance(part, str) for part in row)):
            continue
        label, value = row
        key = label.strip().lower()
        if key in PARTY_LABELS and "party" not in found:
            found["party"] = f"{label.strip()}: {value.strip()}"
        elif key in TOTAL_LABELS and "total" not in found:
            found["total"] = f"{label.strip()}: {value.strip()}"
    about = ", ".join(found[kind] for kind in ("party", "total") if kind in found)
    return about[:ABOUT_LIMIT] or None


def status_card_line(row: dict, *, now: datetime, waits_for: str | None = None,
                     refused: bool = False) -> dict:
    """One card of the status list, from the card the books keep: what it was
    and what became of it. It holds no card id, no digest, no page token and
    no link. ``refused``: the server saw the engine refuse the answer. A card
    the books still hold as waiting but past its time is out of date."""
    status = row.get("status")
    state = BOOKS_WORDS.get(status, "out of date")
    expires = row.get("expires_at")
    if state == "waiting" and isinstance(expires, datetime):
        stamp = expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)
        if stamp <= now:
            state = "out of date"
    if refused:
        state = "refused"
    card_json = row.get("card") if isinstance(row.get("card"), dict) else {}
    line = {"action": row.get("contract"),
            "title": card_json.get("title") or str(row.get("contract") or "").replace("_", " "),
            "state": state}
    about = card_about(card_json)
    if about:
        line["about"] = about
    if state == "waiting" and waits_for:
        line["waits_for"] = waits_for
    return line


#: The first words of the line that tells the answer of a card that the model heard waiting, by the card's
#: state. A card that ran out of time or was replaced got no answer of a person, and is not told.
MEANWHILE_WORDS = {POSTED: "Approved meanwhile", DECLINED: "Declined meanwhile",
                   CHANGE_ASKED: "Change asked meanwhile", REFUSED: "Not saved meanwhile"}
REFUSED_MEANWHILE = "The approval was refused. Nothing was saved."


def note_told(card: Card, payload: object) -> None:
    """What one answer of a tool told the model of its own card: that it waits, or its answer."""
    with _LOCK:
        if isinstance(payload, dict) and payload.get("kind") == "card_waits":
            card.waits_heard = True
        elif card.state != WAITS:
            card.answer_told = True


def meanwhile_line(card: Card) -> str:
    """One line for a card that got its answer after its call said that it waits: the answer's own text. A card
    that did not post is named by its title and by the party and total rows of the card, as the status list
    names it: the text of a decline names no card."""
    words = MEANWHILE_WORDS[card.state]
    outcome = card.outcome if isinstance(card.outcome, dict) else {}
    text = outcome.get("text") if isinstance(outcome.get("text"), str) else ""
    title = card.card.get("title") if isinstance(card.card.get("title"), str) else ""
    title = (title or card.action.replace("_", " ")).strip().rstrip(".")
    rows = card.card.get("rows")
    about = card_about({"lines": [[row.get("label"), row.get("value")] for row in rows
                                  if isinstance(row, dict)] if isinstance(rows, list) else []})
    if about:
        title = f"{title} ({about})"
    if card.state == POSTED:
        return f"{words}: {text.strip() or title + '.'}"
    if card.state == CHANGE_ASKED:
        return f"{words}: {title}. Nothing was saved. The note: {card.note or ''}".rstrip()
    if card.state == REFUSED:
        # The engine's refusal speaks to the person who answered (their grants, their page), and this line goes
        # to the person who made the card: fixed words.
        return f"{words}: {title}. {REFUSED_MEANWHILE}"
    return f"{words}: {title}. {text.strip()}".rstrip()


def answered_meanwhile(store: CardStore, conversation_id: str | None, preparer_id: object,
                       now: datetime, limit: int = 10) -> list[tuple[Card, str]]:
    """The cards, with their lines, of this person in this conversation that the model heard waiting and that got
    their answer since, the first answered first, at most ``limit``. A card is held here for the one answer that
    carries its line; ``settle_told`` marks it told when that answer passed the reply check, or frees it for the
    next answer. The same match as ``recent_for``: a card of another person or of another conversation is never
    told."""
    with _LOCK:
        store.sweep(now)
        if preparer_id is None or preparer_id is ANY_PERSON:
            return []
        found = [card for card in store._cards.values()
                 if card.conversation_id == conversation_id and card.preparer.get("id") == preparer_id
                 and card.waits_heard and not card.answer_told and not card.answer_telling
                 and card.state in MEANWHILE_WORDS]
        found.sort(key=lambda card: (card.answered_at or now, card.seq))
        held = []
        for card in found[:limit]:
            card.answer_telling = True
            held.append((card, meanwhile_line(card)))
        return held


def settle_told(held: list[Card], told: bool) -> None:
    """The end of the answer that carried the lines of ``held``: told when it passed the reply check."""
    with _LOCK:
        for card in held:
            card.answer_telling = False
            if told:
                card.answer_told = True


def nothing_fits_result(action: str, actions: list[str]) -> dict:
    return {"kind": "nothing_fits", "action": action,
            "text": f"ERPClaw has no action called {action}. Nothing was changed.",
            "actions": list(actions)}


def loaded_result(area: str, tools: list[str], purpose: str) -> dict:
    """The loader's answer when the area's tools are in the list now. The
    text is a plain sentence with no tool name: the chat page shows it."""
    return {"kind": "loaded", "area": area, "tools": list(tools),
            "text": f"Ready: {purpose or area}."}


def not_loaded_result(area: str, areas: list[str]) -> dict:
    """The loader's answer for a name that is no area, or an area with no
    tool to offer. Not a refusal: an area is never the owner's choice."""
    return {"kind": "not_loaded", "area": area, "areas": list(areas),
            "text": f"ERPClaw has no tool area called {area}."}


STOPPED_TEXT = "Not saved. Nothing changed in your books."


def mark_expired(card: Card, now: datetime) -> None:
    """End a waiting card as too old, with its outcome. Set before the
    expiry's door call, so the card is declined exactly once."""
    with _LOCK:
        card.state = TOO_OLD
        card.answered_at = now
        card.outcome = too_old_result(card.action)
        card.event.set()


def mark_stopped(card: Card, now: datetime) -> None:
    """End a waiting card as stopped, with a tentative declined outcome that
    the stop's door answer refines. Set before the door call."""
    with _LOCK:
        card.state = STOPPED
        card.answered_at = now
        card.outcome = declined_result(card.action, STOPPED_TEXT)
        card.event.set()


def refine_stopped(card: Card, result: dict | None) -> None:
    """Refine a stopped card's outcome from its decline's door answer."""
    if not isinstance(result, dict):
        return
    with _LOCK:
        if result.get("kind") == "declined":
            card.outcome = declined_result(card.action, result.get("text", STOPPED_TEXT))
        elif result.get("kind") == "refusal":
            card.outcome = dict(result)


def apply_door_answer(card: Card, result: dict, *, note: str | None,
                      valid_for, now: datetime, person: dict | None = None) -> None:
    """Apply the door's answer to a yes, no, change or chat-side decline.

    Total: every door kind maps to a state and an outcome, and a fresh card
    replaces the stored one while the wait goes on (no outcome, no event).
    """
    global _ANSWERS
    with _LOCK:
        _ANSWERS += 1
        _apply_door_answer(card, result, note=note, valid_for=valid_for, now=now)
        if person is not None and card.state != WAITS and card.answered_by is None:
            # The shown name is screened; the id is what says whose answer this was.
            card.answered_by_id = person.get("id")
            card.answered_by = credentials.screen(person.get("name") or card.card.get("prepared_by"))


def _apply_door_answer(card: Card, result: dict | None, *, note: str | None,
                       valid_for, now: datetime) -> None:
    """The locked body of ``apply_door_answer``."""
    kind = result.get("kind") if isinstance(result, dict) else None
    action = (result.get("action") if isinstance(result, dict) else None) or card.action
    if kind == "posted":
        card.state = POSTED
        card.posted = result
        card.answered_at = now
        card.outcome = posted_result(action, result.get("text"), result.get("data"),
                                     approved_by=result.get("approved_by"),
                                     warnings=(card.card or {}).get("warnings"))
        card.event.set()
    elif kind == "declined":
        card.answered_at = now
        if note is not None:
            card.state = CHANGE_ASKED
            card.note = note
            card.outcome = change_asked_result(action, note)
        else:
            card.state = DECLINED
            card.outcome = declined_result(action, result.get("text"))
        card.event.set()
    elif kind == "card":
        card.card_id = result["card_id"]
        card.digest = result["digest"]
        card.action = action
        card.card = result
        card.expires_at = card_expires_at(result, valid_for)
        card.fresh_note = True
        card.version += 1
    elif kind == "refusal":
        code = result.get("code")
        card.answered_at = now
        if code == "expired":
            card.state = TOO_OLD
            card.outcome = too_old_result(action)
        elif code == "superseded":
            card.state = REPLACED
            card.outcome = dict(result)
        elif code == "declined":
            card.state = DECLINED
            card.outcome = declined_result(action, result.get("text"))
        else:
            card.state = REFUSED
            card.refusal_text = result.get("text")
            card.outcome = dict(result)
        card.event.set()
    else:
        card.state = REFUSED
        card.refusal_text = "The engine refused the approval."
        card.answered_at = now
        card.outcome = {"kind": "refusal", "action": action, "code": "unknown",
                        "text": "The engine refused the approval.",
                        "choices": [], "next_action": None}
        card.event.set()


def ensure_card(store: CardStore, card_result: dict, valid_for) -> Card:
    """The stored entry for a door card id, minting one when missing."""
    with _LOCK:
        wanted = card_result.get("card_id")
        for card in store._cards.values():
            if card.card_id == wanted:
                return card
        card = store.add(card_result=card_result,
                         preparer={"name": card_result["prepared_by"]},
                         conversation_id=None, valid_for=valid_for)
        card.minted = True
        return card


class Links(dict):
    """A card-id-to-link map that mints links for cards it does not cover.

    ``links_for`` builds it on the event loop for the waiting payload. The
    payload itself is built in a worker thread; for this person's own cards
    from the engine (after a restart) it mints missing links here, under
    the store lock, instead of leaving those cards out.
    """

    def __init__(self, store: CardStore, valid_for, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.store = store
        self.valid_for = valid_for

    def mint(self, entry: dict) -> tuple[str, int]:
        """The page link and version for a door card entry, minting the
        stored card when missing. Atomic under the store lock, from any
        thread; the caller pairs the version with this entry's content."""
        with _LOCK:
            card = ensure_card(self.store, entry, self.valid_for)
            link = "/a/" + card.page_token
            self[entry["card_id"]] = link
            return link, card.version


def links_for(store: CardStore, door_cards, valid_for) -> Links:
    """Each door card id to its page link, minting tokens when missing."""
    with _LOCK:
        return Links(store, valid_for,
                     {entry["card_id"]: "/a/" + ensure_card(store, entry, valid_for).page_token
                      for entry in door_cards})


def versions_for(store: CardStore, door_cards, valid_for) -> dict:
    """Each door card id to the version of its stored card, minting when missing.

    Call it next to ``links_for``, with no ``await`` between: the stored card
    then still holds that door card, so the version belongs to what is shown.
    """
    with _LOCK:
        return {entry["card_id"]: ensure_card(store, entry, valid_for).version
                for entry in door_cards}


def version_differs(card: Card, sent) -> bool:
    """Whether a version that a page sent is not the stored card's version.

    ``sent`` is the raw value of the request: a number from JSON, or digits
    from a form. Anything else is not the version of the stored card.
    """
    if isinstance(sent, bool):
        return True
    if isinstance(sent, int):
        return sent != card.version
    if isinstance(sent, str) and sent.isascii() and sent.isdigit():
        return int(sent) != card.version
    return True


def waiting_consent_for(store: CardStore, conversation_id: str | None, preparer_id: object,
                         route: dict, now) -> Card | None:
    """The newest waiting consent card of this person and conversation for the
    same route, or None.

    The route is the full fields the server built from the request data
    (provider, model, host and digest). A card for another route does not
    count. Expired cards are skipped; the caller makes a fresh one.
    """
    with _LOCK:
        best: Card | None = None
        for card in store._cards.values():
            if card.conversation_id != conversation_id:
                continue
            if card.preparer.get("id") != preparer_id:
                continue
            if card.action != "consent_hosted_model" or card.state != WAITS:
                continue
            if expired_due(card, now):
                continue
            fields = card.card.get("fields") or {}
            if not all(fields.get(name) == route.get(name) for name in
                       ("provider", "model_id", "endpoint_host", "route_digest")):
                continue
            if best is None or card.seq > best.seq:
                best = card
        return best


def for_waiting(store: CardStore, person_name: str, person_id: str) -> dict:
    """This person's stored cards as JSON with links, newest first: the
    cards they prepared, and the cards they answered (under done)."""
    from .page import card_json

    with _LOCK:
        now = utcnow()
        store.sweep(now)
        own: list[tuple] = []
        done: list[tuple] = []
        answered: set[str] = set()
        for card in store._cards.values():
            # An answerer's shown name is screened, so their answer is known by their id.
            answered_here = card.answered_by_id == person_id
            if not (card.card.get("prepared_by") == person_name
                    or card.preparer.get("name") == person_name
                    or answered_here):
                continue
            entry = card_json(card, now)
            if card.card.get("books_view"):
                entry["books_view"] = True
            entry["link"] = f"/a/{card.page_token}"
            key = (card.card.get("prepared_at") or "", card.seq)
            if card.state == WAITS:
                own.append((key, entry))
            else:
                done.append((key, entry))
                if answered_here:
                    answered.add(entry["link"])
        own.sort(key=lambda item: item[0], reverse=True)
        done.sort(key=lambda item: item[0], reverse=True)
        return {"own": [entry for _, entry in own],
                "done": [entry for _, entry in done], "answered": answered}
