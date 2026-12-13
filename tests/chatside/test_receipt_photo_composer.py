"""A photo in the chat goes to the books first, and to the model only after the person says so.

The chat page's own steps, in its patch (``37-erpclaw-receipt-photo.patch``), checked by its bun suites in a copy of
the pinned source with every patch applied:

- test 12: the proxy allows ``POST /upload`` and ``GET /api/cards/{token}/photo`` and refuses other methods on them;
  the upload passes only with the chat's own sign-in (the chat server's own check), which never reaches the books,
  and without it the proxy answers its own 404 and the books server never sees it (the proxy's own suite,
  ``books-proxy.test.ts``, and the live check through the built program below);
- test 13: the shared card panel draws the card's photo with a ``blob:`` source beside the Amount row, fetched once
  through the books fetch layer, and the token is not in the page (``books-card-photo.test.tsx``);
- test 14 and the core promise: no photo is sent without a yes; Keep sends the text alone with the kept line, and
  each send asks again; a HEIC photo shows its words, uploads nothing and sends nothing; a JPEG goes to the books
  first, drawn upright, then the question names the model and the provider, and Send carries one
  ``data:image/jpeg`` file with the uploaded bytes' sha256 and no APP1 segment (``erpclaw-receipt-photo.test.ts``).

A later patch (``39-erpclaw-receipt-photo-once.patch``) keeps that yes to its own message. The chat builds each model
request from the whole stored conversation, so a photo sent once went again with every later message, also to another
model after a switch. Now:

- the request builder puts the photo only in the requests that answer its own message, on the model that message was
  sent to; every other request carries one line in its place; a new yes (the photo again in a new message) puts it in
  that request only (``packages/core/test/erpclaw-receipt-photo.test.ts``, and live through the built program below);
- the question's words name a Mac only inside the Mac app, and this computer in any other browser
  (``erpclaw-receipt-photo-words.test.ts``).
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, make_tree, remove_tree, source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCH = next(iter(sorted(PATCHES.glob("*-erpclaw-receipt-photo.patch"))), PATCHES / "missing-receipt-photo.patch")
ONCE_PATCH = PATCHES / "39-erpclaw-receipt-photo-once.patch"
SIGN_IN_RETURN_PATCH = "38-erpclaw-card-session-return.patch"
README = PATCHES / "README.md"

EARLIER_LINE = "[the receipt photo of an earlier message: not sent again]"
OTHER_MODEL_LINE = "[the receipt photo of this message: not sent to this model]"
KEEP_COMPUTER = "Keep it on this computer"
KEPT_COMPUTER = "The photo stays on this computer. Say the amount; the photo is kept with the expense."
KEEP_MAC = "Keep it on this Mac"
KEPT_MAC = "The photo stays on this Mac. Say the amount; the photo is kept with the expense."

COMPOSER_SUITE = "src/composer/erpclaw-receipt-photo.test.ts"
WORDS_SUITE = "src/composer/erpclaw-receipt-photo-words.test.ts"
REQUEST_SUITE = "test/erpclaw-receipt-photo.test.ts"
REQUEST_MODULE = "packages/core/src/session/runner/erpclaw-receipt-photo.ts"
CARD_SUITE = "src/session/requests/books-card-photo.test.tsx"
PROXY_SUITE = "src/services/books-proxy.test.ts"


def _bun() -> str:
    for cand in (os.environ.get("BUN"), str(Path.home() / ".bun" / "bin" / "bun"), "bun"):
        if cand and (Path(cand).is_file() or cand == "bun"):
            return cand
    pytest.skip("bun is missing")


def _added(patch: Path = PATCH, name: str | None = None, context: bool = False) -> str:
    """The added lines of a patch, or of one file in it; with ``context``, its unchanged lines too (the new side)."""
    out: list[str] = []
    inside = name is None
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = name is None or line.endswith(f" b/{name}")
        elif inside and ((line.startswith("+") and not line.startswith("+++")) or (context and line.startswith(" "))):
            out.append(line[1:])
    return "\n".join(out)


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    assert PATCH.is_file(), "the receipt photo patch is missing"
    src = source_dir()
    if not (src / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    dst = tmp_path_factory.mktemp("opencode-receipt-photo") / "src"
    make_tree(dst, PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    for rel in ["node_modules", *[f"packages/{p}/node_modules" for p in os.listdir(src / "packages")]]:
        link, target = dst / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    yield dst
    remove_tree(dst)


def _run(tree: Path, package: str, suite: str, preloads: list[str]) -> str:
    argv = [_bun(), "test", "--conditions=browser", "--isolate"]
    for one in preloads:
        argv += ["--preload", one]
    r = subprocess.run([*argv, f"./{suite}"], cwd=tree / "packages" / package,
                       capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"\b0 fail\b", out), out[-3000:]
    return out


APP_PRELOADS = ["./happydom.ts", "./src/session/requests/books-inbox-tsx-preload.ts"]


def test_the_patch_is_one_purpose_with_its_readme_line():
    """The patch touches the composer, the shared card draw and the proxy (with its wiring) only, and the README
    names it."""
    assert PATCH.is_file(), "the receipt photo patch is missing"
    stat = subprocess.run(["git", "apply", "--stat", str(PATCH)], cwd=REPO, capture_output=True, text=True).stdout
    for name in ("erpclaw-receipt-photo.ts", "attachments.ts", "destination.ts", "submit.ts", "books-card-photo.ts",
                 "books-card-panel.tsx", "books-card.ts", "books-proxy.ts", "server-process.ts"):
        assert name in stat, stat
    for name in ("packages/server", "packages/core", "books-sign-in.ts"):
        assert name not in stat, stat
    added = _added()
    for words in ("This photo is in the HEIC format, which the books cannot keep. Share or save it as JPEG, then "
                  "attach it again. Nothing was sent.",
                  "Send this photo to ${model} from ${provider} to read the amount? ${provider}'s own terms apply "
                  "to it.",
                  '"Send the photo"', '"Keep it on this Mac"',
                  "The photo stays on this Mac. Say the amount; the photo is kept with the expense.",
                  '{ method: "GET", pattern: "/api/cards/{token}/photo" }',
                  '{ method: "POST", pattern: "/upload" }'):
        assert words in added, words
    assert PATCH.name in README.read_text(encoding="utf-8")


def test_no_photo_leaves_without_a_yes_and_the_composer_steps(tree):
    """Test 14 and the core promise: zero photos sent without a yes."""
    out = _run(tree, "app", COMPOSER_SUITE, APP_PRELOADS)
    assert re.search(r"\b5 pass\b", out), out[-3000:]


def test_the_card_draws_its_photo_from_a_blob(tree):
    """Test 13: the shared card panel (chat card and inbox)."""
    out = _run(tree, "app", CARD_SUITE, APP_PRELOADS)
    assert re.search(r"\b2 pass\b", out), out[-3000:]


def test_the_proxy_allows_the_two_photo_routes(tree):
    """Test 12: the proxy's list and its refusals of other methods."""
    _run(tree, "cli", PROXY_SUITE, [])


def test_the_photo_once_patch_follows_the_card_session_return_with_its_readme_line():
    """The later patch comes after patch 38 (it reads the Mac app's token with patch 38's own check) and touches the
    chat's request builder and the composer's photo words only, never the books proxy or the card; the README names it
    after patch 38 with both lines and all four words."""
    assert ONCE_PATCH.is_file(), "the photo once patch is missing"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert names.index(SIGN_IN_RETURN_PATCH) < names.index(ONCE_PATCH.name), names
    assert names.index(PATCH.name) < names.index(ONCE_PATCH.name), names
    files = [line.split(" b/", 1)[1] for line in ONCE_PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert sorted(files) == sorted([
        "packages/app/src/composer/attachments/attachments.ts",
        "packages/app/src/composer/erpclaw-receipt-photo-words.test.ts",
        "packages/app/src/composer/erpclaw-receipt-photo.ts",
        "packages/app/src/composer/submit.ts",
        "packages/core/src/session/model-request.ts",
        REQUEST_MODULE,
        "packages/core/" + REQUEST_SUITE,
    ]), files

    module = _added(ONCE_PATCH, REQUEST_MODULE)
    assert f'ERPCLAW_PHOTO_EARLIER = "{EARLIER_LINE}"' in module
    assert f'ERPCLAW_PHOTO_OTHER_MODEL = "{OTHER_MODEL_LINE}"' in module
    builder = _added(ONCE_PATCH, "packages/core/src/session/model-request.ts")
    assert "erpclawPhotoPlaces(input.messages, input.model.ref)" in builder
    assert "erpclawPhotoLine(toLLMMessages([message], input.model.ref, providerMetadataKey), photos.get(message.id))" \
        in builder

    words = _added(ONCE_PATCH, "packages/app/src/composer/erpclaw-receipt-photo.ts", context=True)
    for text in (f'ERPCLAW_PHOTO_KEEP = "{KEEP_COMPUTER}"', f'  "{KEPT_COMPUTER}"', f'ERPCLAW_PHOTO_KEEP_MAC = "{KEEP_MAC}"',
                 f'ERPCLAW_PHOTO_KEPT_LINE_MAC =\n  "{KEPT_MAC}"',
                 "return booksInMacApp() ? ERPCLAW_PHOTO_KEEP_MAC : ERPCLAW_PHOTO_KEEP",
                 "return booksInMacApp() ? ERPCLAW_PHOTO_KEPT_LINE_MAC : ERPCLAW_PHOTO_KEPT_LINE"):
        assert text in words, text
    # The Mac app is read by patch 38's one check, never by a second copy of the token here.
    assert 'import { booksInMacApp } from "@/session/requests/books-sign-in"' in words
    assert "ERPClawMac" not in words and "userAgent" not in words
    readme = README.read_text(encoding="utf-8")
    assert readme.index(SIGN_IN_RETURN_PATCH) < readme.index(ONCE_PATCH.name)
    line = next(one for one in readme.splitlines() if one.startswith(f"- {ONCE_PATCH.name}:"))
    for text in (EARLIER_LINE, OTHER_MODEL_LINE, KEEP_COMPUTER, KEPT_COMPUTER, KEEP_MAC, KEPT_MAC):
        assert text in line, text


def test_the_request_builder_sends_a_photo_with_its_own_message_only(tree):
    """The chat's request builder, with the stored conversation: two messages after one yes, the first request holds
    the photo and the second the line and no photo; a second yes puts it in that request only; a model switch (inside
    the turn, or before the next message), or a message run on another model than it was sent to, carries no photo
    without the new model's own yes; a message with no recorded model choice goes by the session's switches."""
    r = subprocess.run([_bun(), "test", f"./{REQUEST_SUITE}"], cwd=tree / "packages" / "core",
                       capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert re.search(r"\b3 pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


def test_the_photo_words_name_a_mac_only_inside_the_mac_app(tree):
    """The Keep button and the kept line: the Mac app's words with its token in the user agent, this computer in
    Safari on a Mac and in a browser on Ubuntu (the question, and a model that cannot read the photo)."""
    out = _run(tree, "app", WORDS_SUITE, APP_PRELOADS)
    assert re.search(r"\b4 pass\b", out), out[-3000:]


def _basic(password: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()}


def _held_names(engine) -> list[str]:
    from erpclaw_core import uploads as core_uploads
    from erpclaw_core.common import company_ctx

    with engine.begin() as conn:
        return [row["name"] for row in core_uploads.held(company_ctx(conn), "owner")]


def test_the_upload_passes_the_proxy_with_the_chat_sign_in_only(engine, tmp_path):
    """Test 12, live through the built program: the composer's upload, as the page sends it (the books session, the
    csrf header and the chat password), is held by the books; the same request without the chat password, or with a
    wrong one, gets the proxy's own 404 and the books hold nothing from it."""
    from test_allow_list import _resolve_chat_binary
    from test_books_proxy import (
        _cookie_header,
        _cookies_of,
        _mint_owner_code,
        _request,
        _start_books,
        _start_serve,
        _stop,
    )
    from tests.file_samples import JPG_PLAIN

    chat_path = _resolve_chat_binary()
    code = _mint_owner_code(engine)
    password = "-".join(["every", "made", "up", "chat", "password"])
    books_proc, _, books_url = _start_books(open_page=False)
    try:
        proc, _drain, base, _ = _start_serve(chat_path, str(tmp_path / "trial"), password, books_url)
        try:
            status, headers, payload = _request("POST", base + "/books/api/sign-in", {"name": "owner", "code": code})
            assert status == 200, payload[:300]
            cookies = _cookies_of(headers)
            sent = {**_cookie_header(cookies), "x-csrf": cookies["erpclaw_csrf"], "Content-Type": "image/jpeg",
                    "Accept": "application/json"}
            url = base + "/books/upload?name=receipt.jpg"

            for chat in ({}, _basic("-".join(["every", "made", "up", "wrong"]))):
                status, _, payload = _request("POST", url, JPG_PLAIN, {**sent, **chat})
                assert (status, payload) == (404, b"not found"), (chat.keys(), status, payload[:300])
            assert _held_names(engine) == []

            status, _, payload = _request("POST", url, JPG_PLAIN, {**sent, **_basic(password)})
            assert status == 200, payload[:300]
            assert json.loads(payload.decode())["name"] == "receipt.jpg"
            assert _held_names(engine) == ["receipt.jpg"]
        finally:
            _stop(proc)
    finally:
        _stop(books_proc)


# A made-up 1x1 PNG, as the composer sends a photo after "Send the photo": a data: file of the message.
PNG_1PX = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def test_the_photo_goes_to_the_model_with_its_own_message_only(tmp_path):
    """Live through the built program and the stand-in model, each message sent as the chat page sends it (the model
    it chose in its metadata, the photo as a data: file only after the yes), with the requests the model receives:

    - one yes: that message's request holds the image; the next message's request holds the line in its place and no
      image;
    - a second yes (the photo again in a new message): that request holds one image, the first message's line beside
      it, and no other image;
    - after a switch to another model, the next request holds no image and both lines; a message that names the first
      model but runs on the new one holds no image and the other-model line; the new model's own yes puts the image in
      that request only."""
    from chatside import mock_model as mock_model_mod
    from chatside import settings as S
    from test_chatside_route_header import _resolve_chat_binary as _chat_binary
    from test_chatside_sent_model import _books_stand_in
    from tests.support import chatdrive

    chat_path = _chat_binary()
    service, thread, books_url = _books_stand_in([])
    model_server, mock_url = mock_model_mod.start([])
    chat = None
    try:
        cfg = S.render(books_url=books_url, model="mock/mock-other", mock_url=mock_url)
        chat = chatdrive.Chat(chat_path=chat_path, books_url=books_url, books_token="dummy-token",
                              books_today="2026-11-15", trial_dir=str(tmp_path / "trial"), settings=cfg,
                              keep_keys=())
        chat.start()
        sid = chat.session("owner", {"providerID": "mock", "id": "mock-small"})

        def send(text: str, model: str, photo: bool = False) -> dict:
            """One message and its turn; the one model request of that turn."""
            body: dict = {"text": text, "delivery": "steer",
                          "metadata": {"agent": "erpclaw", "model": {"providerID": "mock", "modelID": model}}}
            if photo:
                body["files"] = [{"uri": f"data:image/png;base64,{PNG_1PX}", "name": "receipt.png"}]
            seen = len(model_server.requests)
            status, data = chat._request("POST", f"/api/session/{sid}/prompt", body=body, timeout=60, sid=sid)
            assert status in (200, 201, 202, 204), (status, data)
            chat.wait_idle(sid, 90)
            sent = model_server.requests[seen:]
            assert len(sent) == 1, [one.get("model") for one in sent]
            return sent[0]

        def images(request: dict) -> int:
            return json.dumps(request.get("messages")).count("data:image/")

        def lines(request: dict, line: str) -> int:
            return json.dumps(request.get("messages")).count(line)

        first = send("Record this receipt", "mock-small", photo=True)
        assert (first["model"], images(first), lines(first, EARLIER_LINE)) == ("mock-small", 1, 0)
        second = send("Make it office supplies", "mock-small")
        assert (images(second), lines(second, EARLIER_LINE)) == (0, 1)
        third = send("Here it is again, read the total", "mock-small", photo=True)
        assert (images(third), lines(third, EARLIER_LINE)) == (1, 1)

        status, _ = chat._request("POST", f"/api/session/{sid}/model",
                                  body={"model": {"providerID": "mock", "id": "mock-other"}}, timeout=30, sid=sid)
        assert status in (200, 204), status
        fourth = send("And the tax on it?", "mock-other")
        assert (fourth["model"], images(fourth), lines(fourth, EARLIER_LINE)) == ("mock-other", 0, 2)
        fifth = send("Record this one too", "mock-small", photo=True)
        assert (fifth["model"], images(fifth), lines(fifth, OTHER_MODEL_LINE)) == ("mock-other", 0, 1)
        sixth = send("Read this one here", "mock-other", photo=True)
        assert (images(sixth), lines(sixth, EARLIER_LINE), lines(sixth, OTHER_MODEL_LINE)) == (1, 3, 0)
    finally:
        if chat is not None:
            chat.stop()
        model_server.shutdown()
        model_server.server_close()
        service.should_exit = True
        thread.join(timeout=10)
