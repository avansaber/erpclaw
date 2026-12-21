"""One consent check in the chat before every model request: nothing goes to the provider until the person approves.

The books server's gate held back the books' answers until the route's consent was live, but the chat sent what the
person typed, a photo after its own question's yes, and the whole stored conversation (earlier books answers too,
also to a new provider after a model switch) before any approval. Patch 41 asks the books server before every
request to a model's provider, in the step that sends it (``step.ts``), through the runner's own connection to the
books server (``check_consent``, with the request's route): only a live answer lets the request go. The route's
consent card shows like any card while the request waits, and the request goes after a Yes. A card that waits for
another person, a card not approved, a request with no route or no readable answer sends nothing and ends the turn
with one plain line. A new conversation's title waits for the same check.

Every way in reaches a model through that step on a chat server: the chat page, the full-screen chat, ``erpclaw
mini`` (``--standalone`` and ``--server``), ``erpclaw run`` (plain, and with ``-f`` files such as a photo or a PDF)
and ``erpclaw acp``. The chat page, the full-screen chat and ``mini`` show the card while the request waits; ``run``
and ``acp`` start their own server with no form, so their line holds the card's link for the person: ``run`` prints
it on its own output, ``acp`` gives it to its client as the prompt's error.

Static checks need nothing but the repo. The patched source and the patch's own ``bun`` suite need the pinned
source. Live checks need ``ERPCLAW_CHAT_PATH`` (the built program), the stand-in model and made-up books with no
test or demo mark, so every route needs the owner's consent; each assertion about what was sent reads the requests
the stand-in model received.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402
from test_books_card import _add_bookkeeper, _Books, _mint_code, _resolve_chat_binary  # noqa: E402
from test_books_display import LIVE_TODAY, _resolve_bun  # noqa: E402
from test_books_ready import _failed_idles, _requests, _run  # noqa: E402
from test_chatside_route_header import _resolve_source_dir  # noqa: E402

PATCHES = REPO / "chatside" / "patches"
PATCHES_README = PATCHES / "README.md"
PATCH = PATCHES / "41-erpclaw-consent-check.patch"
PATCH_BEFORE = "39-erpclaw-receipt-photo-once.patch"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

CHECK = "packages/core/src/session/runner/erpclaw-consent-check.ts"
RUNNER = "packages/core/src/session/runner/llm.ts"
STEP = "packages/core/src/session/runner/step.ts"
ACP = "packages/cli/src/commands/handlers/acp.ts"
BUN_TEST = "packages/core/test/erpclaw-consent-check.test.ts"
ACP_BUN_TEST = "packages/cli/test/acp/erpclaw-consent-check.test.ts"
MINI_BUN_TEST = "packages/tui/test/mini/erpclaw-consent-card.test.ts"
PATCH_FILES = {CHECK, RUNNER, STEP, ACP, BUN_TEST, ACP_BUN_TEST, MINI_BUN_TEST}
NEW_FILES = {CHECK, BUN_TEST, ACP_BUN_TEST, MINI_BUN_TEST}
# Each bun suite of the patch: its package, its file, and how many of its tests pass.
BUN_SUITES = [("core", "test/erpclaw-consent-check.test.ts", 15),
              ("cli", "test/acp/erpclaw-consent-check.test.ts", 3),
              ("tui", "test/mini/erpclaw-consent-card.test.ts", 2)]
RUN_HANDLER = "packages/cli/src/commands/handlers/run.ts"
MINI_HANDLER = "packages/cli/src/commands/handlers/mini.ts"
ALLOW_LIST = "packages/server/src/erpclaw-allow-list.ts"
NO_FORM = 'process.env.ERPCLAW_RUN_SHOWS_NO_FORM = "1"'

CONSENT_TYPE = "erpclaw.consent"
WAITS_ANOTHER = "Nothing was sent to the model. The card is ready. It waits for a person who may approve it."
NOT_APPROVED = ("Nothing was sent to the model, because its card was not approved. Send your message again to see "
                "the card.")
NOT_READY = "The books are not reachable yet; try again in a moment."


def _patch_files(patch: Path) -> list[str]:
    return [line.split(" ")[-1][2:] for line in patch.read_text(encoding="utf-8").splitlines()
            if line.startswith("diff --git ")]


def _added_text(patch: Path, name: str | None = None) -> str:
    out: list[str] = []
    inside = name is None
    for line in patch.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = name is None or line.endswith(f" b/{name}")
            continue
        if inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _code(text: str) -> str:
    """The text without its comment lines."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith(("//", "*", "/*")))


# ---------------------------------------------------------------------------
# The patch
# ---------------------------------------------------------------------------

def test_patch_41_comes_after_patch_39_and_the_readme_names_it():
    assert PATCH.is_file(), f"missing patch file: {PATCH}"
    names = sorted(p.name for p in PATCHES.glob("*.patch"))
    assert PATCH_BEFORE in names, names
    assert names.index(PATCH.name) > names.index(PATCH_BEFORE), names
    text = PATCHES_README.read_text(encoding="utf-8")
    assert text.index(PATCH.name) > text.index(PATCH_BEFORE)
    line = next(one for one in text.splitlines() if PATCH.name in one)
    for words in ("every model request", "check_consent", WAITS_ANOTHER, NOT_READY, "erpclaw run", "title"):
        assert words in line, words


def test_the_readme_gives_the_update_order_and_the_line_of_an_older_chat_program():
    """An older chat program sends no address and takes the books' refusal for a card that was not approved, so the
    README names that exact line and says to build the chat program again, before the books start again. A model that
    the books do not offer ends with the same line, so the entry gives that cause and its way on too."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    entry = next(one for one in readme.splitlines() if NOT_APPROVED in one)
    for words in ("older than your books", "erpclaw serve", "step 6", "step 8"):
        assert words in entry, words
    stays = entry.split("If the line stays after that", 1)[1]
    for words in ("your books do not offer this model", "choose another one (step 7)"):
        assert words in stays, words
    update = readme.split("**An update** of ERPClaw", 1)[1].split("\n## ", 1)[0]
    order = ["Stop the chat", "erpclaw-books-update", "build the chat program again", "Start the books server again",
             "Start the chat again"]
    at = [update.index(words) for words in order]
    assert at == sorted(at), at
    assert "if in doubt, build it" in update


def test_patch_changes_only_its_files():
    assert set(_patch_files(PATCH)) == PATCH_FILES, sorted(_patch_files(PATCH))
    text = PATCH.read_text(encoding="utf-8")
    for name in NEW_FILES:
        assert f"--- /dev/null\n+++ b/{name}" in text, f"{name} is not a new file"
    for name in (RUNNER, STEP, ACP):
        assert f"--- a/{name}\n+++ b/{name}" in text


def test_the_step_asks_before_its_request_and_the_runner_holds_no_words():
    step = _added_text(PATCH, STEP)
    assert "ErpclawConsentCheck.beforeRequest(input.sessionID, input.model.ref)" in step
    assert "if (consent !== undefined) return yield* new StepFailedError({ error: consent })" in step
    runner = _code(_added_text(PATCH, RUNNER))
    assert "ErpclawConsentCheck.install(mcp)" in runner
    assert "ErpclawConsentCheck.afterCheck(sessionID, title.generate(sessionID))" in runner
    # The words and the tool name live in the module only.
    for words in (WAITS_ANOTHER, NOT_APPROVED, "check_consent"):
        assert words not in runner and words not in _code(step)
        assert _code(_added_text(PATCH, CHECK)).count(words) == 1, words


def test_the_check_is_the_same_for_every_model_and_sends_nothing_of_the_conversation():
    added = _code(_added_text(PATCH, CHECK) + "\n" + _added_text(PATCH, RUNNER) + "\n" + _added_text(PATCH, STEP))
    for name in ("haiku", "sonnet", "gemma", "qwen", "claude", "anthropic", "openrouter", "ollama", "gemini", "gpt"):
        assert name not in added.lower(), name
    module = _code(_added_text(PATCH, CHECK))
    # The check sends the session, the route and no arguments: nothing of the request it guards.
    assert "args: {}," in module
    assert "messages" not in module and "prepared" not in module


@pytest.mark.parametrize("name,code", [("ADDRESS_UNKNOWN_TEXT", "address_unknown"),
                                       ("ADDRESS_FIXED_TEXT", "address_fixed")])
def test_the_line_for_a_refused_address_is_the_books_own(name, code):
    from erpclaw_books_server import tools

    module = _code(_added_text(PATCH, CHECK))
    assert f'answer.code === "{code}"' in module
    said = re.search(name + r""" =((?:\s*\+?\s*"[^"]*")+)""", module)
    assert said, f"the check holds no line for {code}"
    assert "".join(re.findall(r'"([^"]*)"', said.group(1))) == "Nothing was sent to the model. " + getattr(tools, name)
    if code == "address_fixed":
        # The whole address: a baseURL without /v1 passes the books' check and then misses the model.
        assert "the baseURL https://api.meta.ai/v1," in getattr(tools, name)


# ---------------------------------------------------------------------------
# The patched source and the patch's own bun suite
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def patched_tree(tmp_path_factory):
    src = _resolve_source_dir()
    dst = tmp_path_factory.mktemp("opencode-consent") / "src"
    _run(["git", "clone", "--quiet", "--no-checkout", str(src), str(dst)])
    _run(["git", "-C", str(dst), "checkout", "--quiet", "--detach", PIN])
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches, [p.name for p in patches]
    for one in patches:
        _run(["git", "-C", str(dst), "apply", str(one)])
    return dst


def test_the_step_checks_before_it_streams_and_the_title_waits(patched_tree):
    step = (patched_tree / STEP).read_text(encoding="utf-8")
    checked = step.index("ErpclawConsentCheck.beforeRequest(input.sessionID, input.model.ref)")
    assert checked < step.index("const modelAttributes = {") < step.index("yield* publisher.publish(event)")
    runner = (patched_tree / RUNNER).read_text(encoding="utf-8")
    assert runner.index("ErpclawConsentCheck.install(mcp)") < runner.index("const titles = yield* FiberMap.make")
    assert "FiberMap.run(titles, sessionID, title.generate(sessionID)" not in runner


@pytest.mark.parametrize("package,suite,passing", BUN_SUITES, ids=[one[0] for one in BUN_SUITES])
def test_bun_the_check_and_every_way_in(patched_tree, package, suite, passing):
    """The check alone and for each way in (core: the chat page, the full-screen chat, run, run with files, mini with
    its own server and with a named one, acp); acp's line as its client gets it (cli); the card in mini (tui)."""
    src = _resolve_source_dir()
    if not (src / "packages" / package / "node_modules").is_dir():
        pytest.skip("opencode source folder has no installed packages")
    for rel in ["node_modules", *[f"packages/{p}/node_modules" for p in os.listdir(src / "packages")]]:
        link, target = patched_tree / rel, src / rel
        if target.is_dir() and not link.exists():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    bun = _resolve_bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    env.pop("ERPCLAW_RUN_SHOWS_NO_FORM", None)
    r = subprocess.run([bun, "test", suite], cwd=patched_tree / "packages" / package, env=env,
                       capture_output=True, text=True, timeout=600)
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, out[-4000:]
    assert re.search(rf"\b{passing} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]


def test_every_way_in_reaches_a_model_only_through_the_checked_step(patched_tree):
    """run, mini and acp each send the person's message to a session on a chat server, whose runner makes every
    model request in the checked step: the allow list refuses the other routes that make one, the settings make no
    title and no compaction of their own, run and acp start their server with no form (their line holds the link),
    and mini keeps the form (it shows the card as the full-screen chat does)."""
    allow = (patched_tree / ALLOW_LIST).read_text(encoding="utf-8")
    allowed, refused = allow.split("export const REFUSED", 1)
    assert '{ method: "POST", path: "/api/session/:sessionID/prompt"' in allowed
    for path in ("compact", "generate", "command", "synthetic"):
        row = f'{{ method: "POST", path: "/api/session/:sessionID/{path}"'
        assert row in refused and row not in allowed, path
    settings = S.render(books_url="http://127.0.0.1:1", model="mock/mock-small", mock_url="http://127.0.0.1:2")
    assert settings["compaction"] == {"auto": False}
    assert settings["agents"]["title"] == {"disabled": True}

    run = (patched_tree / RUN_HANDLER).read_text(encoding="utf-8")
    assert run.index(NO_FORM) < run.index("ServerConnection.resolve(")
    acp = (patched_tree / ACP).read_text(encoding="utf-8")
    assert acp.index(NO_FORM) < acp.index("yield* Standalone.start()")
    mini = (patched_tree / MINI_HANDLER).read_text(encoding="utf-8")
    assert "ERPCLAW_RUN_SHOWS_NO_FORM" not in mini
    module = (patched_tree / CHECK).read_text(encoding="utf-8")
    assert 'process.env.ERPCLAW_RUN_SHOWS_NO_FORM === "1"' in module


# ---------------------------------------------------------------------------
# Live: the built chat program, the stand-in model, books with no mark
# ---------------------------------------------------------------------------

ASKED = "How much do our customers owe us in total?"
METRIC_CALL = {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}}
# A made-up 1x1 PNG, as the composer sends a photo after "Send the photo": a data: file of the message.
PNG_1PX = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
# Long enough for a chat that sends too early to have sent.
SETTLE_S = 3


class _UnmarkedBooks(_Books):
    """Made-up books without the test or demo mark: every model route needs the owner's consent."""

    def __init__(self, tag: str):
        # A database name takes letters, digits and "_" only; the tags name the ways in ("mini-server", "run-bill.pdf").
        super().__init__(re.sub(r"[^A-Za-z0-9_]", "_", tag))

    def setup(self) -> str:
        from sqlalchemy import delete

        from erpclaw_core import db

        runtime = super().setup()
        with self.engines[0].begin() as conn:
            conn.execute(delete(db.owner).where(db.owner.c.mark.in_([db.DEMO_MARK, db.EVAL_MARK])))
        return runtime

    def token_for(self, name: str) -> str:
        from erpclaw_core import administration

        with self.engines[0].begin() as conn:
            return administration.issue_token(conn, name)


class _Page:
    """The books page, signed in as one person, as a browser uses it."""

    def __init__(self, public_url: str, books: _UnmarkedBooks, name: str = "owner"):
        self.url = public_url.rstrip("/")
        status, headers, _ = self._call("POST", "/api/sign-in", {"name": name, "code": _mint_code(books, name)})
        assert status == 200, status
        self.cookies: dict[str, str] = {}
        for key, value in headers:
            if key.lower() == "set-cookie":
                first = value.split(";", 1)[0]
                if "=" in first:
                    cookie, raw = first.split("=", 1)
                    self.cookies[cookie.strip()] = raw.strip().strip('"')
        assert "erpclaw_session" in self.cookies and "erpclaw_csrf" in self.cookies, self.cookies

    def _call(self, method: str, path: str, body: dict | None = None, cookies: dict | None = None):
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, list(response.headers.items()), response.read().decode("utf-8", "replace")

    def card(self, token: str) -> dict:
        status, _, raw = self._call("GET", f"/api/cards/{token}", cookies=self.cookies)
        assert status == 200, raw[:300]
        return json.loads(raw)

    def waiting_link(self) -> str | None:
        """The page link of the first card that waits for this person, from the books' waiting list."""
        status, _, raw = self._call("GET", "/api/waiting", cookies=self.cookies)
        assert status == 200, raw[:300]
        mine = json.loads(raw).get("mine") or []
        return mine[0].get("link") if mine else None

    def answer(self, token: str, answer: str) -> dict:
        shown = self.card(token)
        status, _, raw = self._call("POST", f"/api/cards/{token}/{answer}",
                                    {"csrf": self.cookies["erpclaw_csrf"], "version": shown["version"]},
                                    cookies=self.cookies)
        assert status == 200, raw[:300]
        return json.loads(raw)


class _World:
    """Unmarked made-up books, the books server (signed-in mode), the stand-in model and the chat, which signs in
    to the books as ``person``."""

    def __init__(self, tmp_path: Path, tag: str, script: list, *, person: str = "owner",
                 model: str = "mock/mock-small"):
        from tests.support import chatcheck, chatdrive

        chat_path = _resolve_chat_binary()
        self.books = _UnmarkedBooks(tag)
        self.server_proc = self.mock = self.chat = None
        try:
            runtime_url = self.books.setup()
            if person != "owner":
                _add_bookkeeper(self.books, person)
            token = self.books.token_for(person)
            state_dir = tmp_path / "books-state"
            state_dir.mkdir(exist_ok=True)
            env = dict(os.environ)
            env["ERPCLAW_DATABASE_URL"] = runtime_url
            env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
            env["ERPCLAW_MAIL_DIR"] = str(tmp_path)
            env["TZ"] = "UTC"
            for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                         "ERPCLAW_ALLOW_OWNER_RUNTIME"):
                env.pop(name, None)
            self.server_proc, _drain, self.public_url = chatcheck.start_books_server(env)
            self.mock, mock_url = mock_model_mod.start(list(script))
            os.environ["ERPCLAW_BOOKS_URL"] = self.public_url
            self.chat = chatdrive.Chat(
                chat_path=chat_path, books_url=self.public_url, books_token=token, books_today=LIVE_TODAY,
                trial_dir=str(tmp_path / "trial"),
                settings=S.render(books_url=self.public_url, model=model, mock_url=mock_url), keep_keys=())
            self.chat.start()
            self.sid = self.chat.session(person, {"providerID": "mock", "id": "mock-small"})
            self.page = _Page(self.public_url, self.books)
        except BaseException:
            self.stop()
            raise

    def send(self, text: str, *, model: str = "mock-small", photo: bool = False) -> None:
        """One message as the chat page sends it: the model it chose, and the photo only after its own yes."""
        body: dict = {"text": text, "delivery": "steer",
                      "metadata": {"agent": "erpclaw", "model": {"providerID": "mock", "modelID": model}}}
        if photo:
            body["files"] = [{"uri": f"data:image/png;base64,{PNG_1PX}", "name": "receipt.png"}]
        status, data = self.chat._request("POST", f"/api/session/{self.sid}/prompt", body=body, timeout=60,
                                          sid=self.sid)
        assert status in (200, 201, 202, 204), (status, data)

    def consent_card(self, seen: set, timeout: float = 120) -> tuple[str, dict]:
        """The consent card the chat shows: its page token and the card as the page gives it."""
        from tests.support import chatcheck

        form = chatcheck.wait_for_form(self.chat, seen, timeout)
        assert form, "the chat showed no consent card"
        seen.add(form["id"])
        token = chatcheck.token_from_link(form["url"])
        card = self.page.card(token)
        assert card["action"] == "consent_hosted_model", card
        return token, card

    def sent(self) -> list[dict]:
        return _requests(self.mock)

    def stop(self) -> None:
        from tests.support import chatcheck

        os.environ.pop("ERPCLAW_BOOKS_URL", None)
        if self.chat is not None:
            try:
                self.chat.stop()
            except Exception:
                pass
        if self.mock is not None:
            try:
                self.mock.shutdown()
                self.mock.server_close()
            except Exception:
                pass
        if self.server_proc is not None:
            chatcheck.stop_process(self.server_proc)
        self.books.close()


def _blob(requests: list[dict]) -> str:
    return json.dumps(requests)


def test_live_the_first_typed_message_waits_for_the_consent(tmp_path):
    """The typed words: the consent card shows, the provider gets no request before the Yes, and after it the
    message goes, with the books' answer in the next step. The conversation's next message goes at once."""
    world = _World(tmp_path, "typed", [METRIC_CALL, {"text": "Your customers owe that much."}, {"text": "Done."}])
    try:
        world.send(ASKED)
        token, card = world.consent_card(set())
        time.sleep(SETTLE_S)
        assert world.sent() == [], "a request reached the model before the consent"
        assert world.page.answer(token, "yes")["state"] == "posted"
        assert world.chat.wait_idle(world.sid, 120), "the turn did not end after the Yes"
        sent = world.sent()
        assert len(sent) == 2 and ASKED in _blob(sent[:1]), [one.get("model") for one in sent]
        assert _failed_idles(world.chat.raw_messages(world.sid)) == []
        world.send("Thank you.")
        assert world.chat.wait_idle(world.sid, 120)
        assert len(world.sent()) == 3
    finally:
        world.stop()


def test_live_a_photo_after_its_yes_waits_for_the_consent(tmp_path):
    """A receipt photo after its own question's yes: nothing goes before the consent, a No sends nothing and ends
    the turn with the plain line, and after a Yes the photo goes with its message."""
    world = _World(tmp_path, "photo", [{"text": "I see the receipt."}])
    try:
        seen: set = set()
        world.send("Record this receipt", photo=True)
        token, _ = world.consent_card(seen)
        time.sleep(SETTLE_S)
        assert world.sent() == []
        assert world.page.answer(token, "no")["state"] == "declined"
        assert world.chat.wait_idle(world.sid, 120), "the turn did not end after the No"
        assert world.sent() == [], "the photo went without a consent"
        failed = _failed_idles(world.chat.raw_messages(world.sid))
        assert [(one["error"]["type"], one["error"]["message"]) for one in failed] == [(CONSENT_TYPE, NOT_APPROVED)]

        world.send("Record this receipt", photo=True)
        token, _ = world.consent_card(seen)
        time.sleep(SETTLE_S)
        assert world.sent() == []
        assert world.page.answer(token, "yes")["state"] == "posted"
        assert world.chat.wait_idle(world.sid, 120)
        sent = world.sent()
        assert len(sent) == 1 and _blob(sent).count("data:image/") == 1, _blob(sent)[-2000:]
    finally:
        world.stop()


def test_live_after_a_model_switch_nothing_goes_to_the_new_provider_before_its_consent(tmp_path):
    """After a model switch, the stored conversation (the earlier books answer with it) goes nowhere before the new
    route's own consent: its card shows, a No sends nothing, and only after its Yes does the new model get a
    request."""
    world = _World(tmp_path, "switch", [METRIC_CALL, {"text": "That is the total."}, {"text": "And again."}],
                   model="mock/mock-other")
    try:
        seen: set = set()
        world.send(ASKED)
        token, _ = world.consent_card(seen)
        assert world.page.answer(token, "yes")["state"] == "posted"
        assert world.chat.wait_idle(world.sid, 120)
        before = world.sent()
        assert [one.get("model") for one in before] == ["mock-small", "mock-small"], before
        answered = _blob(before[-1:])
        assert "receivables" in answered or "get_metric" in answered

        status, _ = world.chat._request("POST", f"/api/session/{world.sid}/model",
                                        body={"model": {"providerID": "mock", "id": "mock-other"}},
                                        timeout=30, sid=world.sid)
        assert status in (200, 204), status
        world.send("And now, how much do they owe?", model="mock-other")
        other, card = world.consent_card(seen)
        assert other != token
        time.sleep(SETTLE_S)
        assert world.sent() == before, "the new model got a request before its consent"
        assert world.page.answer(other, "no")["state"] == "declined"
        assert world.chat.wait_idle(world.sid, 120)
        assert world.sent() == before
        assert [one["error"]["message"] for one in _failed_idles(world.chat.raw_messages(world.sid))] == [
            NOT_APPROVED]

        world.send("And now, how much do they owe?", model="mock-other")
        again, _ = world.consent_card(seen)
        time.sleep(SETTLE_S)
        assert world.sent() == before
        assert world.page.answer(again, "yes")["state"] == "posted"
        assert world.chat.wait_idle(world.sid, 120)
        after = world.sent()[len(before):]
        assert [one.get("model") for one in after] == ["mock-other"], after
    finally:
        world.stop()


def test_live_a_card_that_waits_for_another_person_sends_nothing(tmp_path):
    """A person who may not approve a consent: the chat shows the waiting words, sends nothing, and shows no card
    for them to answer."""
    world = _World(tmp_path, "another", [{"text": "Never sent."}], person="Ana")
    try:
        world.send(ASKED)
        assert world.chat.wait_idle(world.sid, 120), "the turn did not end"
        time.sleep(SETTLE_S)
        assert world.sent() == [], "a request reached the model while the card waits for another person"
        failed = _failed_idles(world.chat.raw_messages(world.sid))
        assert [(one["error"]["type"], one["error"]["message"]) for one in failed] == [(CONSENT_TYPE, WAITS_ANOTHER)]
        assert world.chat.forms() == []
    finally:
        world.stop()


# ---------------------------------------------------------------------------
# Live: every way in (erpclaw run, erpclaw mini, erpclaw acp), each with its own server or a named one
# ---------------------------------------------------------------------------

RUN_LINK_LINE = "Nothing was sent to the model. The card waits for you. Answer it on its page:"
RUN_TIMEOUT = 240
# A made-up one-page PDF, as `erpclaw run -f bill.pdf` attaches it.
PDF_MADE_UP = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
               b"trailer<</Root 1 0 R>>\n%%EOF\n")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[@-Z\\-_]")


class _Command:
    """Unmarked made-up books, the books server (signed-in mode) and the stand-in model, and the folder and the
    settings of one chat command that starts its own chat server (``run``, ``mini --standalone``, ``acp``)."""

    def __init__(self, tmp_path: Path, tag: str, script: list):
        from tests.support import chatcheck

        self.chat_path = _resolve_chat_binary()
        self.books = _UnmarkedBooks(tag)
        self.server_proc = self.mock = None
        try:
            runtime_url = self.books.setup()
            token = self.books.token_for("owner")
            state_dir = tmp_path / "books-state"
            state_dir.mkdir(exist_ok=True)
            env = dict(os.environ)
            env["ERPCLAW_DATABASE_URL"] = runtime_url
            env["ERPCLAW_BOOKS_STATE_DIR"] = str(state_dir)
            env["ERPCLAW_MAIL_DIR"] = str(tmp_path)
            env["TZ"] = "UTC"
            for name in ("ERPCLAW_TODAY", "ERPCLAW_BOOKS_OPEN_PAGE", "ERPCLAW_BOOKS_TOOLS", "ERPCLAW_BOOKS_TOKEN",
                         "ERPCLAW_ALLOW_OWNER_RUNTIME"):
                env.pop(name, None)
            self.server_proc, _drain, self.public_url = chatcheck.start_books_server(env)
            self.mock, mock_url = mock_model_mod.start(list(script))
            trial = tmp_path / "trial"
            self.env = S.trial_env(str(trial), keep_keys=())
            self.work = trial / "work"
            self.work.mkdir(parents=True, exist_ok=True)
            self.env.pop("ERPCLAW_RUN_SHOWS_NO_FORM", None)
            self.env["ERPCLAW_BOOKS_URL"] = self.public_url
            self.env["ERPCLAW_BOOKS_TOKEN"] = token
            self.env["ERPCLAW_TODAY"] = LIVE_TODAY
            self.env["TZ"] = "UTC"
            self.env["PWD"] = str(self.work)
            settings = S.render(books_url=self.public_url, model="mock/mock-small", mock_url=mock_url)
            (self.work / "opencode.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
            self.page = _Page(self.public_url, self.books)
        except BaseException:
            self.stop()
            raise

    def sent(self) -> list[dict]:
        return _requests(self.mock)

    def stop(self) -> None:
        from tests.support import chatcheck

        if self.mock is not None:
            try:
                self.mock.shutdown()
                self.mock.server_close()
            except Exception:
                pass
        if self.server_proc is not None:
            chatcheck.stop_process(self.server_proc)
        self.books.close()


def _run_command(world: _Command, files: list[Path]) -> tuple[subprocess.CompletedProcess, str]:
    argv = [world.chat_path, "run", "--standalone"]
    for one in files:
        argv += ["-f", str(one)]
    proc = subprocess.run([*argv, ASKED], env=world.env, cwd=str(world.work), capture_output=True, text=True,
                          timeout=RUN_TIMEOUT)
    return proc, ANSI.sub("", (proc.stdout or "") + "\n" + (proc.stderr or ""))


@pytest.mark.parametrize("attached", ["", "receipt.png", "bill.pdf"], ids=["plain", "photo", "pdf"])
def test_live_erpclaw_run_sends_nothing_before_the_consent_and_prints_the_link(tmp_path, attached):
    """``erpclaw run``, plain and with ``-f`` (a photo, a PDF): before the consent the model gets no request (no
    text, no photo, no PDF), and the run prints the consent card's link on its own output and ends 1. After a Yes
    on that page, the same run goes, its file with it."""
    import base64

    world = _Command(tmp_path, f"run-{attached or 'plain'}", [{"text": "Recorded."}] * 4)
    try:
        files: list[Path] = []
        if attached:
            path = world.work / attached
            path.write_bytes(base64.b64decode(PNG_1PX) if attached.endswith(".png") else PDF_MADE_UP)
            files.append(path)
        proc, out = _run_command(world, files)
        assert world.sent() == [], "a request reached the model before the consent"
        lines = [line for line in out.splitlines() if RUN_LINK_LINE in line]
        assert lines, out[-4000:]
        link = lines[0].split(RUN_LINK_LINE, 1)[1].strip()
        assert link.startswith(world.public_url + "/a/"), lines
        assert proc.returncode == 1, out[-4000:]
        from tests.support import chatcheck

        token = chatcheck.token_from_link(link)
        assert world.page.card(token)["action"] == "consent_hosted_model"

        assert world.page.answer(token, "yes")["state"] == "posted"
        proc, out = _run_command(world, files)
        assert proc.returncode == 0, out[-4000:]
        assert RUN_LINK_LINE not in out
        sent = world.sent()
        assert len(sent) == 1 and ASKED in _blob(sent), _blob(sent)[-2000:]
        if attached.endswith(".png"):
            assert _blob(sent).count("data:image/") == 1, _blob(sent)[-2000:]
    finally:
        world.stop()


@pytest.mark.parametrize("way", ["--standalone", "--server"])
def test_live_erpclaw_mini_waits_for_the_consent(tmp_path, way):
    """``erpclaw mini`` with its own server and with a named one: the consent card shows, the model gets no request
    before the Yes, and after it the message goes."""
    from test_run_and_fullscreen_with_books import _Screen, _wait_for

    script = [{"text": "Your customers owe that much."}] * 4
    served = _World(tmp_path, "mini-server", script) if way == "--server" else None
    world = served or _Command(tmp_path, "mini-standalone", script)
    page = world.page
    screen = None
    try:
        if served is not None:
            env = S.trial_env(served.chat.trial_dir, keep_keys=())
            env["OPENCODE_PASSWORD"] = served.chat._password
            env["TZ"] = "UTC"
            env.pop("ERPCLAW_RUN_SHOWS_NO_FORM", None)
            cwd = Path(served.chat._work_dir)
            argv = [_resolve_chat_binary(), "mini", "--server", served.chat._base_url]
        else:
            env, cwd, argv = world.env, world.work, [world.chat_path, "mini", "--standalone"]
        env["PWD"] = str(cwd)
        screen = _Screen(argv, env, cwd)
        assert _wait_for(lambda: len(screen.plain()) > 0, 90), "mini did not start"
        time.sleep(SETTLE_S)
        screen.send(ASKED)
        assert _wait_for(lambda: "owe us in total" in screen.plain(), 30), screen.plain()[-3000:]
        screen.send("\r")
        from tests.support import chatcheck

        if served is not None:
            token, _ = served.consent_card(set())
        else:
            link = _wait_for(page.waiting_link, 120)
            assert link, screen.plain()[-3000:]
            token = chatcheck.token_from_link(link)
        time.sleep(SETTLE_S)
        assert world.sent() == [], "a request reached the model before the consent"
        assert screen.proc.poll() is None, screen.plain()[-3000:]
        assert page.card(token)["action"] == "consent_hosted_model"
        assert page.answer(token, "yes")["state"] == "posted"
        assert _wait_for(lambda: ASKED in _blob(world.sent()), 120), screen.plain()[-3000:]
    finally:
        if screen is not None:
            screen.stop()
        world.stop()


class _Acp:
    """``erpclaw acp`` over its standard input and output: one JSON-RPC message per line."""

    def __init__(self, world: _Command):
        import queue
        import threading

        self.proc = subprocess.Popen([world.chat_path, "acp"], env=world.env, cwd=str(world.work),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lines: "queue.Queue[dict]" = queue.Queue()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        self.next_id = 0

    def _read(self) -> None:
        for raw in self.proc.stdout:
            try:
                self.lines.put(json.loads(raw))
            except ValueError:
                continue

    def request(self, method: str, params: dict, timeout: float = 120) -> dict:
        import queue

        self.next_id += 1
        ident = self.next_id
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
                               + "\n").encode())
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                break
            if message.get("id") == ident and "method" not in message:
                return message
        raise AssertionError(f"acp gave no answer to {method}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=15)


def test_live_erpclaw_acp_sends_nothing_before_the_consent(tmp_path):
    """``erpclaw acp``: its own server shows no form, so the model gets no request without a live consent, and a
    prompt that its session takes ends with the line that holds the consent card's link, as the prompt's error."""
    world = _Command(tmp_path, "acp", [{"text": "Never sent."}] * 2)
    acp = None
    try:
        acp = _Acp(world)
        started = acp.request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                             "clientInfo": {"name": "consent-check", "version": "0.1.0"}})
        assert "result" in started, started
        session = acp.request("session/new", {"cwd": str(world.work), "mcpServers": []})
        if "result" in session:
            answer = acp.request("session/prompt", {"sessionId": session["result"]["sessionId"],
                                                    "prompt": [{"type": "text", "text": ASKED}]}, timeout=180)
            assert "error" in answer, answer
            message = json.dumps(answer["error"])
            assert RUN_LINK_LINE in message, message
            link = message.split(RUN_LINK_LINE, 1)[1].strip().split('"', 1)[0].split("\\", 1)[0]
            assert link.startswith(world.public_url + "/a/"), message
            from tests.support import chatcheck

            assert world.page.card(chatcheck.token_from_link(link))["action"] == "consent_hosted_model"
        time.sleep(SETTLE_S)
        assert world.sent() == [], "a request reached the model before the consent"
    finally:
        if acp is not None:
            acp.stop()
        world.stop()
