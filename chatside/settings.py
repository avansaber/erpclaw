"""Settings for one run of the chat program (opencode). Standard library only."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

_OPENCODE_VARS = (
    "OPENCODE_CONFIG",
    "OPENCODE_CONFIG_CONTENT",
    "OPENCODE_CONFIG_DIR",
    "OPENCODE_CONFIG_PROJECT_DISABLE",
    "OPENCODE_MODELS_PATH",
    "OPENCODE_MODELS_URL",
    "OPENCODE_DB",
    "OPENCODE_PASSWORD",
    "OPENCODE_SERVER_PASSWORD",
)


def _system_text() -> str:
    return Path(__file__).with_name("system.md").read_text(encoding="utf-8")


# The test routes are configuration: one routes file names each
# route's model, variant, provider standard, address and key by name
# (chatside/routes.json; its "about" says each field). A test
# points ERPCLAW_ROUTES_FILE at another file of the same form.
ROUTES_FILE_ENV = "ERPCLAW_ROUTES_FILE"


def routes_file() -> Path:
    """The routes file: ERPCLAW_ROUTES_FILE, else the engine's own."""
    override = os.environ.get(ROUTES_FILE_ENV)
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "routes.json"


def _customer_routes() -> list[dict]:
    """Customer choices in addition to the routes of the routes file."""
    native = [
        ("openai", "GPT-5.4 mini", "openai-responses", "openai/gpt-5.4-mini", "OPENAI_API_KEY"),
        ("gemini", "Gemini 3.5 Flash", "google", "google/gemini-3.5-flash", "GOOGLE_GENERATIVE_AI_API_KEY"),
        ("grok", "Grok 4.3", "openai-responses", "xai/grok-4.3", "XAI_API_KEY"),
    ]
    entries = [dict(name=name, display=display, standard=standard, model=model, key=key,
                    variant=None, native_provider=True) for name, display, standard, model, key in native]
    entries.append(dict(name="ollama-local", display="GPT OSS 20B", standard="openai-compatible",
                        model="ollama-local/gpt-oss:20b", variant=None, key=None,
                        base_url="http://127.0.0.1:11434/v1"))
    return entries


def load_routes() -> dict:
    """The named chat routes, including the customer choices."""
    routes = json.loads(routes_file().read_text(encoding="utf-8"))
    if not os.environ.get(ROUTES_FILE_ENV):
        routes["routes"].extend(_customer_routes())
    return routes


def route_entry(name: str, routes: dict | None = None) -> dict | None:
    """The entry of the route named ``name``, else None."""
    for entry in (routes if routes is not None else load_routes()).get("routes", []):
        if entry.get("name") == name:
            return entry
    return None


def route_model(entry: dict) -> str:
    """The settings reference of a route: provider/id, with #variant."""
    if entry.get("variant"):
        return f"{entry['model']}#{entry['variant']}"
    return entry["model"]


def route_model_obj(entry: dict) -> dict:
    """The session object of a route: providerID, id, variant."""
    provider, ident = entry["model"].split("/", 1)
    obj = {"providerID": provider, "id": ident}
    if entry.get("variant"):
        obj["variant"] = entry["variant"]
    return obj


# The Haiku model of the provider anthropic: the model
# reference of the haiku route, from the routes file. The route plays
# the variant "high", as the customers' default does
# (customer-opencode.json): at the pin, #high sends
# output_config {"effort": "high"} with summarized thinking, and no
# variant sends no output_config (measured with the built
# chat program and a recording stand-in). HAIKU_VARIANT None plays the
# routes file's variant; a name (for example "low") plays that variant
# and "" plays none, and the settings reference and the session object
# follow at once.
HAIKU_MODEL_ID = route_entry("haiku")["model"].split("/", 1)[1]
HAIKU_VARIANT = None


def _haiku_entry() -> dict:
    entry = dict(route_entry("haiku"))
    if HAIKU_VARIANT is not None:
        entry["variant"] = HAIKU_VARIANT or None
    return entry


def haiku_model() -> str:
    """The settings reference of the haiku route."""
    return route_model(_haiku_entry())


def haiku_model_obj() -> dict:
    """The session object of the haiku route: providerID, id, variant."""
    return route_model_obj(_haiku_entry())


# The limit on the model requests of one turn: opencode's own
# agent setting `steps`. At the limit the chat program sends its own
# text-only request (its MAX_STEPS_PROMPT, tool choice "none"), the same
# for every model, and that request is the last of the turn. The measure:
# the largest number of tool calls in one passed turn, all
# routes, recorded runs, read from each trial's own
# chat database, is 7 (Qwen 9B). Twice 7 is 14, under the
# floor of 20, so the limit is 20.
AGENT_STEPS = 20


def render(
    *,
    books_url: str,
    model: str,
    token_env: str = "ERPCLAW_BOOKS_TOKEN",
    mock_url: str | None = None,
    link_timeout_ms: int = 660000,
) -> dict:
    """Return the opencode.json content for one run as a dict."""
    books_base = books_url.rstrip("/")
    config: dict = {
        "$schema": "https://opencode.ai/config.json",
        "model": model,
        "default_agent": "erpclaw",
        "share": "disabled",
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "agents": {
            "erpclaw": {
                "mode": "primary",
                "description": "ERPClaw accounts assistant",
                "system": _system_text(),
                "model": model,
                "steps": AGENT_STEPS,
                "permissions": [{"action": "books_*", "resource": "*", "effect": "allow"}],
            },
            "title": {"disabled": True},
        },
        "commands": {
            "customers": {"template": "List my customers.", "description": "List customers"},
            "suppliers": {"template": "List my suppliers.", "description": "List suppliers"},
            "items": {"template": "List my items.", "description": "List items"},
            "invoices": {"template": "List my open invoices.", "description": "List open invoices"},
            "owed": {"template": "Who owes me money right now?", "description": "Show who owes money"},
        },
        "mcp": {
            "servers": {
                "books": {
                    "type": "remote",
                    "url": f"{books_base}/mcp",
                    "headers": {"Authorization": f"Bearer {{env:{token_env}}}"},
                    "oauth": False,
                    "codemode": False,
                    "protocol": "legacy",
                    "timeout": {"startup": 30000, "catalog": 30000, "execution": link_timeout_ms},
                }
            }
        },
        "providers": {
            "openrouter": {
                # The OpenRouter provider routing (called for by a Qwen 9B
                # diagnosis): deny stays, and the routes
                # prefer the
                # fastest compliant providers with fallbacks on and no
                # named provider list. Field names from OpenRouter's
                # provider-routing documentation
                # (https://openrouter.ai/docs/features/provider-routing);
                # the pinned opencode passes this provider object into
                # the request body (openrouter.ts SharedOptions and
                # sharedOptions).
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
    if model.startswith("anthropic/"):
        # The 1-hour prompt cache of the Anthropic routes, for an anthropic
        # route only: every other render keeps its shape. The pinned chat
        # program reads the provider's
        # settings.cache (model-resolver.ts) and writes its ttl into each
        # cache mark of a Messages request (anthropic-messages.ts
        # cacheControl), so a card answered, or a new conversation begun,
        # within the hour reads the prefix instead of writing it again.
        # The chat program's own marks carry the lifetime; no code of ours
        # decides when to cache. The customer file carries the same entry.
        config["providers"]["anthropic"] = {"settings": {"cache": {"ttl": "1h"}}}
    # Apply the selected route's provider, endpoint and model settings.
    _add_route_entry(config, model)
    if mock_url is not None:
        mock_base = mock_url.rstrip("/")
        mock_models: dict = {"mock-small": {}}
        if model.startswith("mock/"):
            # The stand-in route: declare the model the
            # reference names, so the chat program accepts it. No
            # reasoning setting is sent for it.
            name = model.split("/", 1)[1]
            if name and name != "mock-small":
                mock_models[name] = {}
        config["providers"]["mock"] = {
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"{mock_base}/v1"},
            "models": mock_models,
        }
    return config


def _route_for_model(routes: dict, model: str) -> dict | None:
    bare = model.split("#", 1)[0]
    for entry in routes.get("routes", []):
        if entry.get("model") == bare:
            return entry
    return None


def _add_route_entry(config: dict, model: str) -> None:
    """Add the provider entry of the route that plays ``model``.

    Native routes inherit the catalog adapter even when several providers
    use the same wire standard. Custom providers get the standard's
    package, their address, and a key reference when required.
    """
    routes = load_routes()
    entry = _route_for_model(routes, model)
    if entry is None:
        return
    provider, ident = entry["model"].split("/", 1)
    native = entry.get("native_provider", False)
    own = native or provider == entry.get("standard")
    if native or entry.get("key") is None:
        config["enabled_providers"] = [provider]
    block: dict = {}
    if not own:
        block["package"] = routes["standards"][entry["standard"]]
    settings: dict = {}
    if entry.get("base_url"):
        settings["baseURL"] = entry["base_url"]
    if not own and entry.get("key"):
        settings["apiKey"] = f"{{env:{entry['key']}}}"
    if settings:
        block["settings"] = settings
    model_block: dict = {}
    if not own:
        # On the model too: a model of the pin's table keeps its own
        # package unless the model entry names one (the pin's
        # config/plugin/provider.ts), so a changed standard would not reach it.
        model_block["package"] = block["package"]
    if entry.get("model_settings"):
        model_block["settings"] = copy.deepcopy(entry["model_settings"])
    prices = entry.get("prices")
    if prices:
        cache = {"read": prices["cached_input"]}
        if "cache_write" in prices:
            cache["write"] = prices["cache_write"]
        model_block["cost"] = {"input": prices["input"],
                               "output": prices["output"], "cache": cache}
    if model_block or native:
        block["models"] = {ident: model_block}
    if not block:
        return
    target = config["providers"].setdefault(provider, {})
    for key, value in block.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            target[key].update(value)
        else:
            target[key] = value


def trial_env(trial_dir: str, keep_keys: tuple[str, ...] = ()) -> dict:
    """Return the full environment for one run of the chat program."""
    if not os.path.isabs(trial_dir):
        raise ValueError("trial_dir must be an absolute path")
    keep = set(keep_keys)
    data = os.path.join(trial_dir, "data")
    config = os.path.join(trial_dir, "config")
    cache = os.path.join(trial_dir, "cache")
    state = os.path.join(trial_dir, "state")
    work = os.path.join(trial_dir, "work")
    for folder in (data, config, cache, state, work):
        os.makedirs(folder, exist_ok=True)
    env = dict(os.environ)
    env["XDG_DATA_HOME"] = data
    env["XDG_CONFIG_HOME"] = config
    env["XDG_CACHE_HOME"] = cache
    env["XDG_STATE_HOME"] = state
    env["OPENCODE_DISABLE_MODELS_FETCH"] = "1"
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
    for name in _OPENCODE_VARS:
        env.pop(name, None)
    for name in list(env.keys()):
        if name.endswith("_API_KEY") and name not in keep:
            del env[name]
    return env
