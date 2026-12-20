"""Tip jar: record tips received, thank the giver, and list the tips."""
from erpclaw_core.declarations import AreaDecl, PostingType, ToolPlace
from erpclaw_core.manifest import Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import tables as t
from .tips import (LIST, LIST_TIPS, RECORD, RECORD_TIP, THANK, THANK_TIP, TIPS_TOTAL, TOTAL, VOUCHER,
                   VOUCHER_NUMBERS)

MANIFEST = Manifest(
    name="tip_jar", version="1.2.0", publisher="Example Author", distribution="tip-jar",
    licence="MIT", source=Source(repository="https://example.com/example-author/tip-jar",
                                 commit="tip-jar-1.2.0"),
    engine=">=0.0.2", after_core_revision="0039", depends={}, conflicts=[],
    owned_tables=[t.tip.name],
    contracts={RECORD: "write", THANK: "write", LIST: "read"}, calls=[],
    slots={}, voucher_types=[VOUCHER],
    capabilities=Capabilities(network=[], files=[]), metrics=[TOTAL],
    plugin_contract="plugin/6", tier="optional", series=["TIP"],
    services=[ServiceDecl(name="voucher_numbers", effect="read")],
    areas=[AreaDecl(key="tip_jar", words="tips received", place=10)],
    tool_areas={RECORD: ToolPlace(area="tip_jar", place=10),
                THANK: ToolPlace(area="tip_jar", place=20),
                LIST: ToolPlace(area="tip_jar", place=30)},
    posting_types={VOUCHER: PostingType(moves="movable")},
)
PLUGIN = Plugin(
    manifest=MANIFEST, kind="business-module",
    contracts=[RECORD_TIP, THANK_TIP, LIST_TIPS],
    metrics=[TIPS_TOTAL], services=[VOUCHER_NUMBERS],
    title="Tip jar", adds="Record tips received, thank the giver, and list the tips.", sends="")
