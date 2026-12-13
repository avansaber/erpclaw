"""Ledger-caller guard tests: the guard knows the planned posting files."""
from __future__ import annotations

import importlib.util
from pathlib import Path

GUARD_FILE = Path(__file__).resolve().parents[1] / "guard" / "test_ledger_callers.py"


def _load_guard():
    spec = importlib.util.spec_from_file_location("guard_test_ledger_callers", GUARD_FILE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()

EXPECTED_PLANNED = {
    "plugins/erpclaw-expenses/src/erpclaw_expenses/expenses.py",
    "plugins/erpclaw-journal/src/erpclaw_journal/journal.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/bills.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/submit.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/discounts.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/refunds.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/writeoff.py",
    "plugins/erpclaw-tax/src/erpclaw_tax/payments.py",
    "plugins/erpclaw-transactions/src/erpclaw_transactions/recategorize.py",
    "plugins/erpclaw-transfer/src/erpclaw_transfer/transfer.py",
}


def test_known_callers_only_gives_no_problems() -> None:
    assert guard.caller_problems(set(guard.LEDGER_CALLERS)) == ([], [])


def test_planned_file_may_be_present() -> None:
    found = set(guard.LEDGER_CALLERS) | {"plugins/erpclaw-journal/src/erpclaw_journal/journal.py"}
    assert guard.caller_problems(found) == ([], [])


def test_unlisted_file_is_extra() -> None:
    other = "plugins/erpclaw-journal/src/erpclaw_journal/other.py"
    found = set(guard.LEDGER_CALLERS) | {other}
    assert guard.caller_problems(found) == ([other], [])


def test_missing_known_caller_is_missing() -> None:
    dropped = "plugins/erpclaw-sales/src/erpclaw_sales/service.py"
    found = set(guard.LEDGER_CALLERS) - {dropped}
    assert guard.caller_problems(found) == ([], [dropped])


def test_planned_list_is_exactly_the_ten_paths() -> None:
    assert guard.PLANNED_LEDGER_CALLERS == EXPECTED_PLANNED
    assert guard.LEDGER_CALLERS.isdisjoint(guard.PLANNED_LEDGER_CALLERS)


def test_guard_passes_with_no_planned_file_present() -> None:
    # This was written when no planned file existed yet; planned files have been added since, and the
    # guard allows a planned file absent or present, so it still passes on the repo as it is.
    extra, missing = guard.caller_problems(guard.ledger_callers(guard.REPO_ROOT))
    assert extra == [] and missing == []
