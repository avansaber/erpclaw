import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CUSTOMER = REPO / "chatside" / "customer-opencode.json"
INSTALL = REPO / "chatside" / "INSTALL.md"
SYSTEM = REPO / "chatside" / "system.md"

EXPECTED_TOP_KEYS = {
    "$schema",
    "model",
    "default_agent",
    "enabled_providers",
    "share",
    "permissions",
    "agents",
    "commands",
    "mcp",
    "providers",
    "plugins",
    "compaction",
    "warming",
}

EXPECTED_COMMANDS = {
    "customers": ("List my customers.", "List customers"),
    "suppliers": ("List my suppliers.", "List suppliers"),
    "items": ("List my items.", "List items"),
    "invoices": ("List my open invoices.", "List open invoices"),
    "owed": ("Who owes me money right now?", "Show who owes money"),
}

def _load():
    return json.loads(CUSTOMER.read_text(encoding="utf-8"))


def _all_effects(node):
    if isinstance(node, dict):
        if "effect" in node:
            yield node["effect"]
        for v in node.values():
            yield from _all_effects(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_effects(v)


def test_customer_parses_top_keys_url_and_header():
    cfg = _load()
    assert set(cfg.keys()) == EXPECTED_TOP_KEYS
    assert len(cfg.keys()) == 13
    assert cfg["enabled_providers"] == ["anthropic"]
    books = cfg["mcp"]["servers"]["books"]
    assert books["url"].startswith("https://")
    assert books["headers"] == {
        "Authorization": "Bearer {env:ERPCLAW_BOOKS_TOKEN}"
    }


def test_customer_commands_and_system_byte_for_byte():
    cfg = _load()
    assert set(cfg["commands"].keys()) == set(EXPECTED_COMMANDS.keys())
    for name, (template, description) in EXPECTED_COMMANDS.items():
        entry = cfg["commands"][name]
        assert entry["template"] == template
        assert entry["description"] == description
    system = cfg["agents"]["erpclaw"]["system"]
    assert system.encode("utf-8") == SYSTEM.read_bytes()


def test_customer_no_ask_and_no_secrets(monkeypatch):
    monkeypatch.setenv(
        "ERPCLAW_FAKE_CUSTOMER_KEY", "fake customer key value one for test"
    )
    monkeypatch.setenv(
        "ERPCLAW_FAKE_CUSTOMER_TOKEN", "fake customer token value two for test"
    )
    cfg = _load()
    assert "ask" not in list(_all_effects(cfg))
    text = CUSTOMER.read_text(encoding="utf-8")
    for key, value in os.environ.items():
        if (key.endswith("_KEY") or key.endswith("_TOKEN")) and value:
            assert value not in text


def test_install_lines_and_names():
    text = INSTALL.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 30
    for needle in (
        "erpclaw",
        "ERPCLAW_BOOKS_TOKEN",
        "linux-x64",
        "darwin-arm64",
        "windows-x64",
    ):
        assert needle in text
