"""Guard: only the known files may write the ledger.

A file is a ledger caller when it holds either of:
- a call ``ledger.post(...)`` / ``ledger.reverse(...)``;
- ``from <something>ledger import post|reverse|_post``.
"""
from __future__ import annotations

import ast
from pathlib import Path

LEDGER_CALLERS = {
    "packages/erpclaw-core/src/erpclaw_core/opening_position.py",
    "packages/erpclaw-core/src/erpclaw_core/supplier_payments.py",
    "packages/erpclaw-core/src/erpclaw_core/supplier_payment_reversals.py",
    "plugins/erpclaw-currency/src/erpclaw_currency/revaluation.py",
    "plugins/erpclaw-expenses/src/erpclaw_expenses/reverse_expense.py",
    "plugins/erpclaw-fixed-assets/src/erpclaw_fixed_assets/contracts/depreciation.py",
    "plugins/erpclaw-fixed-assets/src/erpclaw_fixed_assets/contracts/disposal.py",
    "plugins/erpclaw-journal/src/erpclaw_journal/reverse_entry.py",
    "plugins/erpclaw-maintenance/src/erpclaw_maintenance/contracts/billing.py",
    "plugins/erpclaw-manufacturing/src/erpclaw_manufacturing/contracts/kit.py",
    "plugins/erpclaw-manufacturing/src/erpclaw_manufacturing/contracts/work_order.py",
    "plugins/erpclaw-payments/src/erpclaw_payments/results.py",
    "plugins/erpclaw-payroll-import/src/erpclaw_payroll_import/contracts/run.py",
    "plugins/erpclaw-pos/src/erpclaw_pos/contracts/sale.py",
    "plugins/erpclaw-pos/src/erpclaw_pos/contracts/session.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/credits.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/receipt_cancel.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/receipts.py",
    "plugins/erpclaw-purchases/src/erpclaw_purchases/returns.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/reverse_documents.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/sales_returns.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/service.py",
    "plugins/erpclaw-sales/src/erpclaw_sales/stock_sales.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/cancellation.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/count_sheets.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/count_stock.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/goods_received.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/landed_cost.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/landed_cost_reversal.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/moves.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/opening_stock.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/reverse_goods_received.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/service.py",
    "plugins/erpclaw-stock/src/erpclaw_stock/write_off.py",
    "plugins/erpclaw-transfer/src/erpclaw_transfer/reverse_transfer.py",
}

PLANNED_LEDGER_CALLERS = {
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

LEDGER_SELF = "packages/erpclaw-core/src/erpclaw_core/ledger.py"
SCAN_DIRS = ("packages", "plugins", "tools")
GUARD_MESSAGE = (
    "A change reaches the books only through an approved card. "
    "Do not call the ledger from a new file."
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _is_ledger_caller(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("post", "reverse")
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "ledger"
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("ledger"):
            if any(alias.name in ("post", "reverse", "_post") for alias in node.names):
                return True
    return False


def ledger_callers(root) -> set[str]:
    """Return the repo-relative paths of every ledger-writing file under root."""
    root = Path(root)
    found: set[str] = set()
    for top in SCAN_DIRS:
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel == LEDGER_SELF:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (OSError, SyntaxError, UnicodeDecodeError):
                continue
            if _is_ledger_caller(tree):
                found.add(rel)
    return found


def caller_problems(found: set[str]) -> tuple[list[str], list[str]]:
    """(extra, missing). A planned file may be absent or present. Every other rule is as before."""
    extra = sorted(found - LEDGER_CALLERS - PLANNED_LEDGER_CALLERS)
    missing = sorted(LEDGER_CALLERS - found)
    return extra, missing


def test_repo_ledger_callers_match() -> None:
    found = ledger_callers(REPO_ROOT)
    extra, missing = caller_problems(found)
    assert extra == [] and missing == [], (
        f"ledger callers changed: extra={extra} missing={missing}. {GUARD_MESSAGE}"
    )


def test_planted_ledger_post_is_found(tmp_path: Path) -> None:
    target = tmp_path / "packages" / "planted_post.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "import ledger\n\nledger.post(ctx, when, 'v', 'id', lines)\n",
        encoding="utf-8",
    )
    assert ledger_callers(tmp_path) == {"packages/planted_post.py"}


def test_planted_ledger_import_reverse_is_found(tmp_path: Path) -> None:
    target = tmp_path / "plugins" / "planted_reverse.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "from erpclaw_core.ledger import reverse\n",
        encoding="utf-8",
    )
    assert ledger_callers(tmp_path) == {"plugins/planted_reverse.py"}


def test_planted_other_ledger_call_is_not_found(tmp_path: Path) -> None:
    target = tmp_path / "tools" / "planted_other.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "import ledger\n\nledger.account_by_number(ctx, '1000')\n",
        encoding="utf-8",
    )
    assert ledger_callers(tmp_path) == set()
