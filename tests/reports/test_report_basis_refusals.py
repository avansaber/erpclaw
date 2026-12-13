"""Only profit and loss takes the cash basis: every other report refuses it by name.

The older refusals (an unknown report, a bad period, an owner app that is off) come first. With the accrual
basis sent, every report answers as with no basis at all.
"""
from __future__ import annotations

import pytest

import service_plugins as sp
from erpclaw_core import door
from erpclaw_core.contracts import Result
from erpclaw_core.declarations import Report
from erpclaw_core.plugins import REGISTRY, Plugin, disable_plugin, load_plugins


def _harvest_build(ctx, inp):
    return Result("Harvest summary: 12 crates.", {"report": "harvest_summary", "crates": 12}, [], [])


def _orchard() -> Plugin:
    return Plugin(
        manifest=sp.manifest("orchard", reports=["harvest_summary"]),
        kind="business-module", reports=[Report("harvest_summary", "Harvest summary", _harvest_build)],
        title="Orchard", adds="Fruit trees.", artifact_digest="0" * 64)


def _enum() -> list[str]:
    return REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"][
        "report"]["enum"]


def test_every_other_report_refuses_the_cash_basis_by_name(engine, monkeypatch):
    load_plugins()
    sp.install(monkeypatch, engine, _orchard())
    owner = door.person(engine)
    names = [name for name in _enum() if name != "profit_and_loss"]
    assert "harvest_summary" in names and len(names) >= 14
    for name in names:
        refused = door.act(engine, "get_report", {"report": name, "basis": "cash"}, owner)
        assert refused["kind"] == "refusal" and refused["code"] == "cash_basis_not_offered", (name, refused)
        assert refused["text"] == (f"{name} is on the accrual basis only; the cash basis is for "
                                   "profit_and_loss. Nothing was changed."), refused
        assert refused.get("field", refused.get("data", {}).get("field", "basis")) == "basis"
        plain = door.act(engine, "get_report", {"report": name}, owner)
        accrual = door.act(engine, "get_report", {"report": name, "basis": "accrual"}, owner)
        assert {k: v for k, v in plain.items() if k != "fields"} == {
            k: v for k, v in accrual.items() if k != "fields"}, name
    assert door.act(engine, "get_report", {"report": "profit_and_loss", "basis": "cash"}, owner)["kind"] == "read"


def test_the_older_refusals_come_first(engine, monkeypatch):
    load_plugins()
    sp.install(monkeypatch, engine, _orchard())
    owner = door.person(engine)
    unknown = door.act(engine, "get_report", {"report": "harvest_forecast", "basis": "cash"}, owner)
    assert unknown["kind"] == "refusal" and unknown["code"] == "report_unknown", unknown
    period = door.act(engine, "get_report", {
        "report": "balance_sheet", "basis": "cash",
        "period": {"kind": "from_to", "start": "2026-10-31", "end": "2026-10-01"}}, owner)
    assert period["kind"] == "refusal" and period["code"] == "invalid_period", period
    with engine.begin() as conn:
        disable_plugin(conn, "orchard")
    off = door.act(engine, "get_report", {"report": "harvest_summary", "basis": "cash"}, owner)
    assert off["kind"] == "switch_on", off


@pytest.mark.parametrize("basis", ["cash", "accrual"])
def test_the_basis_field_is_offered_on_get_report(basis):
    load_plugins()
    schema = REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"]["basis"]
    assert basis in schema["enum"] and schema["default"] == "accrual"
    assert "only profit_and_loss takes it" in schema["description"]
