"""Figures answer for a typed period. Each kind gives the right dates;
a balance with no period is as of today, any other figure uses the current
financial year to today."""
import sys
from datetime import date

import pytest

sys.path.insert(0, "tests")
from bookdiff import changes, snapshot

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.core_contracts import GetMetric, get_metric
from erpclaw_core.periods import fiscal_year_bounds, fiscal_year_of, period_for
from erpclaw_core.plugins import REGISTRY

TODAY = date(2026, 10, 26)


def run(engine, **fields):
    with engine.connect() as conn:
        return get_metric(company_ctx(conn), GetMetric.model_validate(fields))


def test_this_month_runs_from_the_first_to_today():
    p = period_for("this_month", TODAY, 1)
    assert (p.start, p.end) == (date(2026, 10, 1), TODAY)
    assert p.label == "01 Oct 2026 to 26 Oct 2026"


def test_last_month_is_the_whole_previous_month():
    p = period_for("last_month", TODAY, 1)
    assert (p.start, p.end) == (date(2026, 9, 1), date(2026, 9, 30))
    p = period_for("last_month", date(2026, 1, 15), 1)
    assert (p.start, p.end) == (date(2025, 12, 1), date(2025, 12, 31))


def test_year_uses_the_financial_year_number():
    p = period_for("year", TODAY, 1, year=2025)
    assert (p.start, p.end) == (date(2025, 1, 1), date(2025, 12, 31))
    p = period_for("year", TODAY, 4, year=2025)
    assert (p.start, p.end) == (date(2024, 4, 1), date(2025, 3, 31))
    assert fiscal_year_of(TODAY, 4) == 2027
    assert fiscal_year_bounds(2027, 4) == (date(2026, 4, 1), date(2027, 3, 31))


def test_from_to_gives_its_own_dates():
    p = period_for("from_to", TODAY, 1, start=date(2026, 1, 1), end=date(2026, 3, 31))
    assert (p.start, p.end) == (date(2026, 1, 1), date(2026, 3, 31))


def test_from_to_with_the_end_before_the_start_is_refused():
    with pytest.raises(Refusal) as e:
        period_for("from_to", TODAY, 1, start=date(2026, 3, 31), end=date(2026, 1, 1))
    assert e.value.code == "bad_period"
    assert e.value.message == "The end date is before the start date."


def test_a_kind_with_a_missing_part_is_refused():
    with pytest.raises(Refusal) as e:
        period_for("year", TODAY, 1)
    assert e.value.code == "bad_period"
    with pytest.raises(Refusal) as e:
        period_for("from_to", TODAY, 1, start=date(2026, 1, 1))
    assert e.value.code == "bad_period"
    with pytest.raises(Refusal) as e:
        period_for("someday", TODAY, 1)
    assert e.value.code == "bad_period"


def test_no_period_is_as_of_today_for_a_balance(engine):
    r = run(engine, metric="receivables")
    assert (r.data["from"], r.data["to"]) == ("2026-10-26", "2026-10-26")
    assert "as of 26 Oct 2026" in r.text


def test_no_period_is_the_year_to_today_for_other_figures(engine):
    r = run(engine, metric="sales")
    assert (r.data["from"], r.data["to"]) == ("2026-01-01", "2026-10-26")
    assert "01 Jan 2026 to 26 Oct 2026" in r.text


def test_a_balance_never_claims_a_future_as_of_date(engine):
    r = run(engine, metric="receivables",
            period={"kind": "from_to", "start": "2026-01-01", "end": "2026-12-31"})
    assert r.data["to"] == "2026-10-26"
    assert "as of 26 Oct 2026" in r.text and "as of 31 Dec 2026" not in r.text
    assert "runs to 31 Dec 2026" in r.text
    past = run(engine, metric="receivables",
               period={"kind": "year", "year": 2025})
    assert "as of 31 Dec 2025" in past.text and "runs to" not in past.text


def test_each_kind_reaches_the_figure_through_the_door(engine):
    out = door.act(engine, "get_metric",
                   {"metric": "sales", "period": {"kind": "year", "year": 2025}},
                   door.person(engine))
    assert out["kind"] == "read" and out["data"]["value"] == "8100.00"
    assert (out["data"]["from"], out["data"]["to"]) == ("2025-01-01", "2025-12-31")
    out = door.act(engine, "get_metric",
                   {"metric": "sales", "period": {"kind": "last_month"}},
                   door.person(engine))
    assert (out["data"]["from"], out["data"]["to"]) == ("2026-09-01", "2026-09-30")


def test_tool_schema_shows_the_typed_period_and_the_scope_fields():
    params = REGISTRY.contracts["get_metric"].tool_schema()["function"]["parameters"]
    assert set(params["properties"]) == {"metric", "period", "customer", "supplier", "city", "item", "warehouse"}
    assert params["required"] == ["metric"]
    period = params["properties"]["period"]
    assert "anyOf" in period
    obj = next(b for b in period["anyOf"] if b.get("type") == "object")
    assert set(obj["properties"]) == {"kind", "year", "start", "end"}
    assert obj["properties"]["kind"]["enum"] == ["this_month", "last_month", "year", "from_to"]
    assert obj["required"] == ["kind"]
    text = next(b for b in period["anyOf"] if b.get("type") == "string")
    assert text["enum"] == ["this_month", "last_month"]
    assert "owner said" not in params["properties"]["customer"]["description"]
    assert "owner said" not in params["properties"]["supplier"]["description"]


def test_a_read_writes_no_rows(engine):
    before = snapshot(engine)
    run(engine, metric="receivables")
    run(engine, metric="sales", period={"kind": "year", "year": 2025})
    assert changes(before, snapshot(engine)) == {}
