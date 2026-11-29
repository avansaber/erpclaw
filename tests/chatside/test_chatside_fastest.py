"""The OpenRouter routes prefer the fastest compliant providers.

The answer to a Qwen 9B diagnosis
(providers most likely stalled, no tokens for about 190 s):
the OpenRouter routes keep ``data_collection: deny`` and add the
documented provider preference for the fastest compliant providers,
with fallbacks on and no named provider list. Field names from
OpenRouter's provider-routing documentation
(https://openrouter.ai/docs/features/provider-routing): the ``provider``
object's ``sort`` ("price" | "throughput" | "latency"), here
"latency" (lowest time to first token first), and ``allow_fallbacks``
true. The pinned opencode passes this provider object into the request
body (openrouter.ts SharedOptions and sharedOptions), so the smoke
step's recorded body carries the new options next to ``data_collection``.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import mock_model as mock_model_mod  # noqa: E402
from chatside import settings as S  # noqa: E402

CUSTOMER = REPO / "chatside" / "customer-opencode.json"

WANT = {
    "data_collection": "deny",
    "sort": "latency",
    "allow_fallbacks": True,
}

# OpenRouter provider fields that name providers (order, only, ignore):
# They stay forbidden (no named provider list).
NAMED_LIST_FIELDS = ("order", "only", "ignore")

BOOKS_URL = "http://127.0.0.1:8001"


def _rendered(model):
    return S.render(books_url=BOOKS_URL, model=model)


def _rendered_provider(model):
    return _rendered(model)["providers"]["openrouter"]["settings"]["provider"]


def _customer_provider():
    cfg = json.loads(CUSTOMER.read_text(encoding="utf-8"))
    return cfg["providers"]["openrouter"]["settings"]["provider"]


def test_render_9b_prefers_fastest_with_fallbacks():
    assert _rendered_provider("openrouter/qwen/qwen3.5-9b") == WANT


def test_render_27b_prefers_fastest_with_fallbacks():
    assert _rendered_provider("openrouter/qwen/qwen3.5-27b") == WANT


def test_customer_prefers_fastest_with_fallbacks():
    assert _customer_provider() == WANT


def test_no_named_provider_list():
    for provider in (
        _rendered_provider("openrouter/qwen/qwen3.5-9b"),
        _rendered_provider("openrouter/qwen/qwen3.5-27b"),
        _customer_provider(),
    ):
        for field in NAMED_LIST_FIELDS:
            assert field not in provider, field
        assert provider["data_collection"] == "deny"


def _resolve_chat_binary():
    raw = os.environ.get("ERPCLAW_CHAT_PATH")
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        pytest.skip(f"ERPCLAW_CHAT_PATH is not a file: {raw}")
    pytest.skip("ERPCLAW_CHAT_PATH is not set: runtime proof needs the built chat program")


def test_openrouter_body_carries_fastest_with_fallbacks(tmp_path):
    """One request through provider openrouter carries deny, sort, fallbacks.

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
            books_token="dummy-token-for-t493-test",
            books_today="2026-11-19",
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
        assert provider.get("sort") == "latency", f"sort is {provider.get('sort')!r}"
        assert provider.get("allow_fallbacks") is True, f"allow_fallbacks is {provider.get('allow_fallbacks')!r}"
        for field in NAMED_LIST_FIELDS:
            assert field not in provider, field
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
