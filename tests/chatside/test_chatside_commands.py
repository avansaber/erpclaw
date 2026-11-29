import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

BOOKS_URL = "http://127.0.0.1:8001"

MODEL_KWARGS = (
    {"model": "anthropic/claude-sonnet-5-5#high"},
    {"model": "openrouter/qwen/qwen3.5-9b"},
    {"model": "mock/mock-small", "mock_url": "http://127.0.0.1:9"},
)

EXPECTED = {
    "customers": {"template": "List my customers.", "description": "List customers"},
    "suppliers": {"template": "List my suppliers.", "description": "List suppliers"},
    "items": {"template": "List my items.", "description": "List items"},
    "invoices": {"template": "List my open invoices.", "description": "List open invoices"},
    "owed": {"template": "Who owes me money right now?", "description": "Show who owes money"},
}


def _renders():
    for kwargs in MODEL_KWARGS:
        yield kwargs, S.render(books_url=BOOKS_URL, **kwargs)


def test_commands_present_for_each_model_with_exact_texts():
    for kwargs, cfg in _renders():
        assert set(cfg["commands"]) == set(EXPECTED), kwargs
        for name, want in EXPECTED.items():
            entry = cfg["commands"][name]
            assert set(entry) == {"template", "description"}, (kwargs, name)
            assert entry["template"] == want["template"], (kwargs, name)
            assert entry["description"] == want["description"], (kwargs, name)


def test_commands_are_top_level_not_nested():
    for kwargs, cfg in _renders():
        assert "commands" not in cfg["agents"], kwargs
        assert "commands" not in cfg["agents"]["erpclaw"], kwargs


def test_templates_have_no_interpolation_and_no_session_keys():
    for kwargs, cfg in _renders():
        for name, entry in cfg["commands"].items():
            assert "$" not in entry["template"], (kwargs, name)
            assert "!`" not in entry["template"], (kwargs, name)
            for key in ("agent", "model", "subagent"):
                assert key not in entry, (kwargs, name, key)


def test_commands_survive_json_round_trip():
    for kwargs, cfg in _renders():
        back = json.loads(json.dumps(cfg))
        assert back["commands"] == cfg["commands"], kwargs
        assert back["commands"] == EXPECTED, kwargs


def test_rest_of_render_unchanged(monkeypatch):
    monkeypatch.setenv("ERPCLAW_FAKE_TEST_KEY", "fake key placeholder one for test")
    monkeypatch.setenv("ERPCLAW_FAKE_TEST_TOKEN", "fake token placeholder two for test")
    for kwargs, cfg in _renders():
        assert cfg["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}], kwargs
        erp = cfg["agents"]["erpclaw"]
        assert erp["permissions"] == [{"action": "books_*", "resource": "*", "effect": "allow"}], kwargs
        books = cfg["mcp"]["servers"]["books"]
        assert books["protocol"] == "legacy", kwargs
        text = json.dumps(cfg)
        for key, value in os.environ.items():
            if (key.endswith("_KEY") or key.endswith("_TOKEN")) and value:
                assert value not in text, (kwargs, key)
