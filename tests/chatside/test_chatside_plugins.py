import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S


def _all_effects(node):
    if isinstance(node, dict):
        if "effect" in node:
            yield node["effect"]
        for v in node.values():
            yield from _all_effects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_effects(v)


def test_render_claude_plugins_disabled_browser():
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="anthropic/claude-sonnet-5-5#high",
    )
    assert cfg["plugins"] == ["-opencode.browser"]


def test_render_small_model_plugins_disabled_browser():
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="openrouter/qwen/qwen3.5-9b",
    )
    assert cfg["plugins"] == ["-opencode.browser"]


def test_render_stand_in_plugins_disabled_browser():
    cfg = S.render(
        books_url="http://127.0.0.1:8001",
        model="mock/mock-small",
        mock_url="http://127.0.0.1:9",
    )
    assert cfg["plugins"] == ["-opencode.browser"]


def test_render_rest_unchanged_without_plugins():
    for kwargs in (
        {"model": "anthropic/claude-sonnet-5-5#high"},
        {"model": "openrouter/qwen/qwen3.5-9b"},
        {"model": "mock/mock-small", "mock_url": "http://127.0.0.1:9"},
    ):
        cfg = S.render(books_url="http://127.0.0.1:8001", **kwargs)
        rest = {k: v for k, v in cfg.items() if k != "plugins"}
        assert "plugins" not in rest
        assert rest["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
        erp = rest["agents"]["erpclaw"]
        assert erp["permissions"] == [{"action": "books_*", "resource": "*", "effect": "allow"}]
        assert erp["model"] == kwargs["model"]
        assert rest["agents"]["title"] == {"disabled": True}
        assert "ask" not in list(_all_effects(rest))
