"""Every declared posting type has a cash-basis rule, and every rule names a declared type.

Profit and loss on a cash basis refuses a posting type it has no rule for, so an app that declares a new posting
type adds its rule (and its reversal's) here, or this test fails.
"""
from __future__ import annotations

from erpclaw_core.plugins import REGISTRY, load_plugins
from erpclaw_reports.cash_basis import CASH_RULES, DATED, NO_PAY_RUN, NOTHING, SHARE


def _declared() -> set[str]:
    load_plugins()
    return {voucher_type for plugin in REGISTRY.plugins.values()
            for voucher_type in plugin.manifest.voucher_types}


def test_every_declared_posting_type_has_a_cash_rule():
    declared = _declared()
    assert declared, "no posting type is declared"
    missing = sorted(vt for vt in declared if vt not in CASH_RULES)
    missing += sorted(f"{vt}:reversal" for vt in declared if f"{vt}:reversal" not in CASH_RULES)
    assert missing == []
    whole = declared | {f"{vt}:reversal" for vt in declared}
    assert sorted(rule for rule in CASH_RULES if rule not in whole) == []
    assert set(CASH_RULES.values()) <= {SHARE, DATED, NOTHING, NO_PAY_RUN}
    assert sorted(vt for vt, rule in CASH_RULES.items() if rule == NO_PAY_RUN) == [
        "payroll_run", "payroll_run:reversal"]


def test_the_documents_that_move_money_follow_their_payments():
    assert (CASH_RULES["sales_invoice"], CASH_RULES["supplier_bill"]) == (SHARE, SHARE)
    assert (CASH_RULES["sales_invoice:reversal"], CASH_RULES["supplier_bill:reversal"]) == (NOTHING, NOTHING)
    assert {CASH_RULES[vt] for vt in ("sales_credit_note", "sales_discount", "sales_write_off",
                                      "supplier_credit", "year_end_close")} == {NOTHING}
    assert CASH_RULES["stock_landed_cost"] == CASH_RULES["stock_landed_cost:reversal"] == SHARE
