"""The model sends only what the person said, and calls the change tool even when it expects a refusal.

Text only, the same for every model (rule 9). The system text tells the model;
no code reads the owner's words (rule 6).
"""
from __future__ import annotations

from pathlib import Path

from erpclaw_core.plugins import REGISTRY, load_plugins

REPO = Path(__file__).resolve().parents[2]
FORM = "Leave this out unless the person names it; the books use "


def _system_lines() -> list[str]:
    return (REPO / "chatside" / "system.md").read_text(encoding="utf-8").splitlines()


def _description(action: str, field: str) -> str:
    load_plugins()
    params = REGISTRY.contracts[action].tool_schema()["function"]["parameters"]
    return params["properties"][field]["description"]


def test_system_line_5_calls_the_tool_and_sends_only_what_was_said():
    line = _system_lines()[4]
    assert line.startswith("- For a change, call the one tool that fits,")
    assert "even when you believe the books will refuse it." in line
    assert "Only the books' answer counts:" in line
    assert "never answer from an earlier refusal" in line
    assert "never put a read in place of the call" in line
    assert "never work out the outcome yourself" in line
    assert ("Send only what the person said; leave out every field that the person did not name, "
            "because the books fill it in.") in line
    assert "Do not ask the person to confirm:" in line
    assert "You cannot approve." in line


def test_system_line_5_names_no_case_step_or_action():
    line = _system_lines()[4]
    for name in ("import_statement", "list_tagged_lines", "make_due_invoices",
                 "send_due_reminders", "delimiter", "schedules", "REC-2026",
                 "Department"):
        assert name not in line


def test_import_statement_defaults_use_the_one_form():
    assert _description("import_statement", "date_format") == (
        "The CSV date format, e.g. %Y-%m-%d. " + FORM + "the books date order.")
    assert _description("import_statement", "delimiter") == (
        "The CSV delimiter. " + FORM + "a comma.")
    assert _description("import_statement", "decimal_point") == (
        "The CSV decimal separator. " + FORM + "a point.")


def test_list_tagged_lines_kind_uses_the_one_form():
    assert _description("list_tagged_lines", "kind") == (
        "Only lines tagged with this kind. " + FORM + "every kind.")


def test_make_due_invoices_schedules_uses_the_one_form():
    assert _description("make_due_invoices", "schedules") == (
        "Schedule numbers to make, e.g. REC-2026-00001. " + FORM + "all due schedules.")


def test_send_due_reminders_invoices_uses_the_one_form():
    assert _description("send_due_reminders", "invoices") == (
        "Invoice numbers to remind, e.g. INV-2026-00007. " + FORM + "all due invoices.")
