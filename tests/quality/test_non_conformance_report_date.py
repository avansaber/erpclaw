"""The open non-conformances report has no past: it answers for today only."""
from test_inspections import books  # noqa: F401


def test_the_open_report_refuses_a_past_date_and_a_period(books):  # noqa: F811
    inspection = books.inspection()
    number = books.play("raise_non_conformance", subject="Torn seals", details="Seals tore at the edges.",
                        inspection=inspection)["number"]
    report = {"report": "quality_open_non_conformances"}
    row, = books.read("get_report", **report)["rows"]
    assert row["number"] == number
    books.refuse("get_report", "report_date_unsupported", **report, as_of="2026-10-25")
    books.refuse("get_report", "report_date_unsupported", **report, period={"kind": "this_month"})
