"""`switch_on_plugin` is offered only for recorded plugins that are off.

The card and `list_plugins` read recorded plugins only, so the tool list
must not offer a name the card then refuses with `plugin_unknown`.
"""
from erpclaw_core import door
from erpclaw_core.plugins import REGISTRY
from test_plugins import plug


def test_switch_on_lists_only_recorded_off_plugins(engine, monkeypatch):
    p = plug("extra")  # loaded here, never recorded in these books
    monkeypatch.setitem(REGISTRY.plugins, "extra", p)
    monkeypatch.setattr(REGISTRY, "order", REGISTRY.order + ["extra"])
    owner = door.person(engine)
    tools = {t["function"]["name"]: t for t in door.tools(engine, owner)}
    prop = tools["switch_on_plugin"]["function"]["parameters"]["properties"]["plugin"]
    assert "extra" not in prop["enum"]
    assert "extra" not in prop["description"]
    assert "usa" in prop["enum"]  # recorded and off in demo books
    assert "sales" not in prop["enum"]  # recorded and on
