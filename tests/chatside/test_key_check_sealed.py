"""The key check and a model provider's own sealed reasoning.

A provider seals its reasoning (encrypted reasoning, a thinking signature, a thought signature) and wants it back
unchanged in the next request. The text is long and random, so the shape of a key can turn up in it by chance; the key
check then stopped every later request of the conversation. Patch 42 now skips such a text only at its own place in a
reasoning part, and only when the chat program received exactly that text from the same provider, model, conversation
and host. The record of received texts is in memory only, so after a restart a stored answer can hold a sealed text
that the program cannot know; when it looks like a key, that answer goes without the provider's own data (on the
route of the provider anthropic, each later answer that is not on the record too), and the check reads what is left. Everything else is read as
before: a key in a typed text, a tool answer, a readable summary or a file is still never sent. When our own check
withholds a request, the page says so and says to start a new conversation if the next message is stopped too.

The two bun files beside this one hold the cases; this file applies the chat patches to the pinned source, copies them
in and runs them. They need the pinned source (``OPENCODE_SRC_DIR`` or ``~/v3/opencode-src``) and Bun; without them
they skip. Each fake key is built at run time from parts: no whole one stands in these files.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from erpclaw_core import credentials

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import PIN, make_tree  # noqa: E402
from chatside import settings as S  # noqa: E402

HERE = Path(__file__).resolve().parent
PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "42-erpclaw-key-check.patch"
CORE_CASES = HERE / "key_check_sealed.test.ts"
PAGE_CASES = HERE / "key_check_withheld_page.test.ts"
CORE_TARGET = "packages/core/test/erpclaw-key-check-sealed.test.ts"
PAGE_TARGET = "packages/session-ui/src/timeline/erpclaw-key-withheld-page.test.ts"
CORE_PASSING = 52
PAGE_PASSING = 2

WITHHELD = "(message withheld: it held a credential)"
NEXT_STEP = "If the next message is stopped too, start a new conversation."

# The wire standards that our settings and routes use, and the protocol of each one that sends a sealed text. The
# OpenAI-compatible chat standard (the local model, the Ollama route) sends readable reasoning only.
SEALED_PROTOCOLS = {"openai-responses", "xai-responses", "anthropic-messages", "gemini", "openrouter-chat"}
STANDARDS = {"openai-compatible", "openrouter", "anthropic", "google", "openai-responses"}


def _added(name: str) -> str:
    out: list[str] = []
    inside = False
    for line in PATCH.read_text(encoding="utf-8").splitlines():
        if line.startswith("diff --git "):
            inside = line.endswith(f" b/{name}")
        elif inside and line.startswith("+") and not line.startswith("+++"):
            out.append(line[1:])
    return "\n".join(out)


def _bun() -> str:
    found = Path.home() / ".bun" / "bin" / "bun"
    if found.is_file():
        return str(found)
    which = shutil.which("bun")
    if which:
        return which
    pytest.skip("bun is missing")


# ---------------------------------------------------------------------------
# Without the source
# ---------------------------------------------------------------------------

def test_no_whole_key_stands_in_these_tests_or_in_the_patch():
    """No whole key may stand in a file: the tests build each one from parts at run time."""
    texts = {path.name: path.read_text(encoding="utf-8") for path in (CORE_CASES, PAGE_CASES, Path(__file__))}
    texts[PATCH.name] = PATCH.read_text(encoding="utf-8")
    for name, text in texts.items():
        for label, pattern in credentials.CREDENTIAL_SHAPES:
            if label == "password_assignment":
                continue
            assert pattern.search(text) is None, (name, label)


def test_each_provider_of_our_settings_is_covered_or_sends_no_sealed_text():
    """A new wire standard in the settings makes this red, so that its sealed fields are looked at."""
    routes = S.load_routes()
    standards = {entry["standard"] for entry in routes["routes"]}
    assert standards == STANDARDS, sorted(standards)
    code = _added("packages/core/src/session/erpclaw-key-check.ts")
    received = re.search(r"const RECEIVED: [^\n]*?> = \{(.*?)\n\}", code, re.S)
    assert received, "the table of received sealed fields is missing"
    names = set(re.findall(r'^  "?([a-z-]+)"?:', received.group(1), re.M))
    assert names == SEALED_PROTOCOLS, sorted(names)
    for protocol in SEALED_PROTOCOLS:
        assert f'case "{protocol}":' in code, protocol


def test_the_readme_line_says_what_is_left_out_and_when():
    """The page of the patches says when a sealed text is not checked, when an answer goes without it, and that a key
    elsewhere is still never sent."""
    line = next(one for one in (PATCHES / "README.md").read_text(encoding="utf-8").splitlines()
                if one.startswith(f"- {PATCH.name}:"))
    for words in (
        "A model's own sealed reasoning is not checked when it goes back unchanged to the same provider, model and "
        "address that sent it, in the same conversation.",
        "When the chat cannot know that (after a restart of the chat server, in a copied conversation, or after the "
        "address changed) and the text looks like a key, that answer is sent without the provider's own data, as after "
        "a change of model: its text, its tool calls and their results still go.",
        "On the route of the provider anthropic, each later answer whose sealed text the chat cannot know is then sent "
        "without it too.",
        "A key in typed text, a tool answer, a reasoning summary or a file name is still never sent.",
    ):
        assert words in line, words
    # The rule sits in the one request step, before the check of the body.
    code = _added("packages/core/src/session/model-request.ts")
    assert "messages: erpclawWithoutUnknownSealed(request.messages, sealed, request.model.route.endpoint.baseURL)" in code
    assert "beforeSend: checkProviderBody(media, sealed)" in code


def test_the_withheld_request_has_its_own_type_and_the_page_words():
    to_error = _added("packages/core/src/session/to-session-error.ts")
    assert 'const ERPCLAW_WITHHELD_TYPE = "erpclaw.key-withheld"' in to_error
    assert f"${{ERPCLAW_CREDENTIAL_WITHHELD}} {NEXT_STEP}" in to_error
    util = _added("packages/util/src/erpclaw-key-check.ts")
    assert f'export const ERPCLAW_CREDENTIAL_WITHHELD = "{WITHHELD}"' in util
    # Our refusal is known by the error object, never by its words.
    assert "if (erpclawWithheldByCheck(cause))" in to_error


# ---------------------------------------------------------------------------
# The bun cases, in the patched source with its own packages
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def installed_tree(tmp_path_factory):
    """The patched source with its own packages: the cases import the patched packages by name."""
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    tree = make_tree(tmp_path_factory.mktemp("opencode-sealed") / "src", PIN, patches)
    shutil.copyfile(CORE_CASES, tree / CORE_TARGET)
    shutil.copyfile(PAGE_CASES, tree / PAGE_TARGET)
    bun = _bun()
    env = dict(os.environ)
    env["PATH"] = str(Path(bun).parent) + os.pathsep + env.get("PATH", "")
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    return tree, bun, env


def _bun_test(installed_tree, package: str, target: str, passing: int) -> str:
    tree, bun, env = installed_tree
    done = subprocess.run([bun, "test", str(Path(target).relative_to(package)), "--timeout", "60000"],
                          cwd=tree / package, env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-4000:]
    assert re.search(rf"\b{passing} pass\b", out) and re.search(r"\b0 fail\b", out), out[-3000:]
    return out


def test_bun_a_sealed_text_goes_back_to_its_own_provider_and_nowhere_else(installed_tree):
    """For OpenAI and xAI Responses, Anthropic (signature and redacted thinking), Gemini and OpenRouter (encrypted and
    signed reasoning): a sealed text holding each shape of the key list goes back to its own provider unchanged; the
    same key in the readable summary, a typed text, a tool answer (also under the same field name) or a file is
    stopped, and the step's error then names our check; the text goes to no other provider, model, host or
    conversation, and there, or when it was changed or never received (after a restart), an answer whose sealed text
    looks like a key goes without the provider's own data while its text, tool calls and results go; the same key in a
    typed text, a tool answer, a readable summary or a file is still never sent after that. On the route of the provider
    anthropic, each later answer that is not on the record goes without its data too, and an answer made after that
    stays; for OpenAI only the one answer does. A running tool call keeps its result. Gemini's signature on a tool call or on an answer
    is left out the same way. Over the session's WebSocket (the default of the OpenAI and xAI routes) as over HTTP,
    through the stream client: the sealed text is recorded from the answer's stream, and a withheld request still gets
    the page's two sentences after the client rebuilds the error."""
    _bun_test(installed_tree, "packages/core", CORE_TARGET, CORE_PASSING)


def test_bun_the_page_says_the_message_was_withheld_and_how_to_go_on(installed_tree):
    """Both timelines show the two sentences for our check's refusal, and the plain sentence for a provider's."""
    _bun_test(installed_tree, "packages/session-ui", PAGE_TARGET, PAGE_PASSING)
