"""The qwen27b settings: the 27B model of the provider
openrouter with reasoning effort low, and the same system text and tools
as the other routes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

REPO = Path(__file__).resolve().parents[2]
QWEN27B = "openrouter/qwen/qwen3.5-27b"


def test_openrouter_models_name_27b_with_effort_low():
    cfg = S.render(books_url="http://127.0.0.1:9", model=QWEN27B)
    models = cfg["providers"]["openrouter"]["models"]
    assert models["qwen/qwen3.5-27b"]["settings"] == {
        "reasoning": {"effort": "low"}}
    # The 9B entry is unchanged.
    assert models["qwen/qwen3.5-9b"]["settings"] == {
        "reasoning": {"effort": "low"}}


def test_other_renders_name_no_27b_entry():
    # Renders for other models keep their shape, so the customer
    # file still matches them.
    for model in ("openrouter/qwen/qwen3.5-9b",
                  "anthropic/claude-sonnet-5-5#high",
                  S.haiku_model()):
        cfg = S.render(books_url="http://127.0.0.1:9", model=model)
        models = cfg["providers"]["openrouter"]["models"]
        assert "qwen/qwen3.5-27b" not in models
        assert models["qwen/qwen3.5-9b"]["settings"] == {
            "reasoning": {"effort": "low"}}


def _without_model_and_efforts(cfg):
    # The settings without the model reference and without the
    # per-model reasoning efforts: the two things that may differ
    # between routes.
    rest = dict(cfg)
    rest.pop("model")
    agents = dict(rest["agents"])
    erpclaw = dict(agents["erpclaw"])
    erpclaw.pop("model")
    agents["erpclaw"] = erpclaw
    rest["agents"] = agents
    providers = {name: dict(entry)
                 for name, entry in rest["providers"].items()}
    for entry in providers.values():
        entry.pop("models", None)
    # The 1-hour cache entry is on the anthropic routes only.
    providers.pop("anthropic", None)
    rest["providers"] = providers
    return rest


def test_qwen27b_settings_match_the_other_routes():
    books_url = "http://127.0.0.1:8001"
    qwen27b = S.render(books_url=books_url, model=QWEN27B)
    qwen = S.render(books_url=books_url, model="openrouter/qwen/qwen3.5-9b")
    sonnet = S.render(books_url=books_url,
                      model="anthropic/claude-sonnet-5-5#high")
    haiku = S.render(books_url=books_url, model=S.haiku_model())
    assert qwen27b["model"] == QWEN27B
    assert qwen27b["agents"]["erpclaw"]["model"] == QWEN27B
    assert _without_model_and_efforts(qwen27b) == \
        _without_model_and_efforts(qwen)
    assert _without_model_and_efforts(qwen27b) == \
        _without_model_and_efforts(sonnet)
    assert _without_model_and_efforts(qwen27b) == \
        _without_model_and_efforts(haiku)
    raw = (REPO / "chatside" / "system.md").read_bytes()
    assert qwen27b["agents"]["erpclaw"]["system"].encode("utf-8") == raw
    assert qwen27b["permissions"] == [{"action": "*", "resource": "*",
                                       "effect": "deny"}]
    assert qwen27b["agents"]["erpclaw"]["permissions"] == [
        {"action": "books_*", "resource": "*", "effect": "allow"}]
    assert qwen27b["agents"]["title"] == {"disabled": True}
