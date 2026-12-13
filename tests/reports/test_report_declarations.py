"""Reports come from the registry's declarations: each report of an enabled
plugin.

The reports plugin's eleven declared reports are offered and each gives a read. A
planted plugin's report is offered, and refused with the switch-on offer when
its plugin is switched off.
"""
from __future__ import annotations

import pytest
import service_plugins as sp
from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.contracts import Result
from erpclaw_core.declarations import Report
from erpclaw_core.plugins import REGISTRY, Plugin, disable_plugin, load_plugins
from erpclaw_reports import GetReport, run_report


def _harvest_build(ctx, inp):
    return Result("Harvest summary: 12 crates.", {"report": "harvest_summary", "crates": 12}, [], [])


def _orchard() -> Plugin:
    return Plugin(
        manifest=sp.manifest("orchard", reports=["harvest_summary"]),
        kind="business-module", reports=[Report("harvest_summary", "Harvest summary", _harvest_build)],
        title="Orchard", adds="Fruit trees.", artifact_digest="0" * 64)


def _reports_owned() -> list[str]:
    return sorted(report.name for report in REGISTRY.plugins["reports"].reports)


def test_the_eleven_declared_reports_are_offered_and_each_gives_a_read(engine):
    load_plugins()
    names = _reports_owned()
    assert len(names) == 11
    enum = REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"][
        "report"]["enum"]
    assert set(names) <= set(enum)
    owner = door.person(engine)
    for name in names:
        out = door.act(engine, "get_report", {"report": name}, owner)
        assert out["kind"] == "read", (name, out)


def test_a_planted_plugins_report_is_offered(engine, monkeypatch):
    load_plugins()
    sp.install(monkeypatch, engine, _orchard())
    owner = door.person(engine)
    enum = REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"][
        "report"]["enum"]
    assert "harvest_summary" in enum
    out = door.act(engine, "get_report", {"report": "harvest_summary"}, owner)
    assert out["kind"] == "read", out
    assert out["data"]["report"] == "harvest_summary"


def test_a_planted_report_whose_plugin_is_off_is_refused_with_the_switch_on_offer(
        engine, monkeypatch):
    load_plugins()
    sp.install(monkeypatch, engine, _orchard())
    with engine.begin() as conn:
        disable_plugin(conn, "orchard")
    out = door.act(engine, "get_report", {"report": "harvest_summary"}, door.person(engine))
    assert out["kind"] == "switch_on", out
    assert out["next_action"] == "switch_on_plugin"
    with engine.connect() as conn:
        with pytest.raises(Refusal) as caught:
            run_report(company_ctx(conn), GetReport(report="harvest_summary"))
    assert caught.value.code == "plugin_not_enabled"
    assert caught.value.data == {"plugin": "orchard"}
    assert "orchard" in caught.value.message
