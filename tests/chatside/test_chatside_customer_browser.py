"""The customer settings switch off the
browser plugin of opencode, as the test settings do.

At the pin, `opencode.browser` is a built-in plugin that every instance
loads unless the settings remove it. When a desktop browser attaches to a
session, the plugin appends `browser *` allow rules to the session rules,
and session rules come last, so they beat the deny-all rule of the file.
Code Mode (`execute`) stays denied, so opencode then offers the browser
tools (tabs, snapshot, click, fill) to the model as direct tools. The model
could open the card page and click Yes (rule 4).
"""

import copy
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from chatside import settings as S

CUSTOMER = REPO / "chatside" / "customer-opencode.json"
SYSTEM = REPO / "chatside" / "system.md"
EXAMPLE_BOOKS = "https://books.example.com"


def _customer():
    return json.loads(CUSTOMER.read_text(encoding="utf-8"))


def _rendered(model):
    return S.render(books_url=EXAMPLE_BOOKS, model=model)


def test_customer_switches_off_the_browser_plugin():
    cfg = _customer()
    assert cfg.get("plugins") == ["-opencode.browser"]
    assert cfg["plugins"] == _rendered(cfg["model"])["plugins"]


def test_customer_system_text_is_system_md():
    cfg = _customer()
    assert cfg["agents"]["erpclaw"]["system"] == SYSTEM.read_text(encoding="utf-8")


def test_customer_is_the_test_settings_but_the_agent_label():
    # Every rule, plugin, tool server and text of the customer file is the
    # one of the test settings for the same model and the example address.
    # Only the agent label (shown to the person, no rule) may differ, and the
    # anthropic provider's list of the person's models is the
    # customer's own: exactly Haiku 5.5 and Sonnet 5.5, variant high each.
    # Titles are on in the customer settings only; the test runs
    # keep them off, so the title agent entry is checked on its own. The
    # anthropic provider's settings (the 1-hour prompt cache) are
    # the test settings' own.
    # The provider list (enabled_providers) is the customer's own: exactly anthropic (patch 24).
    cfg = copy.deepcopy(_customer())
    rendered = _rendered(cfg["model"])
    assert cfg["mcp"]["servers"]["books"]["url"] == f"{EXAMPLE_BOOKS}/mcp"
    cfg["agents"]["erpclaw"].pop("description")
    rendered["agents"]["erpclaw"].pop("description")
    customer_anthropic = cfg["providers"].pop("anthropic")
    assert customer_anthropic.pop("models") == {
        "claude-haiku-5-5": {"variants": [{"id": "high"}]},
        "claude-sonnet-5-5": {"variants": [{"id": "high"}]}}
    assert customer_anthropic == rendered["providers"].pop("anthropic") == {"settings": {"cache": {"ttl": "1h"}}}
    customer_title = cfg["agents"].pop("title", None)
    assert customer_title is None or customer_title.get("disabled") is not True
    assert rendered["agents"].pop("title") == {"disabled": True}
    assert cfg.pop("enabled_providers") == ["anthropic"]
    assert cfg == rendered
