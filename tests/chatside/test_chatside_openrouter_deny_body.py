"""The deny check: the OpenRouter body denies data collection.

The provider entry sets ``data_collection: deny`` on the OpenRouter provider in both
settings files, but its test checks files only. This test points the
``openrouter`` provider at the stand-in and reads the request body: it must
carry the provider setting ``data_collection`` = ``deny``.

This is a guard, not a fault test: it passes on the main build already.
"""

import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402


def _resolve_chat_binary():
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def test_openrouter_body_carries_deny(tmp_path):
    """One request through provider openrouter carries data_collection deny.

    Needs ERPCLAW_CHAT_PATH (the built chat program under test).
    """
    from tests.support import chatdrive

    chat_path = _resolve_chat_binary()
    trial_dir = str(tmp_path / "trial")
    server, mock_url = mock_model_mod.start([{"text": "done"}])
    chat = None
    try:
        cfg = S.render(books_url=__import__("tests.books_standin", fromlist=["url"]).url(), model="openrouter/qwen/qwen3.5-9b", mock_url=None)
        cfg["providers"]["openrouter"]["settings"]["baseURL"] = mock_url + "/v1"
        chat = chatdrive.Chat(
            chat_path=chat_path,
            books_url=__import__("tests.books_standin", fromlist=["url"]).url(),
            books_token="dummy-token-for-t451-test",
            books_today="2026-11-15",
            trial_dir=trial_dir,
            settings=cfg,
            keep_keys=(),
        )
        chat.start()
        sid = chat.session("owner", {"providerID": "openrouter", "id": "qwen/qwen3.5-9b"})
        chat.prompt(sid, "Hello.")
        try:
            chat.wait_idle(sid, 60)
        except Exception:
            pass
        time.sleep(1)
        bodies = list(server.requests)
        assert bodies, "the stand-in recorded no request"
        body = next((b for b in bodies if b.get("model") == "qwen/qwen3.5-9b"), bodies[0])
        provider = body.get("provider")
        assert isinstance(provider, dict), f"the body carries no provider object: {sorted(body)}"
        assert provider.get("data_collection") == "deny", f"data_collection is {provider.get('data_collection')!r}"
    finally:
        try:
            if chat is not None:
                chat.stop()
        except Exception:
            pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
