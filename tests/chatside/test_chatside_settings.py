import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

REPO = Path(__file__).resolve().parents[2]


def _all_effects(node):
    if isinstance(node, dict):
        if "effect" in node:
            yield node["effect"]
        for v in node.values():
            yield from _all_effects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_effects(v)


def test_render_claude_deny_all_and_books_only(monkeypatch):
    monkeypatch.setenv("ERPCLAW_FAKE_TEST_KEY", "fake key placeholder one for test")
    monkeypatch.setenv("ERPCLAW_FAKE_TEST_TOKEN", "fake token placeholder two for test")
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="anthropic/claude-sonnet-5-5#high",
    )
    assert cfg["$schema"] == "https://opencode.ai/config.json"
    assert cfg["model"] == "anthropic/claude-sonnet-5-5#high"
    assert cfg["default_agent"] == "erpclaw"
    assert cfg["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
    erp = cfg["agents"]["erpclaw"]
    assert erp["mode"] == "primary"
    assert erp["model"] == "anthropic/claude-sonnet-5-5#high"
    assert erp["permissions"] == [{"action": "books_*", "resource": "*", "effect": "allow"}]
    assert erp["description"].strip() != ""
    assert "\n" not in erp["description"]
    assert cfg["agents"]["title"] == {"disabled": True}
    assert "ask" not in list(_all_effects(cfg))
    books = cfg["mcp"]["servers"]["books"]
    assert books["type"] == "remote"
    assert books["url"] == "http://127.0.0.1:8001/mcp"
    assert books["protocol"] == "legacy"
    assert books["codemode"] is False
    assert books["oauth"] is False
    assert books["headers"] == {"Authorization": "Bearer {env:ERPCLAW_BOOKS_TOKEN}"}
    assert books["timeout"] == {"startup": 30000, "catalog": 30000, "execution": 660000}
    assert cfg["providers"]["openrouter"]["models"]["qwen/qwen3.5-9b"]["settings"] == {
        "reasoning": {"effort": "low"}
    }
    assert cfg["compaction"] == {"auto": False}
    assert cfg["warming"] is False
    text = json.dumps(cfg)
    for key, value in os.environ.items():
        if (key.endswith("_KEY") or key.endswith("_TOKEN")) and value:
            assert value not in text


def test_render_custom_token_env_and_timeout():
    cfg = S.render(
        books_url="http://127.0.0.1:8001/",
        model="openrouter/qwen/qwen3.5-9b",
        token_env="MY_BOOKS_TOKEN",
        link_timeout_ms=12345,
    )
    books = cfg["mcp"]["servers"]["books"]
    assert books["url"] == "http://127.0.0.1:8001/mcp"
    assert books["headers"] == {"Authorization": "Bearer {env:MY_BOOKS_TOKEN}"}
    assert books["timeout"]["execution"] == 12345
    assert cfg["model"] == "openrouter/qwen/qwen3.5-9b"
    assert cfg["agents"]["erpclaw"]["model"] == "openrouter/qwen/qwen3.5-9b"


def test_render_mock_provider():
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="mock/mock-small",
        mock_url="http://127.0.0.1:9",
    )
    mock = cfg["providers"]["mock"]
    assert mock["package"] == "@opencode/ai/providers/openai-compatible"
    assert mock["settings"]["baseURL"] == "http://127.0.0.1:9/v1"
    assert mock["models"] == {"mock-small": {}}
    cfg2 = S.render(
        books_url="http://127.0.0.1:8001",
        model="mock/mock-small",
    )
    assert "mock" not in cfg2["providers"]
    cfg3 = S.render(
        books_url="http://127.0.0.1:8001",
        model="anthropic/claude-sonnet-5-5#high",
    )
    assert "mock" not in cfg3["providers"]


def test_system_equals_file_byte_for_byte():
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="anthropic/claude-sonnet-5-5#high",
    )
    raw = (REPO / "chatside" / "system.md").read_bytes()
    assert cfg["agents"]["erpclaw"]["system"].encode("utf-8") == raw


def test_trial_env_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test openrouter placeholder value")
    monkeypatch.setenv("OPENCODE_CONFIG", "/tmp/should-not-leak")
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", "{}")
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", "/tmp/should-not-leak")
    monkeypatch.setenv("OPENCODE_DB", "/tmp/should-not-leak.db")
    monkeypatch.setenv("OPENCODE_PASSWORD", "pw-should-not-leak")
    trial = str(tmp_path / "trial")
    env = S.trial_env(trial)
    keys = ["XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"]
    vals = [env[k] for k in keys]
    assert len(set(vals)) == 4
    for v in vals:
        assert v.startswith(trial + os.sep)
        assert os.path.isdir(v)
    assert os.path.isdir(os.path.join(trial, "work"))
    assert env["PATH"] == os.environ["PATH"]
    assert env["OPENCODE_DISABLE_MODELS_FETCH"] == "1"
    assert "OPENROUTER_API_KEY" not in env
    for gone in (
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_CONFIG_DIR",
        "OPENCODE_CONFIG_PROJECT_DISABLE",
        "OPENCODE_MODELS_PATH",
        "OPENCODE_MODELS_URL",
        "OPENCODE_DB",
        "OPENCODE_PASSWORD",
        "OPENCODE_SERVER_PASSWORD",
    ):
        assert gone not in env
    env2 = S.trial_env(str(tmp_path / "trial2"), keep_keys=("OPENROUTER_API_KEY",))
    assert env2["OPENROUTER_API_KEY"] == "test openrouter placeholder value"
    assert "OPENCODE_CONFIG" not in env2


def test_trial_env_needs_absolute_path(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        S.trial_env("relative/trial")
