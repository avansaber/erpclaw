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
from datetime import timedelta
from functools import partial

import anyio
from erpclaw_core import db, door, files, principals, uploads
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx, now as engine_now
from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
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


def gate_endpoint(handler, settings: Settings):
    """Run the open-mode token check before a page endpoint."""
    async def wrapped(request: Request) -> Response:
        gated = open_gate(request, settings)
        if gated is not None:
            return gated
        return await handler(request)

    return wrapped


def _is_browser_form(request: Request) -> bool:
    """Whether the request is a plain browser form post: a form content type
    plus ``text/html`` in ``Accept``, as the waiting page sends it. Such an
    answer gets a redirect to the waiting page; every other client gets JSON."""
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    wants_html = "text/html" in (request.headers.get("accept") or "").lower()
    return ctype == "application/x-www-form-urlencoded" and wants_html


def _due_work_html(line: str, csrf: str) -> str:
    """The due-work notice for the waiting page: the one line and Prepare.

    A fixed button, no words read: it posts to ``/api/due-work/prepare``,
    which calls ``due_work.prepare``. The page holds no due-work logic of
    its own; the line comes from ``due_work.current_page_line``.
    """
    return (
        '<article class="card"><p>' + html.escape(line) + "</p>"
        '<div class="answers">'
        '<form method="post" action="/api/due-work/prepare">'
        f'<input type="hidden" name="csrf" value="{html.escape(str(csrf), quote=True)}">'
        '<button type="submit" class="yes">Prepare</button>'
        "</form></div></article>"
    )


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
    return out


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
                valid_for: timedelta | float | int) -> list[Route]:
    """The page routes for the web program."""
    validity = cards.normalize_valid_for(valid_for)
    secure = settings.public_url.startswith("https")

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
                        httponly=False, samesite="lax")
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
        resp.delete_cookie("erpclaw_session", path="/")
        resp.delete_cookie("erpclaw_csrf", path="/")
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
        lists = cards.for_waiting(store, person["name"])
        try:
            door_cards = await anyio.to_thread.run_sync(door.waiting, engine, person)
        except Exception:
            log.exception("waiting list failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        links = cards.links_for(store, door_cards, validity)
        versions = cards.versions_for(store, door_cards, validity)
        try:
            payload = await anyio.to_thread.run_sync(
                waiting.waiting_json, engine, person,
                lists["own"] + lists["done"], links, versions)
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
            line = await anyio.to_thread.run_sync(
                due_work.current_page_line, engine, settings)
        except Exception:
            log.exception("due-work read failed")
            line = None
        return JSONResponse({"line": line})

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
        lists = cards.for_waiting(store, person["name"])
        try:
            door_cards = await anyio.to_thread.run_sync(door.waiting, engine, person)
        except Exception:
            log.exception("waiting list failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        links = cards.links_for(store, door_cards, validity)
        versions = cards.versions_for(store, door_cards, validity)
        try:
            payload = await anyio.to_thread.run_sync(
                waiting.waiting_json, engine, person,
                lists["own"] + lists["done"], links, versions)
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
            "refused": "The books did not accept this answer. Nothing was saved.",
            "not_waiting": "This card no longer waits. Nothing was saved.",
            "too_old": "This card is too old. Nothing was saved. Ask again in the chat.",
            "not_found": "This card is no longer here. Nothing was changed.",
        }
        _code = request.query_params.get("answer")
        _reason = _reasons.get(_code) if isinstance(_code, str) else None
        if _code == "refused" and _reason is not None:
            # The refused line carries the card's own refusal text, read from
            # the card's state, never from the request: the newest refused
            # card this person answered, else their newest refused card.
            _refused_text: str | None = None
            for _entry in lists["done"]:
                if _entry.get("state") != "refused":
                    continue
                _text = _entry.get("text")
                if not isinstance(_text, str) or not _text:
                    continue
                if _entry.get("approved_by") == person["name"]:
                    _refused_text = _text
                    break
                if _refused_text is None:
                    _refused_text = _text
            if _refused_text is not None:
                _reason = f"{_reason} {_refused_text}"
        text = waiting.waiting_page(payload, csrf, person["name"], _reason)
        line = await anyio.to_thread.run_sync(
            due_work.current_page_line, engine, settings)
        if line:
            text = text.replace('<main id="lists">',
                                '<main id="lists">' + _due_work_html(line, csrf), 1)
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
        if card is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        if cards.expired_due(card, utcnow()):
            await tools.expire_card(engine, card)
        now = utcnow()
        token = request.path_params["token"]
        if settings.open_page:
            return Response(views.card_page(card_json(card, now), "", None, token=token),
                            media_type="text/html; charset=utf-8")
        data = card_json(card, now)
        data["approvable"] = await _approvable_for(engine, card, person)
        csrf = request.cookies.get("erpclaw_csrf") or ""
        return Response(views.card_page(data, csrf, person["name"], token=token),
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
        if card is None:
            return Response("Not found", status_code=404, media_type="text/plain")
        if cards.expired_due(card, utcnow()):
            await tools.expire_card(engine, card)
        data = card_json(card, utcnow())
        if settings.open_page:
            try:
                viewer = await _open_approver(engine, card)
            except Exception:
                log.exception("open waiting failed")
                return JSONResponse({"error": "The server failed."}, status_code=500)
            data["approvable"] = await _approvable_for(engine, card, viewer)
        else:
            data["approvable"] = await _approvable_for(engine, card, person)
        return JSONResponse(data)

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
        if card is None:
            if _browser:
                return RedirectResponse("/waiting?answer=not_found", status_code=303)
            return Response("Not found", status_code=404, media_type="text/plain")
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
                data = card_json(card, utcnow())
                data["approvable"] = await _approvable_for(engine, card, viewer)
                if _browser:
                    return RedirectResponse("/waiting?answer=too_old", status_code=303)
                return JSONResponse(data)
            if card.state != WAITS:
                data = card_json(card, now)
                data["approvable"] = await _approvable_for(engine, card, viewer)
                if _browser:
                    if card.state == cards.TOO_OLD:
                        return RedirectResponse("/waiting?answer=too_old",
                                                status_code=303)
                    return RedirectResponse("/waiting?answer=not_waiting",
                                            status_code=303)
                return JSONResponse(data)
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
                data = card_json(card, now)
                data["approvable"] = await _approvable_for(engine, card, viewer)
                if _browser:
                    return RedirectResponse("/waiting?answer=out_of_date", status_code=303)
                return JSONResponse(data)
            card_id, digest = card.card_id, card.digest
            if settings.open_page:
                approver = viewer
                approver_name = approver.get("name") or card.card.get("prepared_by")
            else:
                approver = person
                approver_name = person["name"]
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
            cards.apply_door_answer(card, result, note=note, valid_for=validity, now=utcnow())
            if approve and isinstance(result, dict) and result.get("kind") == "posted":
                await _deliver_waiting_mail(engine)
            if card.state != WAITS and card.answered_by is None and approver_name:
                card.answered_by = approver_name
            if card.state == REPLACED:
                newer = store.newest_waiting(card.conversation_id, utcnow(),
                                             exclude_token=card.page_token)
                card.replaced_by_token = newer.page_token if newer is not None else None
            data = card_json(card, utcnow())
            data["approvable"] = await _approvable_for(engine, card, viewer)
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
            return JSONResponse(data)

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
            return RedirectResponse("/waiting", status_code=303)
        return JSONResponse({"prepared": prepared, "not_prepared": not_prepared})

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/sign-in", gate(show_sign_in), methods=["GET"]),
            Route("/api/sign-in", gate(api_sign_in), methods=["POST"]),
            Route("/api/sign-out", gate(api_sign_out), methods=["POST"]),
            Route("/api/me", gate(api_me), methods=["GET"]),
            Route("/waiting", gate(show_waiting), methods=["GET"]),
            Route("/api/waiting", gate(api_waiting), methods=["GET"]),
            Route("/api/due-work", gate(api_due_work), methods=["GET"]),
            Route("/a/{token}", gate(show_page), methods=["GET"]),
            Route("/api/cards/{token}", gate(get_json), methods=["GET"]),
            Route("/api/cards/{token}/photo", gate(get_photo), methods=["GET"]),
            Route("/api/cards/{token}/yes", gate(answer_yes), methods=["POST"]),
            Route("/api/cards/{token}/no", gate(answer_no), methods=["POST"]),
            Route("/api/cards/{token}/change", gate(answer_change), methods=["POST"]),
            Route("/api/due-work/prepare", gate(prepare_due_work), methods=["POST"])]


def _exports_html(entries: list[dict]) -> str:
    """The "Your exports" page: one linked row per ZIP, newest first."""
    esc = html.escape
    if entries:
        rows = "".join(
            f"<tr><td><a href=\"/exports/{esc(entry['name'], quote=True)}\">"
            f"{esc(entry['name'])}</a></td><td>{esc(str(entry['size']))}</td>"
            f"<td>{esc(str(entry['modified']))}</td></tr>"
            for entry in entries)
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
    """The exports list page and file download routes."""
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
        try:
            payload = await anyio.to_thread.run_sync(exports.read_export, name)
        except FileNotFoundError:
            return Response("Not found", status_code=404, media_type="text/plain")
        except Exception:
            log.exception("export download failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return Response(payload, media_type="application/zip",
                        headers={"Content-Disposition": f"attachment; filename=\"{name}\""})

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/exports", gate(show_exports), methods=["GET"]),
            Route("/exports/{name:path}", gate(download_export), methods=["GET"])]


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
                        headers={"Content-Disposition": f"inline; filename=\"{name}\""})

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


def upload_routes(engine, settings: Settings) -> list[Route]:
    """`POST /upload?name=<file name>` with the file as the body: hold it outside the books for 24 hours.

    A signed-in person holding the draft right on the company (in the open mode, the owner); the answer carries
    the upload id. A file over 10 MB is refused before its whole body is read: first by its Content-Length, then
    while streaming. Neither the bytes nor the name ever reach the log."""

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
            return JSONResponse({"error": e.code}, status_code=400)
        except Exception:
            log.exception("upload failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        return JSONResponse(held)

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/upload", gate(upload_file), methods=["POST"])]
