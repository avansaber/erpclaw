"""Expenses plugin: record a spend that is already paid."""
from erpclaw_core.contracts import WriteContract
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import numbers
from . import tables as t
from .expenses import (NAME, RecordExpenseInput, commit_expense, expense_by_key, preview_expense,
                       read_set_expense)
from .reverse_expense import CONTRACT as REVERSE_CONTRACT

MANIFEST = Manifest(
    name="expenses", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-expenses",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=[t.expense.name],
    contracts={NAME: "write", REVERSE_CONTRACT.name: "write"}, calls=[],
    slots={}, voucher_types=["supplier_expense"], attachment_types=["supplier_expense"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=numbers.SERVICE.name, effect=numbers.SERVICE.effect)],
    uses=["transactions.move_journals?", "bank.unlink_voucher?", "budgets.spend_left?", "budgets.check_spend?"], rights={REVERSE_CONTRACT.name: "reverse"},
    plugin_contract="plugin/6", tier="default", series=["EXP"],
    tool_areas={NAME: ToolPlace(area="purchases", place=60),
                REVERSE_CONTRACT.name: ToolPlace(area="purchases", place=520)},
    posting_types={"supplier_expense": PostingType(moves="movable")},
    approval_amounts=[NAME, REVERSE_CONTRACT.name],
)
PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module",
    contracts=[
        WriteContract(NAME, "expenses", "write",
                 "Record a spend that is already paid, under an expense account. When the person sends a "
                 "receipt photo, you may read its total into amount_read; the card shows the photo beside it.",
                 RecordExpenseInput,
                 preview=preview_expense, commit=commit_expense, find_by_operation_key=expense_by_key,
                 read_set=read_set_expense, amounts=("amount",),
                 moves_money=True, policy_class="money_out"),
        REVERSE_CONTRACT,
    ],
    services=[numbers.SERVICE],
    title="Expenses", adds="Record a spend that is already paid.", sends="")
