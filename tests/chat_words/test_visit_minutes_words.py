"""The minutes of a service visit say whose time they are: the working time of all persons together."""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY
from tests.maintenance.scenarios import equipment, visit_card
from tests.maintenance.test_preventive_due_work import maintenance_runtime  # noqa: F401  (the fixture)


def test_the_field_and_the_card_say_that_the_minutes_are_the_time_of_all_persons_together(maintenance_runtime):
    schema = REGISTRY.contracts["record_service_visit"].tool_schema()["function"]["parameters"]
    assert "Working time of all persons together, in minutes" in schema["properties"]["minutes"]["description"]
    number = equipment(maintenance_runtime)["number"]
    card = visit_card(maintenance_runtime, number, minutes=720)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Minutes"] == "720 (working time of all persons together)"
