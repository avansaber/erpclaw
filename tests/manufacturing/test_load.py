from importlib import metadata


def test_engine_loads_manufacturing_entry_point():
    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "manufacturing"]
    assert len(entries) == 1
    assert entries[0].load().manifest.name == "manufacturing"


def test_entry_point_is_refused_without_allowlist(monkeypatch):
    import pytest
    from erpclaw_core import plugins

    entry = next(ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "manufacturing")
    monkeypatch.setattr(plugins, "FIRST_PARTY_DISTRIBUTIONS", plugins.FIRST_PARTY_DISTRIBUTIONS - {entry.dist.name})
    with pytest.raises(plugins.PluginRefused, match="not a first-party distribution"):
        plugins._load_entry_point(entry)
