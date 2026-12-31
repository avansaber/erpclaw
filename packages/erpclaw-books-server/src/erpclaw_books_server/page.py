"""The approval page routes.

``GET /a/{token}`` shows the card as plain HTML with the three answers;
``GET /api/cards/{token}`` shows it as JSON; the three ``POST`` routes
answer it. The page works only in the open mode; without it
every route answers 403. An unknown token gets 404 with no detail, and
the first answer wins: a second answer gets the stored state and calls
the door no more. Never a card id, never a digest.

A page sends the ``version`` of the card it shows with its Yes, its No and
its Change. An answer for another version than the stored card's calls the
door not at all: it gets the stored (fresh) card, and the person answers
again. So a page that shows an older card can neither approve nor decline
the fresh card.

A person approves the version of the card that they saw, so a Yes must name
it. On a waiting card, a Yes with no version, or with a version that is not
a whole number, calls the door not at all: it gets 409 with
``{"error": "This page is out of date. Open the card again."}`` and nothing
posts. On a card that waits no more it gets the stored state, as every later
answer does. (A No or a Change with no version still declines: declining
posts nothing.)

A batch Yes (``POST /api/waiting/yes``) names several waiting cards, each by
its token with the version its card showed. Each card passes the guards of a
single Yes on its own, under its own answer lock only, one card after the
other in the order sent, and is approved alone, in its own transaction, so
one card's answer never holds back or undoes another's. A JSON client gets
one result per card in that order; a browser goes back to the waiting page
with one summary line and one line for each card.

On the signed-in Waiting page, a consent approver can select a live hosted connection and click Withdraw.
The form posts its grant ID, provider and model to ``POST /api/consents/withdraw``. The door prepares the
withdrawal card for that person. A Yes on the card withdraws the selected consent without a model request.

In the open mode every page route also needs the open-mode token of the
start (``open_gate``): the cookie after the first load, else 403. The first
load carries the token in the URL; the server keeps it in a cookie and
answers at once with a redirect to the same path without the query, so the
address bar and the access log keep no token.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import uuid
from collections import Counter
from datetime import timedelta
from functools import partial
from urllib.parse import quote, unquote, unquote_plus

import anyio
from erpclaw_core import consent_withdrawal, credentials, db, door, feedback, files, principals, uploads
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, now as engine_now
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import JSONResponse as StarletteJSONResponse
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import cards, due_work, exports, signin, tools, views, waiting
from .cards import (CHANGE_ASKED, POSTED, REFUSED, REPLACED, WAITS, Card,
                    CardStore, utcnow)
from .settings import OPEN_TOKEN_COOKIE, OPEN_TOKEN_QUERY, Settings

log = logging.getLogger(__name__)

NOTE_MAX = 500
NO_VERSION = object()
OUT_OF_DATE = "This page is out of date. Open the card again."
OPEN_TOKEN_NEEDED = "open_token_needed"

#: What one card of a batch Yes came to, in the order the summary line counts them, with the summary's word.
BATCH_COUNTS = (("posted", "posted"), ("fresh_card", "changed since shown"), ("refused", "refused"),
                ("out_of_date", "out of date"), ("not_waiting", "no longer waiting"), ("too_old", "too old"),
                ("not_found", "not found"), ("server_failed", "failed"))
#: The words of a card of a batch Yes that did not post; a posted card has the books' own words.
BATCH_WORDS = {
    "fresh_card": "It changed since you saw it. Nothing was saved. A fresh card waits for your OK.",
    "refused": "The books did not accept this answer. Nothing was saved.",
    "out_of_date": OUT_OF_DATE,
    "not_waiting": "This card no longer waits. Nothing was saved.",
    "too_old": "This card is too old. Nothing was saved. Ask again in the chat.",
    "not_found": "This card is no longer here. Nothing was changed.",
    "server_failed": "The server failed. Nothing was saved.",
}
NOTHING_CHOSEN = "No card was chosen. Nothing was saved."


def _token_matches(sent: object, token: str) -> bool:
    """Whether a presented token equals the expected one, compared in
    constant time. Anything but an equal string is False, never an error:
    ``compare_digest`` on ``str`` raises for non-ASCII input, so both
    sides are compared as bytes."""
    if not isinstance(sent, str):
        return False
    return hmac.compare_digest(sent.encode("utf-8"), token.encode("utf-8"))


def open_gate(request: Request, settings: Settings) -> Response | None:
    """The open-mode token check for one page request.

    None when the request may pass: the open mode is off, or the request
    carries the right token in its cookie. A first load with the right
    token in the URL gets the cookie and a redirect to the same path
    without the query; its query is cleared from the scope before
    answering, so the access log keeps no token. Anything else gets 403,
    and in the open mode without a token every request gets 403: the gate
    fails closed. Tokens are compared in constant time.
    """
    if not settings.open_page:
        return None
    token = settings.open_token
    if not token:
        return JSONResponse({"error": OPEN_TOKEN_NEEDED}, status_code=403)
    if _token_matches(request.cookies.get(OPEN_TOKEN_COOKIE), token):
        return None
    if _token_matches(request.query_params.get(OPEN_TOKEN_QUERY), token):
        request.scope["query_string"] = b""
        answer = RedirectResponse(request.url.path, status_code=302)
        answer.set_cookie(OPEN_TOKEN_COOKIE, token, path="/", httponly=True,
                          samesite="strict")
        return answer
    return JSONResponse({"error": OPEN_TOKEN_NEEDED}, status_code=403)


class JSONResponse(StarletteJSONResponse):
    """Render page API replies through the same serializer as tool results."""
    def __init__(self, content, *args, card_tokens=(), **kwargs):
        self.card_tokens = card_tokens
        super().__init__(content, *args, **kwargs)

    def render(self, content):
        render = super().render
        return door.serialize_reply(content, encode=lambda item: render(item).decode("utf-8"),
                                    card_tokens=self.card_tokens).encode("utf-8")


def _screen_headers(response: Response) -> None:
    for index, (key, raw) in enumerate(response.raw_headers):
        value = raw.decode("latin-1")
        if not credentials.check([value, unquote(value)]):
            continue
        if key == b"content-disposition":
            mode = "inline" if raw.startswith(b"inline;") else "attachment"
            safe = _file_disposition(mode, _header_name(value)).encode("latin-1")
        elif key == b"location":
            safe = b"/waiting"
        elif key == b"content-type":
            safe = b"application/octet-stream"
        else:
            safe = f"Withheld (field {index + 1}).".encode()
        response.raw_headers[index] = (key, safe)


def gate_endpoint(handler, settings: Settings):
    """Run the open-mode token check before a page endpoint."""
    async def wrapped(request: Request) -> Response:
        with credentials.checked_logs():
            response = open_gate(request, settings)
            if response is None:
                response = await handler(request)
        _screen_headers(response)
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("text/"):
            page = response.body.decode(response.charset)
            shown = door.serialize_reply(page, html=content_type.startswith("text/html"))
            if page != shown:
                response.body = shown.encode(response.charset)
                response.headers["content-length"] = str(len(response.body))
        return response

    return wrapped


def _header_name(value: str) -> str:
    """The file name a Content-Disposition value carries, decoded for screening."""
    star = re.search(r"filename\*=UTF-8''([^;]+)", value, re.I)
    if star:
        return unquote(star.group(1))
    plain = re.search(r'filename="([^"]*)"', value, re.I)
    return plain.group(1) if plain else ""


def _file_disposition(mode: str, name: str) -> str:
    name = credentials.strip_key(name) or "file"
    if not name.isascii():
        return f"{mode}; filename*=UTF-8''{quote(name, safe='')}"
    return f'{mode}; filename="{name}"'


def _is_browser_form(request: Request) -> bool:
    """Whether the request is a plain browser form post: a form content type
    plus ``text/html`` in ``Accept``, as the waiting page sends it. Such an
    answer gets a redirect to the waiting page; every other client gets JSON."""
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    wants_html = "text/html" in (request.headers.get("accept") or "").lower()
    return ctype == "application/x-www-form-urlencoded" and wants_html


def _due_work_html(line: str, csrf: str, due: bool) -> str:
    """The due-work notice for the waiting page: the one line, and Prepare when something is ``due``.

    A fixed button, no words read: it posts to ``/api/due-work/prepare``,
    which calls ``due_work.prepare``. The page holds no due-work logic of
    its own; the line comes from ``due_work.current_notice``.
    """
    said = '<article class="card"><p>' + html.escape(line) + "</p>"
    if not due:
        return said + "</article>"
    return (
        said +
        '<div class="answers">'
        '<form method="post" action="/api/due-work/prepare">'
        f'<input type="hidden" name="csrf" value="{html.escape(str(csrf), quote=True)}">'
        '<button type="submit" class="yes">Prepare</button>'
        "</form></div></article>"
    )


def _consents_html(consents: list[dict], csrf: str) -> str:
    """The live hosted-model consents for the waiting page, each with a Withdraw button.

    Each button posts its consent's provider and model to ``/api/consents/withdraw``, which makes the withdrawal
    card through the door; the page holds no consent logic of its own.
    """
    token = html.escape(str(csrf), quote=True)
    items = []
    for consent in consents:
        words = f"{consent['label']}, given by {consent['given_by']} on {consent['given_on']}."
        fields = consent["fields"]
        items.append(
            "<li><p>" + html.escape(words) + "</p>"
            '<form method="post" action="/api/consents/withdraw">'
            f'<input type="hidden" name="csrf" value="{token}">'
            f'<input type="hidden" name="provider" value="{html.escape(fields["provider"], quote=True)}">'
            f'<input type="hidden" name="model" value="{html.escape(fields["model"], quote=True)}">'
            f'<input type="hidden" name="consent_id" value="{html.escape(fields["consent_id"], quote=True)}">'
            '<button type="submit" class="no">Withdraw</button>'
            "</form></li>")
    return ('<article class="card"><p>Hosted model consents recorded in your books. '
            "Choose a consent to review its withdrawal.</p><ul>" + "".join(items) + "</ul></article>")


def _withdrawable(engine, person: dict) -> list[dict]:
    """The live consents this person is offered to withdraw: none unless they hold approve, post and
    manage_secrets, as the door offers the withdrawal."""
    with db.read_only(engine) as conn:
        try:
            company_id = company_ctx(conn).company_id
        except Refusal:
            return []
        if person.get("disabled") or not consent_withdrawal.may_withdraw(conn, person["id"], company_id):
            return []
        return consent_withdrawal.live_consents(conn, company_id)


async def _sent_pick(request: Request) -> dict:
    """Read the selected consent from either version of the page form."""
    if request.headers.get("content-type", "").split(";")[0] == "application/json":
        try:
            body = await request.json()
        except ValueError:
            return {}
        if not isinstance(body, dict):
            return {}
    else:
        body = await request.form()
    return {key: body[key] for key in ("provider", "model", "consent_id") if key in body}


async def _end_superseded_consents(engine, store: CardStore, result: dict, validity) -> None:
    """After a posted consent or withdrawal, the waiting consent cards that the books ended with it end here too:
    a Yes ends the other cards of its own route and the cards of older words of its connection, a withdrawal ends
    every card of its connection. Each shows the words and the code the books ended it with."""
    if result.get("kind") != "posted" or result.get("action") not in (consent_withdrawal.NAME,
                                                                       consent_withdrawal.CONSENT):
        return
    with cards._LOCK:
        waiting = {card.card_id for card in store._cards.values()
                   if card.action == consent_withdrawal.CONSENT and card.state == WAITS}
    if not waiting:
        return

    def superseded():
        a = m.approval
        with db.read_only(engine) as conn:
            return {aid: json.loads(decision) for aid, decision in conn.execute(
                select(a.c.id, a.c.decision_json).where(a.c.id.in_(waiting), a.c.status == "superseded"))}

    ended = await anyio.to_thread.run_sync(superseded)
    with cards._LOCK:
        for card in store._cards.values():
            if card.state == WAITS and card.card_id in ended:
                decision = ended[card.card_id]
                cards.apply_door_answer(card, {"kind": "refusal", "action": card.action,
                                               "code": decision.get("code") or "superseded", "field": None,
                                               "text": decision["text"], "choices": [], "next_action": None},
                                        note=None, valid_for=validity, now=utcnow())


def _is_version_number(sent) -> bool:
    """Whether the version sent with an answer is a whole number, as a page
    sends it: a number from JSON (never a boolean), or digits from a form.

    ``NO_VERSION``, text, a fraction, null or a list are not.
    """
    if isinstance(sent, bool):
        return False
    if isinstance(sent, int):
        return True
    return isinstance(sent, str) and sent.isascii() and sent.isdigit()


def card_json(card: Card, now) -> dict:
    """The card as JSON for the page API."""
    shown = card.card
    out: dict = {"state": card.state, "action": card.action,
                 "fields": shown.get("fields"), "title": shown.get("title"),
                 "currency": shown.get("currency"), "rows": shown.get("rows"),
                 "books": shown.get("books"), "warnings": shown.get("warnings"),
                 "filled_in": shown.get("filled_in", []), "footer": shown.get("footer"),
                 "prepared_by": shown.get("prepared_by"), "prepared_at": shown.get("prepared_at"),
                 "approvable": shown.get("approvable"), "replaces": shown.get("replaces"),
                 "expires_in_sec": max(0, int((card.expires_at - now).total_seconds())),
                 "version": card.version}
    if "business_date" in shown:
        out["business_date"] = shown["business_date"]
    if isinstance(shown.get("photo"), dict):
        out["photo"] = dict(shown["photo"])
    if card.state == POSTED and isinstance(card.posted, dict):
        out["text"] = card.posted.get("text")
        out["data"] = card.posted.get("data")
        out["amounts"] = card.posted.get("amounts")
        out["ledger"] = card.posted.get("ledger")
    if card.state == CHANGE_ASKED:
        out["note"] = card.note
    if card.state == REFUSED:
        out["text"] = card.refusal_text
    if card.answered_by is not None:
        out["approved_by"] = card.answered_by
    return door.serialize_reply(out)


def card_photo_bytes(engine, card: Card) -> bytes | None:
    """The bytes of the photo a card shows, or None. While the card waits: the held upload of its read set. After
    it posted: the file kept under the card's operation key. Any other card (declined, too old, replaced, refused)
    has none, even while its upload is still held. The bytes must have the card's sha256."""
    photo = card.card.get("photo") if isinstance(card.card, dict) else None
    if not isinstance(photo, dict) or card.state not in (WAITS, POSTED):
        return None
    with db.read_only(engine) as conn:
        row = conn.execute(select(m.approval).where(m.approval.c.id == card.card_id)).mappings().first()
        if row is None:
            return None
        ctx = company_ctx(conn, company_id=row["company_id"])
        data = None
        if card.state == WAITS and row["status"] == "pending":
            held = [ref[1] for ref in json.loads(row["read_set_json"])
                    if isinstance(ref, list) and len(ref) >= 2 and ref[0] == "upload"]
            for uid in held:
                upload = conn.execute(select(m.upload).where(
                    m.upload.c.id == uid, m.upload.c.company_id == row["company_id"],
                    m.upload.c.expires_at > engine_now())).mappings().first()
                if upload is None or upload["sha256"] != photo.get("sha256"):
                    continue
                try:
                    data = uploads.holding_path(files.root_dir(conn), row["company_id"], uid).read_bytes()
                except (OSError, files.FileCheckFailed):
                    data = None
                break
        elif card.state == POSTED:
            kept = conn.execute(
                select(m.attachment.c.file_id).join(m.file_object, m.file_object.c.id == m.attachment.c.file_id)
                .where(m.attachment.c.company_id == row["company_id"],
                       m.attachment.c.operation_key == row["operation_key"],
                       m.attachment.c.removed_at.is_(None),
                       m.file_object.c.sha256 == photo.get("sha256"))).scalars().first()
            if kept is not None:
                try:
                    data = files.get(ctx, kept)
                except Refusal:
                    data = None
    if data is None or hashlib.sha256(data).hexdigest() != photo.get("sha256"):
        return None
    return data


def _sign_in_html() -> str:
    """The sign-in form: fields name and code, button Sign in."""
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Sign in</title>
<style>
body { font-family: system-ui, sans-serif; margin: 2em auto; max-width: 30em; padding: 0 1em; }
label { display: block; margin-top: 0.8em; }
input { width: 100%; padding: 0.4em; margin-top: 0.2em; }
button { margin-top: 1em; padding: 0.4em 1.2em; }
#oops { color: #b91c1c; }
</style></head>
<body><h1>Sign in</h1>
<form id="signin" method="post" action="/api/sign-in">
<label for="name">Name</label><input id="name" name="name" type="text" autocomplete="username">
<label for="code">Code</label><input id="code" name="code" type="text" autocomplete="one-time-code">
<button type="submit">Sign in</button>
<p id="oops" hidden></p></form>
<script>
(function () {
  var form = document.getElementById("signin");
  var oops = document.getElementById("oops");
  form.onsubmit = function (e) {
    e.preventDefault();
    var name = document.getElementById("name").value;
    var code = document.getElementById("code").value;
    fetch("/api/sign-in", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: name, code: code})})
      .then(function (r) {
        if (r.ok) { window.location = "/waiting"; return; }
        oops.hidden = false; oops.textContent = "That name or code does not work.";
      })
      .catch(function () {
        oops.hidden = false; oops.textContent = "That name or code does not work.";
      });
  };
})();
</script></body></html>"""


async def _sent_and_note(request: Request) -> tuple[str | None, object]:
    """The forged-request token sent (header wins) and the raw note, from JSON or form."""
    header = request.headers.get("x-csrf")
    try:
        body = await request.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        csrf = body.get("csrf")
        sent = header if isinstance(header, str) else (csrf if isinstance(csrf, str) else None)
        return sent, body.get("note")
    try:
        form = await request.form()
    except Exception:
        form = None
    if form is not None:
        csrf = form.get("csrf")
        sent = header if isinstance(header, str) else (csrf if isinstance(csrf, str) else None)
        return sent, form.get("note")
    return (header if isinstance(header, str) else None), None


async def _sent_version(request: Request):
    """The card version that came with an answer, from JSON or form, or
    ``NO_VERSION`` when the request holds none."""
    try:
        body = await request.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        return body.get("version", NO_VERSION)
    try:
        form = await request.form()
    except Exception:
        form = None
    if form is not None and "version" in form:
        return form.get("version")
    return NO_VERSION


async def _sent_cards(request: Request) -> list[tuple[object, object]]:
    """The cards a batch Yes names, in the order sent: each a page token with the version its card showed
    (``NO_VERSION`` when none came). From JSON, ``{"cards": [{"token": ..., "version": ...}]}``; from a form, one
    ``card`` field for each selected card, ``token:version``. An entry of another shape names no card."""
    try:
        body = await request.json()
    except Exception:
        body = None
    if isinstance(body, dict):
        sent = body.get("cards")
        if not isinstance(sent, list):
            return []
        return [(entry.get("token"), entry.get("version", NO_VERSION)) if isinstance(entry, dict)
                else (None, NO_VERSION) for entry in sent]
    try:
        form = await request.form()
    except Exception:
        return []
    out: list[tuple[object, object]] = []
    for value in form.getlist("card"):
        if not isinstance(value, str):
            out.append((None, NO_VERSION))
            continue
        token, colon, version = value.rpartition(":")
        out.append((token, version) if colon else (value, NO_VERSION))
    return out


def batch_summary(results: list[dict]) -> str:
    """The one line a batch Yes ends with: how many of its cards came to each outcome, each card counted once."""
    if not results:
        return NOTHING_CHOSEN
    counts = Counter(result["outcome"] for result in results)
    return ", ".join(f"{counts[code]} {word}" for code, word in BATCH_COUNTS if counts[code]) + "."


def _batch_line(result: dict) -> dict:
    """A card's line on the waiting page after a batch Yes: its title, its words, and the link to its fresh card
    when it changed since it was shown (the same page token holds the fresh card)."""
    shown = result.get("card") or {}
    return {"title": shown.get("title") or shown.get("action"), "text": result["text"],
            "link": f"/a/{result['token']}" if result["outcome"] == "fresh_card" else None}


async def _approvable_for(engine, card: Card, person: dict) -> bool:
    """Recomputed approvable for the session person, through the door only.

    A card only the owner may prepare and approve (``door.OWNER_ONLY``) is
    approvable only for the owner, on a card the owner prepared; the card's own
    warning says why. Its commit refuses every other card.
    """
    if card.action in door.OWNER_ONLY:
        try:
            owner = await anyio.to_thread.run_sync(door.person, engine)
        except Exception:
            return False
        return (person.get("id") == owner["id"] and card.card.get("prepared_by") == owner["name"]
                and bool(card.card.get("approvable", True)))
    if person.get("name") == card.card.get("prepared_by") and card.card.get("approvable", True):
        return True
    try:
        found = await anyio.to_thread.run_sync(door.waiting, engine, person)
    except Exception:
        return False
    return any(isinstance(entry, dict) and entry.get("card_id") == card.card_id
               for entry in found)


async def _may_view_card(engine, card: Card, person: dict) -> bool:
    """Whether the session person may read this card: they hold `view` on its company, or the card withdraws a
    hosted model consent and they hold the rights to withdraw one."""
    def check() -> bool:
        with db.read_only(engine) as conn:
            company_id = conn.execute(select(m.approval.c.company_id).where(
                m.approval.c.id == card.card_id)).scalar_one_or_none()
            if company_id is None:
                return False
            if principals.holds(conn, person["id"], company_id, "view"):
                return True
            return (card.action == consent_withdrawal.NAME
                    and consent_withdrawal.may_withdraw(conn, person["id"], company_id))

    try:
        return await anyio.to_thread.run_sync(check)
    except Exception:
        log.exception("card view check failed")
        return False


async def _deliver_waiting_mail(engine) -> None:
    """Deliver the waiting mail of these books, as the test runner does after an approval.

    A failed delivery never changes the approval: the mail stays waiting and the
    card result stands as the door wrote it.
    """
    try:
        from sqlalchemy.engine import Engine as _SAEngine

        if isinstance(engine, _SAEngine):
            from erpclaw_core import outbox

            await anyio.to_thread.run_sync(outbox.deliver_pending, engine)
    except Exception:
        log.exception("the page posted a card but its mail was not delivered")


async def _open_approver(engine, card: Card) -> dict:
    """The waiting-list person (the owner), through the door only."""
    return await anyio.to_thread.run_sync(door.person, engine)


def page_routes(engine, settings: Settings, store: CardStore,
                valid_for: timedelta | float | int,
                due_state: due_work.DueWorkState | None = None) -> list[Route]:
    """The page routes for the web program. ``due_state`` is the daily timer's memory, for the due-work line."""
    _install_access_log_screen()
    validity = cards.normalize_valid_for(valid_for)
    secure = settings.public_url.startswith("https")
    # The last batch Yes of each person (in the open mode, of the open page): its id, its summary line and its
    # lines, shown once the browser is back on the waiting page. In memory, as the cards are.
    last_batch: dict[str | None, tuple[str, str, list[dict]]] = {}

    async def _may_show(card: Card, person: dict | None) -> bool:
        if not card.card.get("books_view"):
            return True
        viewer = person if person is not None else await _open_approver(engine, card)
        return await anyio.to_thread.run_sync(door.can_view_books, engine, viewer)

    async def _answer_card_data(card: Card, viewer: dict) -> dict | None:
        data = card_json(card, utcnow())
        data["approvable"] = await _approvable_for(engine, card, viewer)
        return data if await _may_show(card, viewer) else None

    async def _answer_json(card: Card, viewer: dict) -> Response:
        data = await _answer_card_data(card, viewer)
        if data is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        return JSONResponse(data)

    async def _stored_waiting(person: dict) -> tuple[list[dict], set[str]]:
        """This person's stored cards that they may see, and the links of those they answered."""
        lists = cards.for_waiting(store, person["name"], person["id"])
        entries = lists["own"] + lists["done"]
        if not any(entry.get("books_view") for entry in entries):
            return entries, lists["answered"]
        allowed = await anyio.to_thread.run_sync(door.can_view_books, engine, person)
        return [entry for entry in entries if not entry.pop("books_view", False) or allowed], lists["answered"]

    async def _who(request: Request):
        return await anyio.to_thread.run_sync(
            signin.who, engine, request.cookies.get("erpclaw_session"))

    async def show_sign_in(request: Request) -> Response:
        return Response(_sign_in_html(), media_type="text/html; charset=utf-8")

    async def api_sign_in(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:
            body = None
        if not isinstance(body, dict):
            try:
                form = await request.form()
                body = dict(form) if form is not None else {}
            except Exception:
                body = {}
        name = body.get("name") if isinstance(body, dict) else None
        code = body.get("code") if isinstance(body, dict) else None
        user_agent = request.headers.get("user-agent") or ""
        try:
            secret = await anyio.to_thread.run_sync(
                signin.sign_in, engine, name or "", code or "", user_agent)
        except signin.SignInRefused:
            return JSONResponse({"error": "invalid_sign_in"}, status_code=401)
        except Exception:
            log.exception("sign-in failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        shown = name.strip() if isinstance(name, str) else ""
        resp = JSONResponse({"name": shown})
        resp.set_cookie("erpclaw_session", secret, path="/", httponly=True,
                        samesite="lax", secure=secure)
        resp.set_cookie("erpclaw_csrf", signin.new_csrf(), path="/",
                        httponly=False, samesite="lax", secure=secure)
        return resp

    async def api_sign_out(request: Request) -> Response:
        if not settings.open_page:
            sent, _ = await _sent_and_note(request)
            if not signin.csrf_ok(request.cookies.get("erpclaw_csrf"), sent):
                return JSONResponse({"error": "forged_request"}, status_code=403)
        try:
            await anyio.to_thread.run_sync(
                signin.sign_out, engine, request.cookies.get("erpclaw_session"))
        except Exception:
            log.exception("sign-out failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("erpclaw_session", path="/", secure=secure)
        resp.delete_cookie("erpclaw_csrf", path="/", secure=secure)
        return resp

    async def api_me(request: Request) -> Response:
        try:
            person = await _who(request)
        except Exception:
            log.exception("who failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        if person is None:
            return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        return JSONResponse({"name": person["name"]})

    async def api_waiting(request: Request) -> Response:
        if settings.open_page:
            try:
                person = await anyio.to_thread.run_sync(door.person, engine)
            except Exception:
                log.exception("open waiting failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
        else:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        try:
            stored, answered = await _stored_waiting(person)
            door_cards = await anyio.to_thread.run_sync(door.waiting, engine, person)
        except Exception:
            log.exception("waiting list failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        links = cards.links_for(store, door_cards, validity)
        versions = cards.versions_for(store, door_cards, validity)
        try:
            payload = await anyio.to_thread.run_sync(
                waiting.waiting_json, engine, person,
                stored, links, versions)
        except Exception:
            log.exception("waiting payload failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return JSONResponse(payload)

    async def api_due_work(request: Request) -> Response:
        if not settings.open_page:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        try:
            line, due = await anyio.to_thread.run_sync(
                due_work.current_notice, engine, settings, due_state)
        except Exception:
            log.exception("due-work read failed")
            line, due = None, False
        return JSONResponse({"line": line, "due": due})

    async def show_waiting(request: Request) -> Response:
        if settings.open_page:
            try:
                person = await anyio.to_thread.run_sync(door.person, engine)
            except Exception:
                log.exception("open waiting failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
        else:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return RedirectResponse("/sign-in", status_code=302)
        try:
            stored, answered = await _stored_waiting(person)
            door_cards = await anyio.to_thread.run_sync(door.waiting, engine, person)
        except Exception:
            log.exception("waiting list failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        links = cards.links_for(store, door_cards, validity)
        versions = cards.versions_for(store, door_cards, validity)
        try:
            payload = await anyio.to_thread.run_sync(
                waiting.waiting_json, engine, person,
                stored, links, versions)
        except Exception:
            log.exception("waiting payload failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        csrf = "" if settings.open_page else (request.cookies.get("erpclaw_csrf") or "")
        _reasons = {
            "out_of_date": "This page is out of date. Nothing was saved.",
            "sign_in_needed": "Sign in to answer. Nothing was saved.",
            "forged_request": "That answer did not go through. Nothing was saved.",
            "note_length": "The note holds 1 to 500 characters. Nothing was saved.",
            "server_failed": "The server failed. Nothing was saved.",
            "not_prepared": "Not every card could be prepared. Try again later.",
            "refused": "The books did not accept this answer. Nothing was saved.",
            "not_waiting": "This card no longer waits. Nothing was saved.",
            "too_old": "This card is too old. Nothing was saved. Ask again in the chat.",
            "not_found": "This card is no longer here. Nothing was changed.",
            "not_withdrawn": "The consent was not withdrawn. Nothing was changed.",
            "withdraw_forbidden": f"{consent_withdrawal.TEXT['forbidden']} Nothing was changed.",
            "withdraw_upgrade": f"{consent_withdrawal.TEXT['upgrade']} Nothing was changed.",
        }
        _code = request.query_params.get("answer")
        _reason = _reasons.get(_code) if isinstance(_code, str) else None
        if _code == "refused" and _reason is not None:
            # The refused line carries the card's own refusal text, read from
            # the card's state, never from the request: the newest refused
            # card this person answered, else their newest refused card.
            _refused = [entry for entry in stored
                        if entry.get("state") == "refused" and isinstance(entry.get("text"), str) and entry["text"]]
            if _refused:
                _text = max(_refused, key=lambda entry: entry["link"] in answered)["text"]
                _reason = credentials.screen(f"{_reason} {_text}")
        _lines = None
        if _reason is None:
            # The lines of this person's last batch Yes, read from what the server kept, never from the request.
            _kept = last_batch.get(None if settings.open_page else person["name"])
            if _kept is not None and _token_matches(request.query_params.get("batch"), _kept[0]):
                _, _reason, _lines = _kept
        text = waiting.waiting_page(credentials.screen(payload), csrf, credentials.screen(person["name"]),
                                    _reason, _lines)
        line, due = await anyio.to_thread.run_sync(
            due_work.current_notice, engine, settings, due_state)
        if line:
            text = text.replace('<main id="lists">',
                                '<main id="lists">' + _due_work_html(line, csrf, due), 1)
        if settings.open_page:
            return Response(text, media_type="text/html; charset=utf-8")
        try:
            consents = await anyio.to_thread.run_sync(_withdrawable, engine, person)
        except Exception:
            log.exception("the live consents were not read")
            consents = []
        if consents:
            text = text.replace('<main id="lists">',
                                '<main id="lists">' + _consents_html(consents, csrf), 1)
        return Response(text, media_type="text/html; charset=utf-8")

    async def show_page(request: Request) -> Response:
        if settings.open_page:
            person = None
        else:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return RedirectResponse("/sign-in", status_code=302)
        card = store.by_token(request.path_params["token"], utcnow())
        if card is None or not await _may_show(card, person):
            return Response("Not found", status_code=404, media_type="text/plain")
        if not settings.open_page and not await _may_view_card(engine, card, person):
            return Response("Not found", status_code=404, media_type="text/plain")
        if settings.open_page and card.action == consent_withdrawal.NAME:
            return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        if cards.expired_due(card, utcnow()):
            await tools.expire_card(engine, card)
        token = request.path_params["token"]
        if settings.open_page:
            if not await _may_show(card, person):
                return Response("Not found", status_code=404, media_type="text/plain")
            return Response(views.card_page(card_json(card, utcnow()), "", None, token=token),
                            media_type="text/html; charset=utf-8")
        data = await _answer_card_data(card, person)
        if data is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        csrf = request.cookies.get("erpclaw_csrf") or ""
        return Response(views.card_page(data, csrf, credentials.screen(person["name"]), token=token),
                        media_type="text/html; charset=utf-8")

    async def get_json(request: Request) -> Response:
        if settings.open_page:
            person = None
        else:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        card = store.by_token(request.path_params["token"], utcnow())
        if card is None or not await _may_show(card, person):
            return Response("Not found", status_code=404, media_type="text/plain")
        if not settings.open_page and not await _may_view_card(engine, card, person):
            return Response("Not found", status_code=404, media_type="text/plain")
        if settings.open_page and card.action == consent_withdrawal.NAME:
            return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        if cards.expired_due(card, utcnow()):
            await tools.expire_card(engine, card)
        viewer = person
        if settings.open_page:
            try:
                viewer = await _open_approver(engine, card)
            except Exception:
                log.exception("open waiting failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
        return await _answer_json(card, viewer)

    async def get_photo(request: Request) -> Response:
        if not settings.open_page:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        card = store.by_token(request.path_params["token"], utcnow())
        if card is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        if not settings.open_page and not await _may_view_card(engine, card, person):
            return Response("Not found", status_code=404, media_type="text/plain")
        if cards.expired_due(card, utcnow()):
            await tools.expire_card(engine, card)
        try:
            data = await anyio.to_thread.run_sync(card_photo_bytes, engine, card)
        except Exception:
            log.exception("the card photo failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        if data is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        return Response(data, media_type=card.card["photo"]["media_type"],
                        headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff",
                                 "Cache-Control": "no-store"})

    async def _answer(request: Request, note: str | None, approve: bool, person,
                      shown_version=NO_VERSION) -> Response:
        _browser = _is_browser_form(request)
        card = store.by_token(request.path_params["token"], utcnow())
        if card is None or not await _may_show(card, person):
            if _browser:
                return RedirectResponse("/waiting?answer=not_found", status_code=303)
            return Response("Not found", status_code=404, media_type="text/plain")
        if settings.open_page and card.action == consent_withdrawal.NAME:
            return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        if note is not None and credentials.check(note):
            if _browser:
                return RedirectResponse("/waiting?answer=refused", status_code=303)
            return JSONResponse({"error": "credential_refused", "text": credentials.CREDENTIAL_REFUSED},
                                status_code=400)
        if settings.open_page:
            try:
                viewer = await _open_approver(engine, card)
            except Exception:
                log.exception("open waiting failed")
                if _browser:
                    return RedirectResponse("/waiting?answer=server_failed", status_code=303)
                return JSONResponse({"error": "The server failed."}, status_code=500)
        else:
            viewer = person
        async with card.answer_lock:
            now = utcnow()
            if cards.expired_due(card, now):
                cards.mark_expired(card, now)
                try:
                    await anyio.to_thread.run_sync(
                        door.decline, engine, card.card_id, card.preparer)
                except Exception:
                    pass
                if _browser:
                    return RedirectResponse("/waiting?answer=too_old", status_code=303)
                return await _answer_json(card, viewer)
            if card.state != WAITS:
                if _browser:
                    if card.state == cards.TOO_OLD:
                        return RedirectResponse("/waiting?answer=too_old",
                                                status_code=303)
                    return RedirectResponse("/waiting?answer=not_waiting",
                                            status_code=303)
                return await _answer_json(card, viewer)
            if approve and not _is_version_number(shown_version):
                # A Yes that names no version of the card cannot show which
                # card the person saw: it reaches no door and posts nothing.
                if _browser:
                    return RedirectResponse("/waiting?answer=out_of_date", status_code=303)
                return JSONResponse({"error": OUT_OF_DATE}, status_code=409)
            if (shown_version is not NO_VERSION
                    and cards.version_differs(card, shown_version)):
                # The page shows another card than the stored one (a fresh
                # card came after it): no Yes, No or Change reaches the door,
                # the page gets the fresh card.
                if _browser:
                    return RedirectResponse("/waiting?answer=out_of_date", status_code=303)
                return await _answer_json(card, viewer)
            card_id, digest = card.card_id, card.digest
            approver = viewer
            try:
                if approve:
                    result = await anyio.to_thread.run_sync(
                        partial(door.approve, engine, card_id, digest, approver,
                                open_mode=settings.open_page))
                elif note is None:
                    result = await anyio.to_thread.run_sync(
                        door.decline, engine, card_id, approver)
                else:
                    result = await anyio.to_thread.run_sync(
                        door.decline, engine, card_id, approver, note)
            except Exception:
                log.exception("the page failed to answer a card")
                if _browser:
                    return RedirectResponse("/waiting?answer=server_failed", status_code=303)
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if result.get("code") == "forbidden" and not await _may_show(card, viewer):
                if _browser:
                    return RedirectResponse("/waiting?answer=not_found", status_code=303)
                return Response("Not found", status_code=404, media_type="text/plain")
            cards.apply_door_answer(card, result, note=note, valid_for=validity, now=utcnow(),
                                    person=approver)
            if approve and isinstance(result, dict) and result.get("kind") == "posted":
                await _end_superseded_consents(engine, store, result, validity)
                await _deliver_waiting_mail(engine)
            if card.state == REPLACED:
                newer = store.newest_waiting(card.conversation_id, utcnow(),
                                             exclude_token=card.page_token)
                card.replaced_by_token = newer.page_token if newer is not None else None
            if _browser:
                _kind = result.get("kind") if isinstance(result, dict) else None
                if _kind == "card":
                    # A fresh card after the recheck: the page they saw is out
                    # of date, and the new card waits.
                    return RedirectResponse("/waiting?answer=out_of_date", status_code=303)
                if card.state == REFUSED:
                    return RedirectResponse("/waiting?answer=refused", status_code=303)
                if card.state == cards.TOO_OLD:
                    return RedirectResponse("/waiting?answer=too_old", status_code=303)
                if _kind == "refusal":
                    # The card had already ended (declined, superseded): it no
                    # longer waits.
                    return RedirectResponse("/waiting?answer=not_waiting", status_code=303)
                return RedirectResponse("/waiting", status_code=303)
            return await _answer_json(card, viewer)

    async def _need_person_and_csrf(request: Request):
        _browser = _is_browser_form(request)
        try:
            person = await _who(request)
        except Exception:
            log.exception("who failed")
            if _browser:
                return None, RedirectResponse("/waiting?answer=server_failed", status_code=303)
            return None, JSONResponse({"error": "The server failed."}, status_code=500)
        if person is None:
            if _browser:
                return None, RedirectResponse("/waiting?answer=sign_in_needed", status_code=303)
            return None, JSONResponse({"error": "sign_in_needed"}, status_code=401)
        sent, note = await _sent_and_note(request)
        if not signin.csrf_ok(request.cookies.get("erpclaw_csrf"), sent):
            if _browser:
                return None, RedirectResponse("/waiting?answer=forged_request", status_code=303)
            return None, JSONResponse({"error": "forged_request"}, status_code=403)
        return person, note

    async def answer_yes(request: Request) -> Response:
        if settings.open_page:
            return await _answer(request, None, True, None, await _sent_version(request))
        person, out = await _need_person_and_csrf(request)
        if person is None:
            return out
        return await _answer(request, None, True, person, await _sent_version(request))

    async def answer_no(request: Request) -> Response:
        if settings.open_page:
            return await _answer(request, None, False, None, await _sent_version(request))
        person, out = await _need_person_and_csrf(request)
        if person is None:
            return out
        return await _answer(request, None, False, person, await _sent_version(request))

    async def answer_change(request: Request) -> Response:
        _browser = _is_browser_form(request)
        if settings.open_page:
            _, note = await _sent_and_note(request)
            if not isinstance(note, str) or not 1 <= len(note) <= NOTE_MAX:
                if _browser:
                    return RedirectResponse("/waiting?answer=note_length", status_code=303)
                return JSONResponse({"error": "The note holds 1 to 500 characters."},
                                    status_code=400)
            return await _answer(request, note, False, None, await _sent_version(request))
        person, out = await _need_person_and_csrf(request)
        if person is None:
            return out
        note = out
        if not isinstance(note, str) or not 1 <= len(note) <= NOTE_MAX:
            if _browser:
                return RedirectResponse("/waiting?answer=note_length", status_code=303)
            return JSONResponse({"error": "The note holds 1 to 500 characters."},
                                status_code=400)
        return await _answer(request, note, False, person, await _sent_version(request))

    async def _approve_one_of_batch(card: Card, approver) -> tuple[str, dict | None]:
        """The door's batch approval of this one card, and its answer applied to the stored card, as a single
        Yes does; under the card's answer lock, which the caller holds. The outcome, and the door's answer."""
        try:
            answer = await anyio.to_thread.run_sync(
                partial(door.approve_batch, engine, [(card.card_id, card.digest)], approver,
                        open_mode=settings.open_page))
        except Exception:
            log.exception("the page failed to answer a card")
            return "server_failed", None
        result = answer["results"][0] if answer.get("kind") == "batch" else answer
        if result.get("code") == "forbidden" and not await _may_show(card, approver):
            return "not_found", None
        cards.apply_door_answer(card, result, note=None, valid_for=validity, now=utcnow(), person=approver)
        await _end_superseded_consents(engine, store, result, validity)
        if card.state == REPLACED:
            newer = store.newest_waiting(card.conversation_id, utcnow(), exclude_token=card.page_token)
            card.replaced_by_token = newer.page_token if newer is not None else None
        kind = result.get("kind") if isinstance(result, dict) else None
        if kind == "card":
            return "fresh_card", result
        if card.state == REFUSED:
            return "refused", result
        if card.state == cards.TOO_OLD:
            return "too_old", result
        if kind == "posted":
            return "posted", result
        return "not_waiting", result  # the card had already ended (declined, superseded)

    async def _yes_in_batch(token, shown_version, person, position: int) -> dict:
        """One card of a batch Yes: every guard of a single Yes, under this card's own answer lock and no other,
        then the card's approval. Its result: the token, the outcome, the words, and the card as it is now."""
        card = store.by_token(token, utcnow()) if isinstance(token, str) else None
        if card is None or not await _may_show(card, person):
            return {"token": credentials.screen(token, f"row {position}, field 1"), "outcome": "not_found",
                    "text": BATCH_WORDS["not_found"]}
        if settings.open_page and card.action == consent_withdrawal.NAME:
            return {"token": token, "outcome": "refused", "text": "Sign in to withdraw this consent."}
        if settings.open_page:
            try:
                viewer = await _open_approver(engine, card)
            except Exception:
                log.exception("open waiting failed")
                return {"token": token, "outcome": "server_failed", "text": BATCH_WORDS["server_failed"]}
        else:
            viewer = person
        async with card.answer_lock:
            now = utcnow()
            if cards.expired_due(card, now):
                cards.mark_expired(card, now)
                try:
                    await anyio.to_thread.run_sync(
                        door.decline, engine, card.card_id, card.preparer)
                except Exception:
                    pass
                outcome = "too_old"
            elif card.state != WAITS:
                outcome = "too_old" if card.state == cards.TOO_OLD else "not_waiting"
            elif cards.version_differs(card, shown_version):
                # A Yes that names no version, or another one than the stored card's, cannot show that the
                # person saw this card: it reaches no door.
                outcome = "out_of_date"
            else:
                outcome, _ = await _approve_one_of_batch(card, viewer)
            if outcome == "not_found":
                return {"token": token, "outcome": outcome, "text": BATCH_WORDS[outcome]}
            data = await _answer_card_data(card, viewer)
            if data is None:
                return {"token": token, "outcome": "not_found", "text": BATCH_WORDS["not_found"]}
            books_view = bool(card.card.get("books_view"))
        if outcome == "posted":
            words = (card.posted or {}).get("text") or ""
        elif outcome == "refused" and card.refusal_text:
            words = f"{BATCH_WORDS['refused']} {card.refusal_text}"
        else:
            words = BATCH_WORDS[outcome]
        return {"token": token, "outcome": outcome, "text": credentials.screen(words), "card": data,
                "_books_view": books_view}

    async def answer_yes_several(request: Request) -> Response:
        """A batch Yes: each card named, one after the other, as its own Yes; one result for each."""
        _browser = _is_browser_form(request)
        if settings.open_page:
            person = None
        else:
            person, out = await _need_person_and_csrf(request)
            if person is None:
                return out
        chosen = await _sent_cards(request)
        if chosen:
            results = [await _yes_in_batch(token, shown_version, person, position)
                       for position, (token, shown_version) in enumerate(chosen, 1)]
            if any(result["outcome"] == "posted" for result in results):
                await _deliver_waiting_mail(engine)
        else:
            results = []
            if not _browser:
                # The door refuses an empty batch, and nothing is approved.
                try:
                    refused = await anyio.to_thread.run_sync(
                        partial(door.approve_batch, engine, [], person, open_mode=settings.open_page))
                except Exception:
                    log.exception("the page failed to answer a batch")
                    return JSONResponse({"error": "The server failed."}, status_code=500)
                return JSONResponse({"error": refused.get("code"), "text": refused.get("text")},
                                    status_code=400)
        # A later answer or mail delivery may outlast an earlier card's visibility check.
        books_cards = [entry for entry in results if entry.pop("_books_view", False)]
        if books_cards:
            viewer = person if person is not None else await anyio.to_thread.run_sync(door.person, engine)
            if not await anyio.to_thread.run_sync(door.can_view_books, engine, viewer):
                for entry in books_cards:
                    token = entry["token"]
                    entry.clear()
                    entry.update(token=token, outcome="not_found", text=BATCH_WORDS["not_found"])
        summary = batch_summary(results)
        if _browser:
            batch_id = secrets.token_urlsafe(16)
            last_batch[None if settings.open_page else person["name"]] = (
                batch_id, summary, [_batch_line(result) for result in results])
            return RedirectResponse(f"/waiting?batch={batch_id}", status_code=303)
        return JSONResponse({"results": results, "summary": summary},
                            card_tokens=[result["token"] for result in results])

    async def prepare_due_work(request: Request) -> Response:
        _browser = _is_browser_form(request)
        if settings.open_page:
            try:
                person = await anyio.to_thread.run_sync(door.person, engine)
            except Exception:
                log.exception("open prepare failed")
                if _browser:
                    return RedirectResponse("/waiting?answer=server_failed", status_code=303)
                return JSONResponse({"error": "The server failed."}, status_code=500)
        else:
            person, out = await _need_person_and_csrf(request)
            if person is None:
                return out
        try:
            base = await anyio.to_thread.run_sync(
                due_work.prepare_base, engine, person)
            results = await anyio.to_thread.run_sync(
                partial(due_work.prepare, engine, person, conversation_id=base))
        except Exception:
            log.exception("prepare failed")
            if _browser:
                return RedirectResponse("/waiting?answer=server_failed", status_code=303)
            return JSONResponse({"error": "The server failed."}, status_code=500)
        prepared = []
        not_prepared = []
        for action, result in results.items():
            if isinstance(result, dict) and result.get("kind") == "card":
                card = store.add(card_result=result, preparer=person,
                                 conversation_id=due_work.conversation_for(base, action),
                                 valid_for=validity)
                shown = card_json(card, utcnow())
                prepared.append({"action": action, "link": f"/a/{card.page_token}",
                                 "title": shown.get("title"), "version": card.version})
            elif isinstance(result, dict):
                entry = {"action": action, "kind": result.get("kind"),
                         "text": result.get("text")}
                if result.get("code") is not None:
                    entry["code"] = result.get("code")
                not_prepared.append(entry)
        if _browser:
            # Both outcomes land on the waiting page: with cards waiting when
            # something was prepared, else the page without the due-work line.
            # The waiting page keeps its closed list of reason codes.
            if any(entry.get("code") == due_work.APP_FAILED for entry in not_prepared):
                return RedirectResponse("/waiting?answer=not_prepared", status_code=303)
            return RedirectResponse("/waiting", status_code=303)
        return JSONResponse({"prepared": prepared, "not_prepared": not_prepared})

    async def withdraw_consent(request: Request) -> Response:
        """Make the withdrawal card of one live consent for this person, through the door, and answer with its
        page: a browser form goes there, any other client gets its link. A refusal makes no card."""
        _browser = _is_browser_form(request)
        if settings.open_page:
            return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        person, out = await _need_person_and_csrf(request)
        if person is None:
            return out
        pick = await _sent_pick(request)
        if not all(isinstance(pick.get(key), str) and pick[key] for key in ("provider", "model")):
            if _browser:
                return RedirectResponse("/waiting?answer=not_withdrawn", status_code=303)
            return JSONResponse({"error": "A provider and a model are needed."}, status_code=400)
        try:
            result = await anyio.to_thread.run_sync(
                door.act, engine, consent_withdrawal.NAME, pick, person)
        except Exception:
            log.exception("the withdrawal card was not made")
            if _browser:
                return RedirectResponse("/waiting?answer=server_failed", status_code=303)
            return JSONResponse({"error": "The server failed."}, status_code=500)
        if not isinstance(result, dict) or result.get("kind") != "card":
            refused = result if isinstance(result, dict) else {}
            if _browser:
                back = {"forbidden": "/waiting?answer=withdraw_forbidden",
                        "upgrade_needed": "/waiting?answer=withdraw_upgrade"}.get(
                            refused.get("code"), "/waiting?answer=not_withdrawn")
                return RedirectResponse(back, status_code=303)
            return JSONResponse({"kind": "refusal", "code": refused.get("code"), "text": refused.get("text")},
                                status_code=409)
        # a conversation of its own, so no chat conversation's status or newest card is this one
        card = store.add(card_result=result, preparer=person, conversation_id=f"page:{uuid.uuid4()}",
                         valid_for=validity)
        if _browser:
            return RedirectResponse(f"/a/{card.page_token}", status_code=303)
        return JSONResponse({"link": f"/a/{card.page_token}", "title": result.get("title"),
                             "version": card.version})

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/sign-in", gate(show_sign_in), methods=["GET"]),
            Route("/api/sign-in", gate(api_sign_in), methods=["POST"]),
            Route("/api/sign-out", gate(api_sign_out), methods=["POST"]),
            Route("/api/me", gate(api_me), methods=["GET"]),
            Route("/waiting", gate(show_waiting), methods=["GET"]),
            Route("/api/waiting", gate(api_waiting), methods=["GET"]),
            Route("/api/waiting/yes", gate(answer_yes_several), methods=["POST"]),
            Route("/api/due-work", gate(api_due_work), methods=["GET"]),
            Route("/a/{token}", gate(show_page), methods=["GET"]),
            Route("/api/cards/{token}", gate(get_json), methods=["GET"]),
            Route("/api/cards/{token}/photo", gate(get_photo), methods=["GET"]),
            Route("/api/cards/{token}/yes", gate(answer_yes), methods=["POST"]),
            Route("/api/cards/{token}/no", gate(answer_no), methods=["POST"]),
            Route("/api/cards/{token}/change", gate(answer_change), methods=["POST"]),
            Route("/api/due-work/prepare", gate(prepare_due_work), methods=["POST"]),
            Route("/api/consents/withdraw", gate(withdraw_consent), methods=["POST"])]


def _export_ref(name: str) -> str:
    """The link of an export whose name is not shown: a short hash of the name, so it stays with its file when a
    newer export arrives. No export's own name has this form, as each ends in ".zip"."""
    return "file-" + hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _exports_html(entries: list[dict]) -> str:
    """The "Your exports" page: one linked row per ZIP, newest first."""
    esc = html.escape
    if entries:
        def row(index, entry):
            name = entry["name"]
            if credentials.check(name):
                shown = credentials.shown_text(name, f"file {index}")
                target = _export_ref(name)
            else:
                shown = name
                target = esc(name, quote=True)
            size = credentials.screen(str(entry["size"]), f"file {index}")
            modified = credentials.screen(str(entry["modified"]), f"file {index}")
            return (f"<tr><td><a href=\"/exports/{target}\">"
                    f"{esc(str(shown))}</a></td><td>{esc(str(size))}</td>"
                    f"<td>{esc(str(modified))}</td></tr>")

        rows = "".join(row(index, entry) for index, entry in enumerate(entries, 1))
        body = ("<table><tr><th>File</th><th>Size (bytes)</th><th>Modified</th></tr>"
                f"{rows}</table>")
    else:
        body = "<p>No exports yet. Ask for an export in the chat.</p>"
    return (f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>Your exports</title><style>{views.STYLE}</style></head><body>"
            f"<div class=\"page\"><div class=\"card\">"
            f"<h1 class=\"title\">Your exports</h1>{body}"
            f"</div></div></body></html>")


def exports_routes(engine, settings: Settings) -> list[Route]:
    """The exports list page and file download routes, and the feedback file's download."""
    _install_access_log_screen()
    async def _who(request: Request):
        return await anyio.to_thread.run_sync(
            signin.who, engine, request.cookies.get("erpclaw_session"))

    async def _denied(request: Request, signed_out: Response) -> Response | None:
        """The error answer when the caller may not download, else None.

        In open mode no session or right is checked. `signed_out` is the
        answer for a signed-out caller: the page redirects, the download 401s.
        """
        if settings.open_page:
            return None
        try:
            person = await _who(request)
        except Exception:
            log.exception("who failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        if person is None:
            return signed_out
        try:
            await anyio.to_thread.run_sync(exports.require_export, engine, person)
        except Refusal:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        except Exception:
            log.exception("export right check failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return None

    async def show_exports(request: Request) -> Response:
        denied = await _denied(request, RedirectResponse("/sign-in", status_code=302))
        if denied is not None:
            return denied
        try:
            entries = await anyio.to_thread.run_sync(exports.list_exports)
        except Exception:
            log.exception("exports list failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return Response(_exports_html(entries), media_type="text/html; charset=utf-8")

    async def download_export(request: Request) -> Response:
        denied = await _denied(
            request, JSONResponse({"error": "sign_in_needed"}, status_code=401))
        if denied is not None:
            return denied
        name = request.path_params["name"]
        if name.startswith("file-"):
            try:
                listed = await anyio.to_thread.run_sync(exports.list_exports)
                name = next((entry["name"] for entry in listed if _export_ref(entry["name"]) == name), name)
            except Exception:
                log.exception("exports were not listed")
        try:
            payload = await anyio.to_thread.run_sync(exports.read_export, name)
        except FileNotFoundError:
            return Response("Not found", status_code=404, media_type="text/plain")
        except Exception:
            log.exception("export download failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return Response(payload, media_type="application/zip",
                        headers={"Content-Disposition": _file_disposition("attachment", name)})

    async def download_feedback(request: Request) -> Response:
        """The feedback file, with the exports download's sign-in check: 401 signed out, 403 without the owner's
        right to keys and consents (manage_secrets), 404 while feedback is off."""
        person = None
        if not settings.open_page:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
        try:
            payload = await anyio.to_thread.run_sync(feedback.download, engine, person)
        except Refusal as refused:
            if refused.code == "forbidden":
                return JSONResponse({"error": "forbidden"}, status_code=403)
            if refused.code in ("feedback_off", "file_not_found"):
                return JSONResponse({"error": refused.code}, status_code=404)
            log.warning("feedback download refused: %s", refused.code)
            return JSONResponse({"error": "The server failed."}, status_code=500)
        except Exception:
            log.exception("feedback download failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return Response(payload, media_type=files.FEEDBACK_TYPE,
                        headers={"Content-Disposition": f"attachment; filename=\"{feedback.FILE_NAME}\""})

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/exports", gate(show_exports), methods=["GET"]),
            Route("/exports/{name:path}", gate(download_export), methods=["GET"]),
            Route(feedback.DOWNLOAD_PATH, gate(download_feedback), methods=["GET"])]


def _render_document_pdf(engine, number: str) -> tuple[bytes, str]:
    """One numbered document's current PDF bytes and file name, in a worker
    thread: rendered in memory on a read-only connection, nothing stored. An
    unknown series or number refuses `document_unknown`."""
    from erpclaw_core.documents.registry import render_number

    with db.read_only(engine) as conn:
        return render_number(company_ctx(conn), number)


def documents_routes(engine, settings: Settings) -> list[Route]:
    """`GET /documents/{number}.pdf`: the document's current PDF, shown in
    the browser.

    A signed-in person holding the read (`view`) right on the company (in the
    open mode, no sign-in is checked, as for the other page routes); the
    answer carries `Content-Type: application/pdf` and shows the file inline
    under its name. An unknown number gets 404 with no detail; nothing is
    written to the database. Neither the bytes nor the number ever reach the
    log."""
    _install_access_log_screen()

    async def _who(request: Request):
        return await anyio.to_thread.run_sync(
            signin.who, engine, request.cookies.get("erpclaw_session"))

    async def download_document(request: Request) -> Response:
        if not settings.open_page:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
            try:
                await anyio.to_thread.run_sync(_require_view, engine, person)
            except Refusal:
                return JSONResponse({"error": "forbidden"}, status_code=403)
            except Exception:
                log.exception("document right check failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
        number = request.path_params["number"]
        try:
            payload, name = await anyio.to_thread.run_sync(_render_document_pdf, engine, number)
        except Refusal as refusal:
            if refusal.code == "document_unknown":
                return Response("Not found", status_code=404, media_type="text/plain")
            log.warning("document pdf refused: %s", refusal.code)
            return JSONResponse({"error": "The server failed."}, status_code=500)
        except Exception:
            log.exception("document download failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return Response(payload, media_type="application/pdf",
                        headers={"Content-Disposition": _file_disposition("inline", name)})

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/documents/{number}.pdf", gate(download_document), methods=["GET"])]


def _require_view(engine, person: dict) -> None:
    """Raise a refusal unless the person holds the read right on the company."""
    with db.read_only(engine) as conn:
        company_id = company_ctx(conn).company_id
        principals.require(conn, person, company_id, "view")


def _hold_upload(engine, person: dict, name: str, data: bytes) -> dict:
    """Hold one file for the person, in a worker thread: the company, the draft right, then the store."""
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        principals.require(conn, person, ctx.company_id, "draft")
        row = uploads.hold(ctx, person["name"], name, data)
    return {"upload_id": row["id"], "name": row["name"], "media_type": row["media_type"], "size": row["size"],
            "expires_at": row["expires_at"].isoformat()}


class _ScreenAccessLog(logging.Filter):
    """Withhold an access log line that holds a key, such as a path naming a file. The app's own access filter has
    already masked page tokens and an upload's query."""

    def filter(self, record):
        # The existing page-token filter has already masked these assignments.
        line = re.sub(r'([?&])token=\[redacted\](?=[&\s"#]|$)', r"\1masked", record.getMessage())
        if credentials.check([line, unquote_plus(line)]):
            if isinstance(record.args, tuple) and len(record.args) == 5:
                # Uvicorn's AccessFormatter also consumes the arguments directly.
                record.msg = '%s - "%s %s HTTP/%s" %d'
                status = record.args[4]
                record.args = ("-", "-", "Withheld (field 1).", "-", status if type(status) is int else 400)
            else:
                record.msg, record.args = "Withheld (field 1).", ()
        return True


def _install_access_log_screen() -> None:
    """Screen the server access log, whichever route group is built."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _ScreenAccessLog) for item in access.filters):
        access.addFilter(_ScreenAccessLog())


def upload_routes(engine, settings: Settings) -> list[Route]:
    """`POST /upload?name=<file name>` with the file as the body: hold it outside the books for 24 hours.

    A signed-in person holding the draft right on the company (in the open mode, the owner); the answer carries
    the upload id. A file over 10 MB is refused before its whole body is read: first by its Content-Length, then
    while streaming. Neither the bytes nor the name ever reach the log."""

    _install_access_log_screen()

    async def _who(request: Request):
        return await anyio.to_thread.run_sync(
            signin.who, engine, request.cookies.get("erpclaw_session"))

    async def upload_file(request: Request) -> Response:
        if settings.open_page:
            try:
                person = await anyio.to_thread.run_sync(door.person, engine)
            except Exception:
                log.exception("open upload failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
        else:
            try:
                person = await _who(request)
            except Exception:
                log.exception("who failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            if person is None:
                return JSONResponse({"error": "sign_in_needed"}, status_code=401)
            if not signin.csrf_ok(request.cookies.get("erpclaw_csrf"), request.headers.get("x-csrf")):
                return JSONResponse({"error": "forged_request"}, status_code=403)
        try:
            declared = int(request.headers.get("content-length", ""))
        except ValueError:
            declared = None
        if declared is not None and declared > files.MAX_SIZE:
            return JSONResponse({"error": "file_size_refused"}, status_code=400)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > files.MAX_SIZE:
                return JSONResponse({"error": "file_size_refused"}, status_code=400)
        try:
            held = await anyio.to_thread.run_sync(
                _hold_upload, engine, person, request.query_params.get("name") or "", bytes(body))
        except Refusal as e:
            if e.code == "forbidden":
                return JSONResponse({"error": e.code}, status_code=403)
            if e.code == "credential_refused":
                return JSONResponse({"error": e.code, "text": credentials.CREDENTIAL_REFUSED}, status_code=400)
            return JSONResponse({"error": e.code}, status_code=400)
        except Exception:
            log.exception("upload failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return JSONResponse(held)

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/upload", gate(upload_file), methods=["POST"])]
