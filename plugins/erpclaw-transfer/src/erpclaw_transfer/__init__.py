"""Transfer plugin: move money between bank and cash accounts."""
from erpclaw_core.declarations import PostingType, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, ServiceDecl, Source
from erpclaw_core.plugins import Plugin

from . import numbers
from .reverse_transfer import CONTRACT as REVERSE_CONTRACT
from .transfer import CONTRACT
from .transfer_service import SERVICES as TRANSFER_SERVICES


MANIFEST = Manifest(
    name="transfer", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-transfer",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0026", depends={}, conflicts=[], owned_tables=[],
    contracts={"record_transfer": "write", "reverse_transfer": "write"}, calls=[],
    slots={}, voucher_types=["transfer"],
    capabilities=Capabilities(network=[], files=[]), metrics=[],
    services=[ServiceDecl(name=s.name, effect=s.effect) for s in [numbers.SERVICE, *TRANSFER_SERVICES]],
    uses=["transactions.move_journals?", "bank.unlink_voucher?", "payments.document_undone?"],
    rights={"reverse_transfer": "reverse"},
    plugin_contract="plugin/6", tier="default", series=["TR"],
    tool_areas={"record_transfer": ToolPlace(area="bank", place=70),
                "reverse_transfer": ToolPlace(area="bank", place=500)},
    posting_types={"transfer": PostingType(moves="movable")},
    approval_amounts=["record_transfer", "reverse_transfer"],
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=[CONTRACT, REVERSE_CONTRACT],
    services=[numbers.SERVICE, *TRANSFER_SERVICES],
    title="Transfers", adds="Moving money between bank and cash accounts.", sends="")
