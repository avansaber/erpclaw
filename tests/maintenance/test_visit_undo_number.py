"""The undo of a cancelled service visit shows the visit number in the general ledger, not a type and an id."""
from tests.maintenance.scenarios import (
    PART, approve, equipment, post_visit, propose, read, record_visit, save, visit_stock,
)
from tests.maintenance.test_preventive_due_work import maintenance_runtime  # noqa: F401  (the fixture)


def test_the_undo_of_a_cancelled_visit_shows_the_visit_number(maintenance_runtime, monkeypatch):
    engine = maintenance_runtime
    number = equipment(engine)["number"]
    visit_stock(engine)
    save(engine, "add_account", number="4200", name="Consulting", parent="4000")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-28")
    visit = record_visit(engine, number, date="2026-10-28", parts=[PART])
    post_visit(engine, "issue_service_visit_parts", visit=visit)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-29")
    done = approve(engine, propose(engine, "cancel_service_visit", visit=visit))
    assert done["kind"] == "posted", done
    ledger = read(engine, "get_report", report="general_ledger", account="5100",
                  period={"kind": "from_to", "start": "2026-10-01", "end": "2026-10-31"})
    assert [line["voucher"] for line in ledger["lines"]] == [visit, visit]
