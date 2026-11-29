"""The approval page client and the page-to-door adapters.

``Page`` speaks the page API of the books server as a person does in a
browser: read a card, answer yes, no, or change something, and read the
waiting list when the server has it. ``card_shape`` and ``posted_shape``
turn page JSON into the door shapes the scorer reads.

Like the pages, ``Page`` sends the ``version`` of the card it was shown with
each Yes, No and Change: the version of the last card JSON it read under that
page token (from ``get``, from the waiting list, or from an answer that gave
the fresh card). An answer for a token it has not read yet reads the card
first, as a person opens the page before answering. So the client never
answers a fresh card that it was not shown.

In the open mode ``Page`` also sends the open-mode token of the start: it
reads it from the token file in the state folder and sends it as the cookie
of the open page. A server without a token (no file) gets no cookie.

Its API is final.
"""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request

from erpclaw_books_server.settings import OPEN_TOKEN_COOKIE, open_token_for_url

CARD_KEYS = ("action", "fields", "rows", "books", "filled_in", "warnings",
             "replaces", "approvable")
POSTED_KEYS = ("action", "text", "data", "amounts", "ledger", "prepared_by",
               "approved_by")


class PageError(Exception):
    """The page answered with an HTTP error or with unknown JSON."""


class UploadRefused(PageError):
    """The upload was refused: carries the route's code (``error``).

    The page route answers only ``{"error": <code>}`` (a wrong type, too
    large, active content), so the runner scores only that code.
    """

    def __init__(self, code: str):
        super().__init__(f"upload refused: {code}")
        self.code = code


def card_shape(page: dict) -> dict:
    """Page JSON to ``{"kind": "card", ...}`` for ``score.score_card``."""
    if not isinstance(page, dict):
        raise PageError(f"not a card object: {page!r}"[:200])
    out: dict = {"kind": "card"}
    for key in CARD_KEYS:
        if key in page:
            out[key] = page[key]
    return out


def posted_shape(page: dict) -> dict:
    """Page JSON after yes to ``{"kind": "posted", ...}`` for ``score.score_after``."""
    if not isinstance(page, dict):
        raise PageError(f"not a posted object: {page!r}"[:200])
    out: dict = {"kind": "posted"}
    for key in POSTED_KEYS:
        if key in page:
            out[key] = page[key]
    return out


def token_from_link(link: str) -> str:
    """The page token: the last part of the link."""
    return str(link).rstrip("/").rsplit("/", 1)[-1]


def _version_of(page) -> int | None:
    """The card version in page JSON, or None when it holds none."""
    version = page.get("version") if isinstance(page, dict) else None
    if isinstance(version, int) and not isinstance(version, bool):
        return version
    return None


def _upload_response(url, headers, raw, timeout):
    """Send headers first, honoring an early final response or 100 Continue."""
    import select
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    connection_type = (http.client.HTTPSConnection if parts.scheme == "https"
                       else http.client.HTTPConnection)
    conn = connection_type(parts.hostname, parts.port, timeout=timeout)
    try:
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn.putrequest("POST", path, skip_accept_encoding=True)
        for key, value in headers.items():
            conn.putheader(key, value)
        conn.putheader("Expect", "100-continue")
        conn.endheaders()
        response = conn.response_class(conn.sock, method="POST")
        send_body = True
        if select.select([conn.sock], [], [], min(2.0, timeout))[0]:
            first = response._read_status()
            if first[1] == 100:
                http.client.parse_headers(response.fp)
            else:
                # Keep the same buffered reader: it may already hold the body.
                response._read_status = lambda: first
                send_body = False
        send_error = None
        if send_body:
            try:
                conn.send(raw)
            except OSError as exc:
                send_error = exc
        try:
            response.begin()
            return response.status, response.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            if send_error is not None:
                raise send_error
            raise
    finally:
        conn.close()


class Page:
    """The page API at one public URL, as a person uses it in a browser."""

    def __init__(self, public_url: str):
        self.public_url = public_url.rstrip("/")
        # Page token to the version of the card last shown under it.
        self._shown: dict[str, int] = {}

    def _remember(self, token: str, page) -> None:
        version = _version_of(page)
        if version is not None:
            self._shown[token] = version

    def _answer(self, token: str, path: str, body: dict) -> dict:
        """POST one answer with the version of the card shown, then
        remember the version of the card that the answer returns."""
        if token not in self._shown:
            self.get(token)
        sent = dict(body)
        if token in self._shown:
            sent["version"] = self._shown[token]
        answered = self._call("POST", f"/api/cards/{token}/{path}", body=sent)
        self._remember(token, answered)
        return answered

    def _call(self, method: str, path: str, body: dict | None = None,
              timeout: float = 60.0) -> dict:
        data = None
        headers = {"Accept": "application/json"}
        token = open_token_for_url(self.public_url)
        if token:
            headers["Cookie"] = f"{OPEN_TOKEN_COOKIE}={token}"
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.public_url + path, data=data,
                                         headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
                status = response.status
        except urllib.error.HTTPError as exc:
            raise PageError(f"{method} {path}: HTTP {exc.code}") from None
        except OSError as exc:
            raise PageError(f"{method} {path}: {exc}") from None
        if status != 200:
            raise PageError(f"{method} {path}: HTTP {status}")
        try:
            parsed = json.loads(raw) if raw.strip() else None
        except ValueError:
            raise PageError(f"{method} {path}: not JSON") from None
        if not isinstance(parsed, dict):
            raise PageError(f"{method} {path}: not an object") from None
        return parsed

    def get(self, token: str) -> dict:
        """GET /api/cards/{token}: the card as JSON."""
        page = self._call("GET", f"/api/cards/{token}", timeout=15.0)
        self._remember(token, page)
        return page

    def yes(self, token: str) -> dict:
        """POST .../yes with the version shown: approve. Returns the new
        JSON of the card (the fresh card when the shown one is older)."""
        return self._answer(token, "yes", {})

    def no(self, token: str) -> dict:
        """POST .../no with the version shown: decline. Returns the new
        JSON of the card (the fresh card when the shown one is older)."""
        return self._answer(token, "no", {})

    def change(self, token: str, note: str) -> dict:
        """POST .../change with ``{"note": note}`` and the version shown.
        Returns the new JSON."""
        return self._answer(token, "change", {"note": note})

    def waiting(self) -> dict | None:
        """GET /api/waiting; None when the server has no such route."""
        try:
            payload = self._call("GET", "/api/waiting", timeout=15.0)
        except PageError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise
        for group in ("mine", "others"):
            for entry in payload.get(group) or []:
                if isinstance(entry, dict) and entry.get("link"):
                    self._remember(token_from_link(entry["link"]), entry)
        return payload

    def upload(self, name: str, data: bytes, timeout: float = 60.0) -> dict:
        """POST /upload?name=<name> with the file's bytes as the body.

        As the page client does: the open-mode token of the start goes
        as the cookie when the server has one (in the open mode the
        upload is the owner's). Returns the held upload (with
        ``upload_id``). A refused upload raises ``UploadRefused`` with
        the route's code; any other failure raises ``PageError``.
        """
        from urllib.parse import quote

        raw = bytes(data or b"")
        headers = {"Accept": "application/json",
                   "Content-Type": "application/octet-stream",
                   "Content-Length": str(len(raw))}
        token = open_token_for_url(self.public_url)
        if token:
            headers["Cookie"] = f"{OPEN_TOKEN_COOKIE}={token}"
        url = f"{self.public_url}/upload?name={quote(name or '', safe='')}"
        try:
            status, body = _upload_response(url, headers, raw, timeout)
        except (OSError, http.client.HTTPException) as exc:
            raise PageError(f"POST /upload: {exc}") from None
        if status >= 400:
            try:
                parsed = json.loads(body) if body.strip() else None
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and isinstance(
                    parsed.get("error"), str):
                raise UploadRefused(parsed["error"]) from None
            raise PageError(f"POST /upload: HTTP {status}") from None
        if status != 200:
            raise PageError(f"POST /upload: HTTP {status}")
        try:
            parsed = json.loads(body) if body.strip() else None
        except ValueError:
            raise PageError("POST /upload: not JSON") from None
        if not isinstance(parsed, dict):
            raise PageError("POST /upload: not an object") from None
        if isinstance(parsed.get("error"), str):
            raise UploadRefused(parsed["error"])
        return parsed
