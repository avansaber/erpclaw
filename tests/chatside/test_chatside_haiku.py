"""The haiku settings: the Haiku model of the provider anthropic,
with the same system text and tools as the other routes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import settings as S

REPO = Path(__file__).resolve().parents[2]
HAIKU = "anthropic/claude-haiku-5-5#high"


def test_haiku_reference_names_anthropic_without_variant():
    assert S.HAIKU_MODEL_ID == "claude-haiku-5-5"
    assert S.HAIKU_VARIANT is None
    assert S.haiku_model() == HAIKU
    assert S.haiku_model().split("/")[0] == "anthropic"
    assert S.haiku_model_obj() == {"providerID": "anthropic",
                                   "id": "claude-haiku-5-5",
                                   "variant": "high"}


def test_haiku_variant_flips_in_one_setting(monkeypatch):
    monkeypatch.setattr(S, "HAIKU_VARIANT", "low")
    assert S.haiku_model() == "anthropic/claude-haiku-5-5#low"
    assert S.haiku_model_obj() == {"providerID": "anthropic",
                                   "id": "claude-haiku-5-5",
                                   "variant": "low"}
    monkeypatch.setattr(S, "HAIKU_VARIANT", "")
    assert S.haiku_model() == "anthropic/claude-haiku-5-5"
    assert S.haiku_model_obj() == {"providerID": "anthropic",
                                   "id": "claude-haiku-5-5"}


def _without_model(cfg):
    rest = dict(cfg)
    rest.pop("model")
    agents = dict(rest["agents"])
    erpclaw = dict(agents["erpclaw"])
    erpclaw.pop("model")
    agents["erpclaw"] = erpclaw
    rest["agents"] = agents
    # The 1-hour cache entry is on the anthropic routes only.
    providers = dict(rest["providers"])
    providers.pop("anthropic", None)
    rest["providers"] = providers
    return rest


def test_haiku_settings_match_the_other_routes():
    books_url = "http://127.0.0.1:8001"
    haiku = S.render(books_url=books_url, model=S.haiku_model())
    sonnet = S.render(books_url=books_url,
                      model="anthropic/claude-sonnet-5-5#high")
    qwen = S.render(books_url=books_url,
                    model="openrouter/qwen/qwen3.5-9b")
    assert haiku["model"] == HAIKU
    assert haiku["agents"]["erpclaw"]["model"] == HAIKU
    assert _without_model(haiku) == _without_model(sonnet)
    assert _without_model(haiku) == _without_model(qwen)
    raw = (REPO / "chatside" / "system.md").read_bytes()
    assert haiku["agents"]["erpclaw"]["system"].encode("utf-8") == raw
    assert haiku["permissions"] == [{"action": "*", "resource": "*",
                                     "effect": "deny"}]
    assert haiku["agents"]["erpclaw"]["permissions"] == [
        {"action": "books_*", "resource": "*", "effect": "allow"}]
    assert haiku["agents"]["title"] == {"disabled": True}
