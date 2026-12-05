"""The purchasing reports show the orders as they stand today: a period or a past `as_of` is refused, today's
date reads. The report names come from the registry."""
from __future__ import annotations

from datetime import timedelta

import pytest

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import REGISTRY, load_plugins

TEXT = "This report shows the orders as they stand today."


def _purchase_reports() -> list[str]:
    load_plugins()
    return [report.name for report in REGISTRY.plugins["purchases"].reports]


def _today(engine):
    with engine.connect() as conn:
        return company_ctx(conn).today


def test_the_purchasing_reports_are_offered_by_get_report(engine):
    names = _purchase_reports()
    assert len(names) == 4
    enum = REGISTRY.contracts["get_report"].tool_schema()["function"]["parameters"]["properties"][
        "report"]["enum"]
    assert set(names) <= set(enum)


@pytest.mark.parametrize("fields", [{"period": {"kind": "this_month"}}, {"as_of": "past"}])
def test_a_period_or_a_past_date_is_refused(engine, fields):
    owner = door.person(engine)
    if fields.get("as_of") == "past":
        fields = {"as_of": (_today(engine) - timedelta(days=1)).isoformat()}
    for name in _purchase_reports():
        out = door.act(engine, "get_report", {"report": name, **fields}, owner)
        assert out["kind"] == "refusal", (name, out)
        assert (out["code"], out["text"]) == ("report_date_unsupported", TEXT), name


def test_todays_date_reads(engine):
    owner = door.person(engine)
    today = _today(engine).isoformat()
    for name in _purchase_reports():
        out = door.act(engine, "get_report", {"report": name, "as_of": today}, owner)
        if out["kind"] == "refusal":
            assert out["code"] == "order_missing", (name, out)
        else:
            assert out["kind"] == "read", (name, out)
            assert out["data"]["report"] == name
