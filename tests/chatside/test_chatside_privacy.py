"""OpenRouter data collection and
opencode share are off, in the test settings and the customer settings.

The Qwen route goes through OpenRouter, which picks a provider per
request. OpenRouter takes a `provider` object in the request body; its
`data_collection` field ("allow" | "deny", default "allow") decides
whether a request may route to a provider that stores data. The pinned
opencode passes the `provider` object of the openrouter settings into the
request body, so both settings files deny data collection at the provider
level (every openrouter model, not just qwen).

opencode's top-level `share` setting ("manual" | "auto" |
"disabled") is still taken by the schema at the pin, so both settings
files pin it to "disabled".
"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import settings as S

CUSTOMER = REPO / "chatside" / "customer-opencode.json"


def _rendered():
    return S.render(
        books_url="http://127.0.0.1:8001",
        model="openrouter/qwen/qwen3.5-9b",
    )


def _customer():
    return json.loads(CUSTOMER.read_text(encoding="utf-8"))


def test_render_denies_openrouter_data_collection():
    cfg = _rendered()
    assert cfg["providers"]["openrouter"]["settings"] == {
        "provider": {"data_collection": "deny", "sort": "latency", "allow_fallbacks": True}
    }


def test_render_disables_share():
    assert _rendered()["share"] == "disabled"


def test_customer_denies_openrouter_data_collection():
    cfg = _customer()
    assert cfg["providers"]["openrouter"]["settings"] == {
        "provider": {"data_collection": "deny", "sort": "latency", "allow_fallbacks": True}
    }


def test_customer_disables_share():
    assert _customer()["share"] == "disabled"
