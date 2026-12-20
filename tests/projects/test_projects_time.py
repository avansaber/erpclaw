"""Projects, their tags, and time through the books door."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_core import door, models
from erpclaw_core.catalogue import catalogue
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY

HARBOR = {"name": "Harbor", "customer": "Hooli", "bill_rate": "120.00",
          "cost_rate": "40.00", "income_account": "4200"}
WORK = {"project": "Harbor", "date": "2026-10-26", "hours": "2"}
COST_RATE_ROW = "Cost rate per hour (for job cost)"


class Books:
    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)

    def start_projects(self):
        apps = self.read("list_plugins")["rows"]
        if not any(app["name"] == "projects" and app["status"] == "on" for app in apps):
            self.play("switch_on_plugin", plugin="projects")
        self.play("add_account", name="Consulting", parent="4000", number="4200")

    def add_harbor(self):
        self.start_projects()
        self.play("add_project", **HARBOR)

    def act(self, tool, **fields):
        return door.act(self.engine, tool, fields, self.owner)

    def card(self, tool, **fields):
        result = self.act(tool, **fields)
        assert result["kind"] == "card", result
        return result

    def approve(self, card):
        return door.approve(self.engine, card["card_id"], card["digest"], self.owner)

    def play(self, tool, **fields):
        result = self.approve(self.card(tool, **fields))
        assert result["kind"] == "posted", result
        return result

    def read(self, tool, **fields):
        result = self.act(tool, **fields)
        assert result["kind"] == "read", result
        return result["data"]

    def refuse(self, tool, code, words, **fields):
        result = self.act(tool, **fields)
        assert (result["kind"], result.get("code"), result.get("text")) == ("refusal", code, words), result


def test_a_project_and_its_tag_in_one_card(engine, monkeypatch):
    """1. A project and its tag share the card, commit and repeat."""
    projects = Books(engine)
    projects.start_projects()
    projects.play("add_dimension_kind", name="Projects")
    projects.play("set_policy_limit", amount="500.00")
    card = projects.card("add_project", **HARBOR)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Kind"] == "Project (new)"
    assert rows["Tag"] == "Project: Harbor"
    assert rows["Customer"] == "Hooli"
    assert rows[COST_RATE_ROW] == "40.00 USD"
    assert rows["Income account"] == "4200 Consulting"
    assert "Nothing is posted." in [row["text"] for row in card["books"]]
    assert projects.read("list_projects")["projects"] == []
    assert [kind["name"] for kind in projects.read("list_dimensions")["kinds"]] == ["Projects"]

    declined = door.decline(projects.engine, card["card_id"], projects.owner)
    assert declined["kind"] == "declined", declined
    assert projects.read("list_projects")["projects"] == []
    assert [kind["name"] for kind in projects.read("list_dimensions")["kinds"]] == ["Projects"]

    from erpclaw_projects.contracts import project

    def stop_after_insert(*args, **kwargs):
        raise Refusal("The project could not be saved.", "project_save_failed")

    card = projects.card("add_project", **HARBOR)
    with monkeypatch.context() as test_patch:
        test_patch.setattr(project, "audit", stop_after_insert)
        failed = projects.approve(card)
    assert (failed["kind"], failed["code"]) == ("refusal", "project_save_failed")
    assert projects.read("list_projects")["projects"] == []
    assert [kind["name"] for kind in projects.read("list_dimensions")["kinds"]] == ["Projects"]

    card = projects.card("add_project", **HARBOR)
    saved = projects.approve(card)
    assert saved["kind"] == "posted", saved
    assert saved["data"]["number"] == "PRJ-2026-00001"
    assert saved["ledger"] == []
    repeated = projects.approve(card)
    assert repeated["data"] == saved["data"]
    assert len(projects.read("list_projects", status="open")["projects"]) == 1
    assert projects.read("list_dimensions", kind="Project")["kinds"][0]["values"] == [
        {"name": "Harbor", "code": None, "frozen": False}]
    with projects.engine.connect() as conn:
        tag_id = conn.execute(select(models.dimension_value.c.id)
                              .where(models.dimension_value.c.name == "Harbor")).scalar_one()
    assert projects.read("get_project", project="PRJ-2026-00001")["tag"]["value_id"] == tag_id


def test_a_second_project_of_one_name_is_refused_by_the_tag(engine, monkeypatch):
    """2. Duplicate tags are refused and issued or future numbers stay unambiguous."""
    harbor = Books(engine)
    harbor.add_harbor()
    harbor.refuse("add_project", "dimension_value_exists", "There is already a 'Project' tag called 'Harbor'.",
                  **HARBOR)
    for name in ("PRJ-2026-00001", "prj.2026.00002"):
        harbor.refuse("add_project", "proj_name_is_number", "Choose a name that is different from a project number.",
                      **{**HARBOR, "name": name})
    assert len(harbor.read("list_projects")["projects"]) == 1
    assert len(harbor.read("list_dimensions", kind="Project")["kinds"][0]["values"]) == 1
    next_project = harbor.play("add_project", **{**HARBOR, "name": "Breakwater"})["data"]
    assert next_project["number"] == "PRJ-2026-00002"
    assert harbor.read("get_project", project="prj-2026-00001")["name"] == "Harbor"
    harbor.play("record_time", **{**WORK, "project": "Breakwater"})
    assert harbor.read("get_project", project="PRJ-2026-00002")["hours_recorded"] == "2"
    assert harbor.read("get_project", project="PRJ-2026-00001")["hours_recorded"] == "0"

    from erpclaw_projects.contracts import project

    # Save a name that earlier books allowed, then use today's lookup through the door.
    with monkeypatch.context() as old:
        old.setattr(project, "_tag_input", lambda name: {"kind": "Project", "name": name, "make_kind": True})
        legacy = harbor.play("add_project", **{**HARBOR, "name": "PRJ-2026-00001"})["data"]
    harbor.refuse("record_time", "proj_ambiguous",
                  "More than one project matches PRJ-2026-00001. Use a different project name or number.",
                  **{**WORK, "project": "PRJ-2026-00001"})
    assert harbor.read("get_project", project=legacy["number"])["name"] == "PRJ-2026-00001"
    assert harbor.read("get_project", project="Harbor")["hours_recorded"] == "0"


def test_a_tagged_bill_counts_once(engine):
    """3. The add and close cards, project read and tagged lines use the stored kind's name."""
    harbor = Books(engine)
    harbor.start_projects()
    harbor.play("add_dimension_kind", name="Pro-ject")
    card = harbor.card("add_project", **HARBOR)
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Tag"] == "Pro-ject: Harbor"
    assert "Kind" not in rows
    saved = harbor.approve(card)
    assert saved["kind"] == "posted", saved
    project = harbor.read("get_project", project="Harbor")
    assert project["tag"] == {"kind": "Pro-ject", "name": "Harbor", "frozen": False,
                              "value_id": saved["data"]["tag_value_id"]}
    harbor.play("add_supplier", name="Dock Works")
    dimensions = {"Pro-ject": "Harbor"}
    bill = harbor.play("record_bill", supplier="Dock Works",
                       lines=[{"account": "6100", "amount": "500.00", "dimensions": dimensions}])
    expense = harbor.play("record_expense", account="6100", amount="50.00", dimensions=dimensions)
    lines = harbor.read("list_tagged_lines", kind="Pro-ject", value="Harbor")["lines"]
    assert [(row["seq"], row["account"], row["debit"], row["tags"]) for row in lines] == [
        (bill["ledger"][0]["seq"], "6100", "500.00", "Pro-ject: Harbor"),
        (expense["ledger"][0]["seq"], "6100", "50.00", "Pro-ject: Harbor"),
    ]
    close = harbor.card("close_project", project="Harbor")
    assert any(row["value"].startswith("The Pro-ject tag Harbor stays live") for row in close["rows"])


def test_time_takes_the_project_rates(engine):
    """4. Time keeps its rates and only valid time joins the totals."""
    harbor = Books(engine)
    harbor.add_harbor()
    task = harbor.card("add_task", project="Harbor", name="Survey")
    assert "Nothing is posted." in [row["text"] for row in task["books"]]
    added = harbor.approve(task)
    assert added["kind"] == "posted", added
    assert added["ledger"] == []
    harbor.refuse("add_task", "proj_task_taken", "Project Harbor already has a task Survey.",
                  project="Harbor", name="Survey")
    record = harbor.card("record_time", **WORK, task="Survey", note="Lee checked the dock.")
    assert {row["label"]: row["value"] for row in record["rows"]}[COST_RATE_ROW] == "40.00 USD"
    assert "Nothing is posted." in [row["text"] for row in record["books"]]
    result = harbor.approve(record)
    assert result["kind"] == "posted", result
    assert result["data"]["number"] == "TE-2026-00001"
    assert result["ledger"] == []
    change_rates = harbor.card("change_project", project="Harbor", bill_rate="145.00", cost_rate="55.00")
    assert {row["label"]: row["value"] for row in change_rates["rows"]}[COST_RATE_ROW] == "55.00 USD"
    assert "Recorded time keeps its rates. Nothing is posted." in [row["text"] for row in change_rates["books"]]
    changed = harbor.approve(change_rates)
    assert changed["kind"] == "posted", changed
    assert changed["ledger"] == []
    project = harbor.read("get_project", project="Harbor")
    assert (project["bill_rate"], project["cost_rate"]) == ("145.00", "55.00")
    assert project["hours_recorded"] == project["hours_unbilled"] == "2"
    assert [row["name"] for row in project["tasks"]] == ["Survey"]
    for hours in ("0", "25"):
        harbor.refuse("record_time", "proj_bad_hours", "Hours must be more than 0 and at most 24.",
                      **{**WORK, "hours": hours})
    harbor.refuse("record_time", "proj_future_date", "Time cannot be recorded for a day after today.",
                  **{**WORK, "date": "2026-10-27"})
    harbor.refuse("record_time", "proj_task_unknown", "Project Harbor has no task Missing.",
                  **WORK, task="Missing")
    harbor.refuse("record_time", "proj_bad_rate", "A rate is an amount of zero or more.",
                  **WORK, bill_rate="-1.00")
    harbor.refuse("change_project", "proj_account_not_income", "6100 Rent is not a usable income account.",
                  project="Harbor", income_account="6100")
    lines = harbor.read("list_time", project="Harbor", task="Survey", billable=True,
                        state="unbilled", **{"from": WORK["date"], "to": WORK["date"]})["entries"]
    assert len(lines) == 1
    assert (lines[0]["hours"], lines[0]["bill_rate"], lines[0]["cost_rate"]) == ("2", "120.00", "40.00")
    assert len(harbor.read("list_time")["entries"]) == 1
    assert harbor.read("list_time", state="billed")["entries"] == []
    harbor.play("record_time", **{**WORK, "hours": "0.125"}, billable=False, bill_rate="0.00", cost_rate="10.00")
    nonbillable = harbor.read("list_time", billable=False)
    assert nonbillable["hours"] == "0.125"
    assert (nonbillable["entries"][0]["bill_rate"], nonbillable["entries"][0]["cost_rate"]) == ("0.00", "10.00")
    assert harbor.read("get_project", project="Harbor")["hours_recorded"] == "2.125"
    change = {"project": "Harbor", "bill_rate": "155.00"}
    card = harbor.card("change_project", **change)
    harbor.play("change_account", account="4200", archived=True)
    words = "4200 Consulting is not a usable income account."
    stale = harbor.approve(card)
    assert (stale["kind"], stale.get("code"), stale.get("text")) == ("refusal", "proj_account_not_income",
        f"Something changed since that card was made, so nothing was saved: {words}"), stale
    harbor.refuse("change_project", "proj_account_not_income", words, **change)
    assert harbor.read("get_project", project="Harbor")["bill_rate"] == "145.00"
    saved = harbor.play("change_project", **change, income_account="4100")["data"]
    assert (saved["income_account"], saved["bill_rate"]) == ("4100", "155.00")


@pytest.mark.parametrize("frozen", [False, True], ids=["live-tag", "frozen-tag"])
def test_a_closed_project_takes_no_time(engine, frozen):
    """5. Closing stales a waiting time card and preserves the tag's state."""
    harbor = Books(engine)
    harbor.add_harbor()
    card = harbor.card("record_time", **WORK)
    if frozen:
        harbor.play("freeze_dimension_value", kind="Project", value="Harbor")
    close = harbor.card("close_project", project="Harbor")
    tag_text = "The Project tag Harbor is frozen." if frozen else (
        "The Project tag Harbor stays live; freeze it with freeze_dimension_value "
        "when no line should take it any more.")
    assert {row["label"]: row["value"] for row in close["rows"]}["Tag"] == tag_text
    assert "The project takes no new tasks or time. Nothing is posted." in [row["text"] for row in close["books"]]
    closed = harbor.approve(close)
    assert closed["kind"] == "posted", closed
    assert closed["ledger"] == []
    words = "Project Harbor is closed; it takes no more time."
    harbor.refuse("record_time", "proj_closed", words, **WORK)
    harbor.refuse("add_task", "proj_closed", words, project="Harbor", name="Survey")
    stale = harbor.approve(card)
    assert (stale["kind"], stale["code"], stale["text"]) == ("refusal", "proj_closed",
        f"Something changed since that card was made, so nothing was saved: {words}"), stale
    assert harbor.read("list_time")["entries"] == []
    assert harbor.read("list_projects", status="closed")["projects"][0]["name"] == "Harbor"
    assert harbor.read("list_dimensions", kind="Project")["kinds"][0]["values"][0]["frozen"] is frozen


def test_cancel_time(engine):
    """6. Totals span the display limit and exclude cancelled hours."""
    harbor = Books(engine)
    harbor.add_harbor()
    numbers = [harbor.play("record_time", **{**WORK, "hours": "1"})["data"]["number"] for _ in range(101)]
    before = harbor.act("list_time", state="unbilled")
    assert [row["number"] for row in before["data"]["entries"]] == numbers[:100]
    assert before["data"]["hours"] == "101"
    assert before["text"].splitlines()[0] == "Time entries: 101. Hours: 101."
    number = numbers[0]
    cancel = harbor.card("cancel_time", entry=number)
    assert {row["label"]: row["value"] for row in cancel["rows"]}[COST_RATE_ROW] == "40.00 USD"
    assert "These hours leave the totals. Nothing is posted." in [row["text"] for row in cancel["books"]]
    cancelled = harbor.approve(cancel)
    assert cancelled["kind"] == "posted", cancelled
    assert cancelled["ledger"] == []
    assert cancelled["data"]["state"] == "cancelled"
    out = harbor.act("list_time", state="unbilled")
    assert [row["number"] for row in out["data"]["entries"]] == numbers[1:]
    assert out["data"]["hours"] == "100"
    assert out["text"].splitlines()[0] == "Time entries: 100. Hours: 100."
    history = harbor.read("list_time")
    assert history["entries"][0]["state"] == "cancelled"
    assert history["hours"] == "100"
    project = harbor.read("get_project", project="Harbor")
    assert project["hours_recorded"] == project["hours_unbilled"] == "100"
    harbor.refuse("cancel_time", "proj_time_cancelled", f"Time entry {number} is already cancelled.", entry=number)


def test_the_app_posts_nothing(engine):
    """7. Record keeping creates neither ledger nor stock movements."""
    app = REGISTRY.plugins.get("projects")
    if app is None:
        return
    assert not app.manifest.voucher_types
    assert not app.manifest.posting_types
    records = {"add_project", "change_project", "close_project", "add_task", "record_time", "cancel_time"}
    assert records.isdisjoint(app.manifest.approval_amounts)
    assert all(not contract.moves_money for contract in app.contracts if contract.name in records)
    root = Path(__file__).resolve().parents[2] / "plugins/erpclaw-projects/src/erpclaw_projects"
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                assert name not in {"post", "post_voucher", "commit_posting"}
                if name == "call_service":
                    assert isinstance(node.args[2], ast.Constant)
                    assert not node.args[2].value.startswith("stock.")


def test_the_planned_entry_stands_with_the_app_off(engine):
    """8. Switching on Projects delivers the catalogue entry."""
    books = Books(engine)
    apps = books.read("list_plugins")["rows"]
    if any(app["name"] == "projects" and app["status"] == "on" for app in apps):
        books.play("switch_off_plugin", plugin="projects")
    with engine.connect() as conn:
        planned, = [entry for entry in catalogue(conn) if entry.id == "planned.projects"]
        assert (planned.kind, planned.name, planned.reply) == ("area", "projects and timesheets", "")
    projects = [row for row in books.read("list_plugins")["rows"] if row["name"] == "projects"]
    assert [row["status"] for row in projects] == ["off"]
    card = books.card("switch_on_plugin", plugin="Projects and time app")
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Adds"] == ("Projects and tasks, with time at a bill rate and a cost rate. "
                            "You can use a project tag on bill and expense lines.")
    assert rows["Connects to"] == "Nothing outside this computer."
    assert rows["What is sent"] == "Nothing."
    switched_on = books.approve(card)
    assert switched_on["kind"] == "posted", switched_on
    with engine.connect() as conn:
        assert "planned.projects" not in {entry.id for entry in catalogue(conn)}


def test_time_names_no_person(engine):
    """9. The offered time schema has no person or pay field."""
    projects = Books(engine)
    projects.start_projects()
    tool = next(tool["function"] for tool in door.tools(projects.engine, projects.owner)
                if tool["function"]["name"] == "record_time")
    assert set(tool["parameters"]["properties"]) == {
        "project", "date", "hours", "task", "bill_rate", "cost_rate", "billable", "note"}
