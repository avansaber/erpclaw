"""Every route that can post is assigned a budget treatment."""
import ast

from tests.guard.test_ledger_callers import (
    LEDGER_CALLERS, PLANNED_LEDGER_CALLERS, REPO_ROOT, SCAN_DIRS, ledger_callers,
)


def _app(app, *modules):
    return {f"plugins/erpclaw-{app}/src/erpclaw_{app.replace('-', '_')}/{name}.py" for name in modules}


def _core(*modules):
    return {f"packages/erpclaw-core/src/erpclaw_core/{name}.py" for name in modules}


CHECKED = (
    _app("expenses", "expenses")
    | _app("journal", "journal")
    | _app("payments", "results")
    | _app("purchases", "bills", "submit")
    | _app("transactions", "recategorize")
)

WARN_ONLY = {
    **dict.fromkeys(_app("fixed-assets", "contracts/depreciation"), "Recognizes depreciation already incurred."),
    **dict.fromkeys(_app("fixed-assets", "contracts/disposal"),
                    "Recognizes the depreciation and loss of an asset already sold or scrapped."),
    **dict.fromkeys(_app("payroll-import", "contracts/run"), "Records payroll already run by a provider."),
}

EXEMPT = {
    **dict.fromkeys(_core("ledger", "opening_position"), "Year close, reversals and opening positions."),
    **dict.fromkeys(_core("supplier_payments", "supplier_payment_reversals"),
                    "Settle an existing payable, including incidental realized exchange differences, or reverse it."),
    **dict.fromkeys(_app("currency", "revaluation"), "Currency revaluation."),
    **dict.fromkeys(_app("maintenance", "contracts/billing"), "Stock cost of the parts a service visit used."),
    **dict.fromkeys(_app("expenses", "reverse_expense") | _app("journal", "reverse_entry")
                    | _app("sales", "reverse_documents") | _app("transfer", "reverse_transfer"),
                    "Reverses an existing posting."),
    **dict.fromkeys(_app("manufacturing", "contracts/kit", "contracts/work_order"),
                    "Manufacturing completion or its reversal."),
    **dict.fromkeys(_app("purchases", "credits", "receipt_cancel", "returns"),
                    "Supplier credit, return or receipt reversal."),
    **dict.fromkeys(_app("purchases", "receipts"),
                    "Receive inventory and recognize the receipt clearing balance."),
    **dict.fromkeys(_app("sales", "discounts", "refunds"), "Customer discount or refund of a receivable."),
    **dict.fromkeys(_app("sales", "writeoff"), "Recognize a loss on an existing receivable."),
    **dict.fromkeys(_app("sales", "sales_returns", "service", "stock_sales"),
                    "Sales and returns, with incidental stock cost and settlement effects."),
    **dict.fromkeys(_app("stock", "cancellation", "count_sheets", "count_stock", "goods_received",
                         "landed_cost", "landed_cost_reversal", "moves", "opening_stock", "reverse_goods_received",
                         "service", "write_off"), "Opening stock, stock movements, cost of goods sold or adjustments."),
    **dict.fromkeys(_app("pos", "contracts/sale", "contracts/session"),
                    "Cash rounding, refunds and counted cash differences."),
    **dict.fromkeys(_app("tax", "payments"), "Pay a recorded tax liability."),
    **dict.fromkeys(_app("transfer", "transfer"), "Move money between bank or clearing accounts."),
}

JOURNAL_CALLERS = {
    **dict.fromkeys(_app("bank", "line_entry"), "An expense is checked once by the journal writer."),
    **dict.fromkeys(_app("bank", "clear_item"),
                    "Moves an old unpaid item to another account; the journal writer checks it once."),
    **dict.fromkeys(_app("move-in", "sign_off"), "Moves an opening clearing balance into equity."),
}


def _journal_callers():
    found = set()
    for top in SCAN_DIRS:
        for path in (REPO_ROOT / top).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            if any(isinstance(node, ast.Constant) and node.value == "journal.make_entry" for node in ast.walk(tree)):
                found.add(path.relative_to(REPO_ROOT).as_posix())
    return found


def test_every_spend_writer_is_placed():
    """10. Changes to the posting routes must have an explicit budget treatment."""
    ledger_writers = ledger_callers(REPO_ROOT) | LEDGER_CALLERS | PLANNED_LEDGER_CALLERS | _core("ledger")
    assert ledger_writers == CHECKED | WARN_ONLY.keys() | EXEMPT.keys()
    assert not (CHECKED & EXEMPT.keys() or CHECKED & WARN_ONLY.keys() or WARN_ONLY.keys() & EXEMPT.keys())
    assert _journal_callers() == JOURNAL_CALLERS.keys()
