"""A model name that the build does not know.

The chat program knows the model names of its own table (the model list is
never fetched from the network). A name that is not in it, under a provider
that the build knows, ends the turn with one line that names the model and
says where to add it, and nothing is sent. An entry for that name under the
provider in the settings file is enough: the turn then goes to that provider
with that name, through the same consent check as any model. Every live check
runs the real built program with loopback stand-ins only, and the model names
are made up.
"""
from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import bun_environment, make_tree, passed_test_names, remove_tree  # noqa: E402
from test_no_fallback import (  # noqa: E402,F401
    _clean_flag,
    _http,
    _idle_error,
    _Recorder,
    _resolve_chat_binary,
    _settings,
)

PATCHES = REPO / "chatside" / "patches"
PATCH = PATCHES / "44-erpclaw-unknown-model-name.patch"
PAGE_PATCH = PATCHES / "46-erpclaw-model-not-in-list.patch"
README = PATCHES / "README.md"
PIN = (REPO / "chatside" / "PIN").read_text(encoding="utf-8").strip()

NEW_CLAUDE = "claude-made-up-9"
NEW_OPENAI = "gpt-made-up-9"


def unknown_line(provider: str, model: str) -> str:
    return (
        f"This build does not know the model {provider}/{model}. "
        "If the name is right, add it to your settings: see step 7 of the README."
    )


def _one_turn(tmp_path, provider: str, model: str, providers: dict,
              enabled: list | None = None, page: bool = False) -> tuple[dict | None, list]:
    """One question through `serve` with the given model; the idle error and the page's messages. With `page`, the
    question goes as the chat page sends it when its model list does not hold the model: it first sets the model of
    the settings on the conversation, then sends."""
    from tests.support import chatdrive

    books_base = __import__("tests.books_standin", fromlist=["url"]).url()
    chat_path = _resolve_chat_binary()
    cfg = _settings(books_base=books_base, model=f"{provider}/{model}", providers=providers, title_on=False)
    if enabled is not None:
        cfg["enabled_providers"] = enabled
    chat = chatdrive.Chat(
        chat_path=chat_path,
        books_url=books_base,
        books_token="made-up-books-token-" + secrets.token_hex(8),
        books_today="2026-11-22",
        trial_dir=str(tmp_path / "trial"),
        settings=cfg,
        keep_keys=(),
    )
    chat.start()
    try:
        status, raw = _http(chat._base_url, chat._password, "POST", "/api/session",
                            {"agent": "erpclaw", "location": {"directory": chat._work_dir}})
        assert status == 200, raw[:300]
        sid = json.loads(raw)["data"]["id"]
        if page:
            status, raw = _http(chat._base_url, chat._password, "POST", f"/api/session/{sid}/model",
                                {"model": {"providerID": provider, "id": model}})
            assert status in (200, 204), raw[:300]
        status, raw = _http(chat._base_url, chat._password, "POST", f"/api/session/{sid}/prompt",
                            {"text": "Who owes me money?"})
        assert status == 200, raw[:300]
        assert chat.wait_idle(sid, 120)
        return _idle_error(chat, sid), chat.raw_messages(sid)
    finally:
        chat.stop()


def _close(*recorders: _Recorder) -> None:
    for rec in recorders:
        rec.shutdown()
        rec.server_close()


def test_live_a_newer_claude_name_without_an_entry_sends_nothing_and_names_it(tmp_path, _clean_flag):
    rec = _Recorder()
    try:
        error, messages = _one_turn(tmp_path, "anthropic", NEW_CLAUDE,
                                    {"anthropic": {"settings": {"baseURL": rec.url + "/v1"}}})
        assert isinstance(error, dict), messages[-3:]
        assert error.get("type") == "erpclaw.unknown-model", error
        assert error.get("message") == unknown_line("anthropic", NEW_CLAUDE), error
        assert rec.count() == 0, rec.requests
    finally:
        _close(rec)


def test_live_a_newer_claude_name_with_an_entry_goes_to_its_provider(tmp_path, _clean_flag):
    rec = _Recorder(status=401, body=json.dumps(
        {"type": "error", "error": {"type": "authentication_error", "message": "made-up refusal"}}).encode())
    try:
        error, messages = _one_turn(tmp_path, "anthropic", NEW_CLAUDE, {
            "anthropic": {"settings": {"baseURL": rec.url + "/v1"}, "models": {NEW_CLAUDE: {}}}})
        assert rec.count() >= 1, ("the provider saw no request", error)
        named = [model for model in rec.models() if model is not None]
        assert named and set(named) == {NEW_CLAUDE}, rec.requests
        assert isinstance(error, dict) and error.get("type") != "erpclaw.unknown-model", error
    finally:
        _close(rec)


def test_live_a_newer_openai_name_with_an_entry_goes_to_its_provider(tmp_path, _clean_flag):
    rec = _Recorder(status=401, body=json.dumps(
        {"error": {"type": "invalid_request_error", "message": "made-up refusal"}}).encode())
    try:
        error, messages = _one_turn(tmp_path, "openai", NEW_OPENAI, {
            "openai": {"settings": {"baseURL": rec.url + "/v1"}, "models": {NEW_OPENAI: {}}}})
        assert rec.count() >= 1, ("the provider saw no request", error)
        named = [model for model in rec.models() if model is not None]
        assert named and set(named) == {NEW_OPENAI}, rec.requests
        assert isinstance(error, dict) and error.get("type") != "erpclaw.unknown-model", error
    finally:
        _close(rec)


def test_live_a_newer_openai_name_without_an_entry_sends_nothing_and_names_it(tmp_path, _clean_flag):
    rec = _Recorder()
    try:
        error, messages = _one_turn(tmp_path, "openai", NEW_OPENAI,
                                    {"openai": {"settings": {"baseURL": rec.url + "/v1"}}})
        assert isinstance(error, dict), messages[-3:]
        assert error.get("type") == "erpclaw.unknown-model", error
        assert error.get("message") == unknown_line("openai", NEW_OPENAI), error
        assert rec.count() == 0, rec.requests
    finally:
        _close(rec)


def test_live_the_page_sends_a_name_it_does_not_list_and_gets_the_line_in_the_conversation(tmp_path, _clean_flag):
    """The chat page's model list lacks a name that this build does not know, so the page sends the name of the
    settings on its own route: the chat server takes it for the conversation and ends the turn with its line there,
    and nothing goes to the provider."""
    rec = _Recorder()
    try:
        error, messages = _one_turn(tmp_path, "openai", NEW_OPENAI,
                                    {"openai": {"settings": {"baseURL": rec.url + "/v1"}}}, page=True)
        assert isinstance(error, dict), messages[-3:]
        assert error.get("type") == "erpclaw.unknown-model", error
        assert error.get("message") == unknown_line("openai", NEW_OPENAI), error
        assert rec.count() == 0, rec.requests
    finally:
        _close(rec)


KNOWN_OPENAI = "gpt-5.4-mini"


def cannot_be_used_line(provider: str, model: str) -> str:
    return (
        f"The model in your settings, {provider}/{model}, cannot be used. "
        "Check its name, its provider and its key."
    )


def test_live_a_known_model_whose_provider_is_off_keeps_the_cannot_be_used_line(tmp_path, _clean_flag):
    """A model of the build's table under a provider that the settings leave off is not an unknown name: the turn
    ends with the line that it cannot be used, and nothing is sent to either provider."""
    rec_openai = _Recorder()
    rec_anthropic = _Recorder()
    try:
        error, messages = _one_turn(tmp_path, "openai", KNOWN_OPENAI, {
            "openai": {"settings": {"baseURL": rec_openai.url + "/v1"}},
            "anthropic": {"settings": {"baseURL": rec_anthropic.url + "/v1"}},
        }, enabled=["anthropic"])
        assert isinstance(error, dict), messages[-3:]
        assert error.get("type") == "provider.unavailable", error
        assert error.get("message") == cannot_be_used_line("openai", KNOWN_OPENAI), error
        assert rec_openai.count() == 0, rec_openai.requests
        assert rec_anthropic.count() == 0, rec_anthropic.requests
    finally:
        _close(rec_openai, rec_anthropic)


def test_patch_names_the_model_and_readme_names_the_patch():
    text = PATCH.read_text(encoding="utf-8")
    assert "This build does not know the model ${this.providerID}/${this.modelID}. " \
           "If the name is right, add it to your settings: see step 7 of the README." in text
    assert PATCH.name in README.read_text(encoding="utf-8")


def test_the_page_patch_sends_the_name_of_the_settings_and_readme_names_it():
    """The page sends the model of the settings only when its loaded list holds no model to select; while the list
    loads it waits, and with no model in the settings nothing goes, as before."""
    files = [line.split(" b/", 1)[1] for line in PAGE_PATCH.read_text(encoding="utf-8").splitlines()
             if line.startswith("diff --git ")]
    assert files == [
        "packages/app/src/composer/adapter.ts",
        "packages/app/src/composer/submit.test.ts",
        "packages/app/src/composer/submit.ts",
    ], files
    text = PAGE_PATCH.read_text(encoding="utf-8")
    for words in (
        "+    : controls.model.loading",
        "+      : controls.agents.available.find((item) => item.name === agent)?.model",
        "+  if (!named || !agent) return",
        "+    variant: model ? controls.model.selection.variant.current() : undefined,",
    ):
        assert words in text, words
    readme = README.read_text(encoding="utf-8")
    line = next(one for one in readme.splitlines() if one.startswith(f"- {PAGE_PATCH.name}:"))
    for words in (
        "When the chat page's model list has loaded and holds no model to select",
        "the page sends the model that the settings name",
        "This build does not know the model",
        'With no model in the settings, the page says "Choose an agent and model before sending a prompt" as before',
    ):
        assert words in line, words


PAGE_CASES = (
    "a model on the list goes as before",
    "a model the list does not hold goes by the name of the settings, with no variant",
    "while the list loads, nothing goes yet",
    "with no model in the settings, the page asks for one as before and sends nothing",
)


def _bun() -> str:
    found = Path.home() / ".bun" / "bin" / "bun"
    if found.is_file():
        return str(found)
    which = shutil.which("bun")
    if which:
        return which
    pytest.skip("bun is missing")


def test_bun_the_page_sends_the_name_of_the_settings_when_its_list_does_not_hold_it(tmp_path, request):
    """The chat page's own submit code, in the source with all patches: a model on the list goes as before; a model of
    the settings that the loaded list does not hold goes by its name, with no variant; while the list loads nothing
    goes; with no model in the settings the page asks for one and sends nothing."""
    bun = _bun()
    tree = make_tree(tmp_path / "src", PIN, sorted(PATCHES.glob("*.patch"), key=lambda p: p.name))
    request.addfinalizer(lambda: remove_tree(tree))
    env = bun_environment({"PATH": str(Path(bun).parent) + ":/usr/bin:/bin"})
    done = subprocess.run([bun, "install", "--frozen-lockfile"], cwd=tree, env=env,
                          capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        pytest.skip(f"the source's packages could not be installed: {done.stderr[-500:]}")
    report = tmp_path / "page.xml"
    done = subprocess.run([bun, "test", "--conditions=solid", "--isolate", "--preload", "../ui/test/solid-jsx.ts",
                           "--preload", "./happydom.ts", "src/composer/submit.test.ts",
                           "-t", "a model of the settings that the list does not hold", "--reporter=junit",
                           f"--reporter-outfile={report}"],
                          cwd=tree / "packages" / "app", env=env, capture_output=True, text=True, timeout=600)
    out = (done.stdout or "") + "\n" + (done.stderr or "")
    assert done.returncode == 0, out[-3000:]
    assert sorted(passed_test_names(report)) == sorted(PAGE_CASES), out[-3000:]


def test_patch_applies_after_the_other_patches(tmp_path, request):
    dst = tmp_path / "src"
    make_tree(dst, PIN)
    request.addfinalizer(lambda: remove_tree(dst))
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches and PAGE_PATCH in patches
    for one in patches:
        r = subprocess.run(["git", "-C", str(dst), "apply", str(one)], capture_output=True, text=True)
        assert r.returncode == 0, f"{one.name}: {r.stderr.strip()[-2000:]}"
