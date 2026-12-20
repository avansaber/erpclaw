from importlib import metadata


def test_engine_loads_manufacturing_entry_point():
    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "manufacturing"]
    assert len(entries) == 1
    assert entries[0].load().manifest.name == "manufacturing"


def test_entry_point_is_refused_without_allowlist(monkeypatch):
    import dataclasses

    import pytest
    from erpclaw_core import manifest, plugins

    entry = next(ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "manufacturing")
    record = manifest.build_record()
    monkeypatch.setattr(manifest, "_build_record",
                        dataclasses.replace(record, bundled=record.bundled - {entry.dist.name}))
    with pytest.raises(plugins.PluginRefused, match="which this build did not bundle"):
        plugins._load_entry_point(entry)
