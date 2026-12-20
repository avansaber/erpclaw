"""Named choices render one model and keep only that choice's model key."""
import secrets
from urllib.parse import urlsplit

from chatside import settings as S


def _named_route(tmp_path, monkeypatch, name, provider, model_id, standard, key):
    """Test 1 exercises the route file, renderer and child environment together."""
    entry = S.route_entry(name)
    assert entry is not None, f"missing route: {name}"
    assert entry["display"]
    assert entry["model"] == f"{provider}/{model_id}"
    assert entry["standard"] == standard
    assert entry["key"] == key
    assert entry["variant"] is None
    assert S.route_model_obj(entry) == {"providerID": provider, "id": model_id}

    model = S.route_model(entry)
    config = S.render(books_url="http://127.0.0.1:9", model=model)
    assert config["model"] == config["agents"]["erpclaw"]["model"] == model
    assert config["enabled_providers"] == [provider]
    providers = config["providers"]
    block = providers[provider]
    assert set(block["models"]) == {model_id}

    keys = {"OPENAI_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY", "GEMINI_API_KEY",
            "XAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_KEY"}
    for name in keys:
        monkeypatch.setenv(name, secrets.token_hex(16))
    env = S.trial_env(str(tmp_path), (entry["key"],) if key else ())
    assert keys.intersection(env) == ({key} if key else set())
    return block, entry


def test_openai_route(tmp_path, monkeypatch):
    block, _ = _named_route(tmp_path, monkeypatch, "openai", "openai", "gpt-5.4-mini",
                            "openai-responses", "OPENAI_API_KEY")
    assert block == {"models": {"gpt-5.4-mini": {}}}  # Inherit the native adapter.


def test_gemini_route(tmp_path, monkeypatch):
    block, _ = _named_route(tmp_path, monkeypatch, "gemini", "google", "gemini-3.5-flash",
                            "google", "GOOGLE_GENERATIVE_AI_API_KEY")
    assert block == {"models": {"gemini-3.5-flash": {}}}


def test_grok_route(tmp_path, monkeypatch):
    block, _ = _named_route(tmp_path, monkeypatch, "grok", "xai", "grok-4.3",
                            "openai-responses", "XAI_API_KEY")
    assert block == {"models": {"grok-4.3": {}}}


def test_local_ollama_route(tmp_path, monkeypatch):
    block, entry = _named_route(tmp_path, monkeypatch, "ollama-local", "ollama-local",
                                "gpt-oss:20b", "openai-compatible", None)
    address = urlsplit(entry["base_url"])
    assert (address.scheme, address.hostname, address.port, address.path) == (
        "http", "127.0.0.1", 11434, "/v1")
    assert block["package"] == "@opencode/ai/providers/openai-compatible"
    assert block["settings"] == {"baseURL": entry["base_url"]}
    assert block["models"]["gpt-oss:20b"] == {"package": block["package"]}
    assert "headers" not in block
