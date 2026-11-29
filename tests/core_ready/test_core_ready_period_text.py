"""The period of get_metric accepts the plain text this_month or last_month.

The text form gives the same figures as the object form; any other text is
refused; the offered schema names both forms.
"""
import pytest

from erpclaw_core import door
from erpclaw_core.core_contracts import GetMetric, MetricPeriod
from erpclaw_core.plugins import REGISTRY


def _read(engine, period):
    return door.act(engine, "get_metric", {"metric": "sales", "period": period}, door.person(engine))


def test_this_month_text_gives_the_same_figures_as_the_object(engine):
    by_text = _read(engine, "this_month")
    by_object = _read(engine, {"kind": "this_month"})
    assert by_text["kind"] == "read" and by_object["kind"] == "read"
    assert by_text["data"] == by_object["data"]
    assert by_text["text"] == by_object["text"]
    assert (by_text["data"]["from"], by_text["data"]["to"]) == ("2026-10-01", "2026-10-26")


def test_last_month_text_gives_the_same_figures_as_the_object(engine):
    by_text = _read(engine, "last_month")
    by_object = _read(engine, {"kind": "last_month"})
    assert by_text["kind"] == "read" and by_object["kind"] == "read"
    assert by_text["data"] == by_object["data"]
    assert by_text["text"] == by_object["text"]
    assert (by_text["data"]["from"], by_text["data"]["to"]) == ("2026-09-01", "2026-09-30")


def test_the_text_is_an_object_after_validation():
    for kind in ("this_month", "last_month"):
        inp = GetMetric.model_validate({"metric": "sales", "period": kind})
        assert isinstance(inp.period, MetricPeriod)
        assert inp.period.kind == kind


@pytest.mark.parametrize("other", ["year", "next_month", ""])
def test_any_other_text_is_refused(engine, other):
    out = _read(engine, other)
    assert out["kind"] == "refusal" and out["code"] == "invalid_field"
    assert out["field"].startswith("period")


def test_the_offered_schema_names_both_forms():
    period = REGISTRY.contracts["get_metric"].tool_schema()["function"]["parameters"]["properties"]["period"]
    assert "anyOf" in period
    obj = next(b for b in period["anyOf"] if b.get("type") == "object")
    assert obj["properties"]["kind"]["enum"] == ["this_month", "last_month", "year", "from_to"]
    text = next(b for b in period["anyOf"] if b.get("type") == "string")
    assert text["enum"] == ["this_month", "last_month"]
