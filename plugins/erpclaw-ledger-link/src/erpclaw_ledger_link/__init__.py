"""The Ledger file link app: an account map and journal files for QuickBooks Online."""
from erpclaw_core.declarations import AreaDecl, ToolPlace
from erpclaw_core.manifest import PUBLISHER, Capabilities, Manifest, Source
from erpclaw_core.plugins import Plugin

from .contracts import CONTRACTS
from .tables import TABLES

MANIFEST = Manifest(
    name="ledger_link", version="0.0.1", publisher=PUBLISHER, distribution="erpclaw-ledger-link",
    licence="GPL-3.0-only", source=Source(repository="workspace", commit="workspace"),
    engine=">=0.0.2", after_core_revision="0040", depends={}, conflicts=[],
    owned_tables=[table.name for table in TABLES],
    contracts={contract.name: contract.effect for contract in CONTRACTS},
    calls=[], slots={}, voucher_types=[], capabilities=Capabilities(network=[], files=["exports/"]), metrics=[],
    plugin_contract="plugin/6", tier="optional", series=["LB"],
    uses=["*.voucher_numbers?"],
    rights={"make_ledger_batch": "export", "export_ledger_batch_again": "export"},
    areas=[AreaDecl(key="ledger_link", words="the account map and journal files for QuickBooks Online",
                    place=200)],
    tool_areas={
        "map_ledger_accounts": ToolPlace(area="ledger_link", place=10),
        "list_ledger_account_map": ToolPlace(area="ledger_link", place=20),
        "make_ledger_batch": ToolPlace(area="ledger_link", place=30),
        "confirm_ledger_batch": ToolPlace(area="ledger_link", place=40),
        "export_ledger_batch_again": ToolPlace(area="ledger_link", place=50),
        "list_ledger_batches": ToolPlace(area="ledger_link", place=60),
        "get_ledger_batch": ToolPlace(area="ledger_link", place=70),
    },
)
PLUGIN = Plugin(manifest=MANIFEST, kind="business-module", contracts=CONTRACTS)
PLUGIN.title = "Ledger file link"
PLUGIN.adds = ("A journal file of your postings to import into QuickBooks Online, "
               "with an account map and batches you confirm.")
PLUGIN.sends = ""
