"""The approvals app: rules by amount for who approves a money card.

A rule names a write by its contract name, a from amount in the books' currency, an approver, and the person it
applies to or everyone. The app fills the approval_rules slot: a card whose stated amount reaches a band waits for
that band's approver, a higher band's approver, or the owner. Below every band, or with the app off, every card
reads as today.
"""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, SlotDecl, Source
from erpclaw_core.plugins import Plugin

from .bands import approver_group
from .rules import CONTRACTS, LIST, REMOVE, SET
from .tables import TABLES

MANIFEST = Manifest(
    name="approvals", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-approvals",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES],
    contracts={SET: "write", REMOVE: "write", LIST: "read"}, calls=[],
    slots={"approval_rules": SlotDecl(cardinality="one", selection="the company's approval rules by amount")},
    voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
    plugin_contract="plugin/6", tier="optional",
    areas=[AreaDecl(key="approvals", words="approval rules: who approves a money card from which amount",
                    place=150)],
    tool_areas={SET: ToolPlace(area="approvals", place=500), REMOVE: ToolPlace(area="approvals", place=510),
                LIST: ToolPlace(area="approvals", place=520)},
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=list(CONTRACTS),
                slots={"approval_rules": approver_group}, title="Approval rules",
                adds="Who approves a money card from which amount.", sends="")
