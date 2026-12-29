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
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests" / "chatside"))

from _opencode_tree import make_tree, remove_tree  # noqa: E402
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
              enabled: list | None = None) -> tuple[dict | None, list]:
    """One question through `serve` with the given model; the idle error and the page's messages."""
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


def test_patch_applies_after_the_other_patches(tmp_path, request):
    dst = tmp_path / "src"
    make_tree(dst, PIN)
    request.addfinalizer(lambda: remove_tree(dst))
    patches = sorted(PATCHES.glob("*.patch"), key=lambda p: p.name)
    assert PATCH in patches
    for one in patches:
        r = subprocess.run(["git", "-C", str(dst), "apply", str(one)], capture_output=True, text=True)
        assert r.returncode == 0, f"{one.name}: {r.stderr.strip()[-2000:]}"
