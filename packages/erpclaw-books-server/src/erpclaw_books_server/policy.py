"""The policy page: the owner's posting limit, the writes that always ask, and the words a policy post leaves.

Viewing only. The page reads the limit through the `list_policy_limits` read, which needs `view`; the limit is
changed only by its card in the chat (`set_policy_limit`), never here. In open mode the page is gated as the
exports page is: the open-mode token, and no session or right.
"""
from __future__ import annotations

import html
import logging
from functools import partial

import anyio
from erpclaw_core import door, policy
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import signin, views
from .page import JSONResponse, gate_endpoint
from .settings import Settings

log = logging.getLogger(__name__)

# What each class means, in the owner's words, in the order the page shows them.
CLASS_WORDS = {
    "routine": "Routine entries: post with no card when their amount is within the limit.",
    "ask": "Always asks: cancels, reversals, settings, batches, provider results and anything not marked routine.",
    "money_out": "Always asks: payments out, such as paying a supplier, refunding a customer or an expense.",
    "mails": "Always asks: mail to a customer or supplier, even when the same write also posts.",
    "deletion": "Always asks: removing a document or a file.",
}


def policy_view(engine, person: dict) -> dict:
    """The page's content for this person, read through the limit read: the limit (or none), the classes and the
    words. A person without `view` gets the read's refusal."""
    answer = door.act(engine, policy.LIST, {}, person)
    if answer["kind"] != "read":
        return answer
    rows = answer["data"]["limits"]
    return {"kind": "policy", "text": answer["text"], "limit": rows[0] if rows else None,
            "classes": [{"class": name, "text": text} for name, text in CLASS_WORDS.items()],
            "posted_words": policy.POSTED_WORDS,
            "change": "Ask in the chat to set the posting limit; only the owner may set it."}


def _html(view: dict) -> str:
    def esc(text: str) -> str:  # text nodes only: an apostrophe stays as written
        return html.escape(text, quote=False)
    limit = view["limit"]
    if limit is None:
        now_line = "<p>No posting limit is set, so every write asks for approval.</p>"
    else:
        now_line = (f"<p>Posting limit: <strong>{esc(limit['routine_limit'])} {esc(limit['currency'])}</strong>"
                    f" (set by {esc(limit['set_by'])}).</p>")
    classes = "".join(f"<li>{esc(row['text'])}</li>" for row in view["classes"])
    return (f"<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>Posting limit</title><style>{views.STYLE}</style></head><body>"
            f"<div class=\"page\"><div class=\"card\">"
            f"<h1 class=\"title\">Posting limit</h1>{now_line}<ul>{classes}</ul>"
            f"<p>A post within the limit says: {esc(view['posted_words'])}</p>"
            f"<p>{esc(view['change'])}</p>"
            f"</div></div></body></html>")


def policy_routes(engine, settings: Settings) -> list[Route]:
    """GET /policy and GET /api/policy: viewing only."""
    async def _view(request: Request, signed_out: Response) -> Response | dict:
        try:
            if settings.open_page:
                person = await anyio.to_thread.run_sync(door.person, engine)
            else:
                person = await anyio.to_thread.run_sync(
                    signin.who, engine, request.cookies.get("erpclaw_session"))
                if person is None:
                    return signed_out
            view = await anyio.to_thread.run_sync(policy_view, engine, person)
        except Exception:
            log.exception("policy page failed")
            return JSONResponse({"error": "The server failed."}, status_code=500)
        if view["kind"] != "policy":
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return view

    async def show_policy(request: Request) -> Response:
        view = await _view(request, RedirectResponse("/sign-in", status_code=302))
        if isinstance(view, Response):
            return view
        return Response(_html(view), media_type="text/html; charset=utf-8")

    async def api_policy(request: Request) -> Response:
        view = await _view(request, JSONResponse({"error": "sign_in_needed"}, status_code=401))
        if isinstance(view, Response):
            return view
        return JSONResponse(view)

    gate = partial(gate_endpoint, settings=settings)
    return [Route("/policy", gate(show_policy), methods=["GET"]),
            Route("/api/policy", gate(api_policy), methods=["GET"])]
