"""The stand-in provider declares the model its reference names."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

BOOKS = "http://127.0.0.1:8001"
MOCK = "http://127.0.0.1:9"


def test_mock_named_model_is_declared():
    cfg = S.render(books_url=BOOKS, model="mock/student9b-muse", mock_url=MOCK)
    assert cfg["model"] == "mock/student9b-muse"
    assert cfg["agents"]["erpclaw"]["model"] == "mock/student9b-muse"
    mock = cfg["providers"]["mock"]
    assert mock["package"] == "@opencode/ai/providers/openai-compatible"
    assert mock["settings"] == {"baseURL": f"{MOCK}/v1"}
    assert mock["models"]["student9b-muse"] == {}
    # mock-small stays for the stand-in check.
    assert mock["models"]["mock-small"] == {}
    assert set(mock["models"]) == {"mock-small", "student9b-muse"}
    # No reasoning setting is sent for it.
    assert "settings" not in mock["models"]["student9b-muse"]
    assert "reasoning" not in json.dumps(mock["models"])


def test_mock_small_render_is_as_today():
    cfg = S.render(books_url=BOOKS, model="mock/mock-small", mock_url=MOCK)
    mock = cfg["providers"]["mock"]
    assert mock["package"] == "@opencode/ai/providers/openai-compatible"
    assert mock["settings"] == {"baseURL": f"{MOCK}/v1"}
    assert mock["models"] == {"mock-small": {}}


def test_openrouter_9b_render_is_byte_for_byte_as_today():
    cfg = S.render(books_url=BOOKS, model="openrouter/qwen/qwen3.5-9b")
    assert "mock" not in cfg["providers"]
    assert set(cfg["providers"]) == {"openrouter"}
    assert cfg["providers"]["openrouter"] == {
        "settings": {
            "provider": {"data_collection": "deny", "sort": "latency", "allow_fallbacks": True}
        },
        "models": {
            "qwen/qwen3.5-9b": {"settings": {"reasoning": {"effort": "low"}}},
        },
    }
    # Byte for byte: the full render equals a render built from the
    # pinned shape, with only the shared system text read from disk.
    system = (Path(__file__).resolve().parents[2] / "chatside" / "system.md").read_text(
        encoding="utf-8"
    )
    expected = {
        "$schema": "https://opencode.ai/config.json",
        "model": "openrouter/qwen/qwen3.5-9b",
        "default_agent": "erpclaw",
        "share": "disabled",
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "agents": {
            "erpclaw": {
                "mode": "primary",
                "description": "ERPClaw accounts assistant",
                "system": system,
                "model": "openrouter/qwen/qwen3.5-9b",
                "steps": 20,
                "permissions": [{"action": "books_*", "resource": "*", "effect": "allow"}],
            },
            "title": {"disabled": True},
        },
        "commands": {
            "customers": {"template": "List my customers.", "description": "List customers"},
            "suppliers": {"template": "List my suppliers.", "description": "List suppliers"},
            "items": {"template": "List my items.", "description": "List items"},
            "invoices": {"template": "List my open invoices.", "description": "List open invoices"},
            "owed": {
                "template": "Who owes me money right now?",
                "description": "Show who owes money",
            },
        },
        "mcp": {
            "servers": {
                "books": {
                    "type": "remote",
                    "url": f"{BOOKS}/mcp",
                    "headers": {"Authorization": "Bearer {env:ERPCLAW_BOOKS_TOKEN}"},
                    "oauth": False,
                    "codemode": False,
                    "protocol": "legacy",
                    "timeout": {"startup": 30000, "catalog": 30000, "execution": 660000},
                }
            }
        },
        "providers": {
            "openrouter": {
                "settings": {
                    "provider": {
                        "data_collection": "deny",
                        "sort": "latency",
                        "allow_fallbacks": True,
                    }
                },
                "models": {
                    "qwen/qwen3.5-9b": {"settings": {"reasoning": {"effort": "low"}}},
                },
            }
        },
        "plugins": ["-opencode.browser"],
        "compaction": {"auto": False},
        "warming": False,
    }
    assert json.dumps(cfg, sort_keys=True) == json.dumps(expected, sort_keys=True)
