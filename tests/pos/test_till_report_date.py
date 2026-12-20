"""The till register takes no period and no date."""
from tests.pos.scenarios import Counter


def test_the_till_register_refuses_a_period_and_a_date(engine):
    c = Counter(engine).start()
    report = {"report": "pos_session_report"}
    session, = c.read("get_report", **report)["sessions"]
    assert session["sale_count"] == 0
    for dates in ({"period": {"kind": "this_month"}}, {"as_of": "2026-01-31"}):
        out = c.act("get_report", **report, **dates)
        assert (out["kind"], out["code"]) == ("refusal", "report_date_unsupported"), out
